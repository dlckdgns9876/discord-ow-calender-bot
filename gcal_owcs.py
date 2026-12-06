"""OWCS 경기 일정·결과 공급 + 알림 대상 선별.

경기는 Liquipedia 자동 탐색(lp_owcs.py)이 기본. Liquipedia를 못 쓸 때만 구글 캘린더를 쓴다.
구글 캘린더는 선택 사항 (.env, 없으면 안 씀):
    GCAL_CLIENT_ID      OAuth 클라이언트 ID
    GCAL_CLIENT_SECRET  OAuth 클라이언트 보안 비밀번호
    GCAL_REFRESH_TOKEN  gcal_auth.py 로 한 번 발급받은 refresh token
    GCAL_CALENDAR_ID    (선택) 읽을 캘린더 ID, 쉼표로 여러 개. 없어도 URL로 구독한 캘린더를 자동으로 찾음
    GCAL_AUTO_DISCOVER  (선택) 0 이면 자동 탐색 끔

이벤트 형식 (OWTICS 피드):
    제목: "🎮 Team Liquid vs TSM (2-0)"   ← 종료 후 점수가 붙음
    설명: "2026 OWCS WORLD FINALS · World Finals\nMatch details: https://owtics.gg/.../match/2932"
"""

import asyncio
import json
import os
import re
import time
from urllib.parse import quote
from datetime import datetime, timedelta, timezone

import aiohttp

import lp_owcs

KST = timezone(timedelta(hours=9))

TOKEN_URL  = "https://oauth2.googleapis.com/token"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/{cal}/events"
CAL_LIST_URL = "https://www.googleapis.com/calendar/v3/users/me/calendarList"
CAL_LIST_TTL = 3600   # 구독 캘린더 목록은 1시간마다 다시 확인

CACHE_TTL = 300

# 캘린더에 없는 특별 일정 (신규 영웅 공개, 발표 등). 봇 재시작 없이 파일만 고치면 반영된다.
EVENTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "special_events.json")

# 경기·일정 시작 전 알림 시점(분)
REMIND_MINUTES = (30, 15)

# 결과가 들어오기 전까지 경기를 '진행 중'으로 보는 최소 시간
LIVE_MIN_DURATION = timedelta(hours=3)  # 5분. 구글 쪽 구독 갱신 자체가 몇 시간 단위라 더 자주 볼 필요는 없음

_TITLE_RE = re.compile(r"^\W*(?P<t1>.+?)\s+vs\s+(?P<t2>.+?)(?:\s*\((?P<s1>\d+)\s*-\s*(?P<s2>\d+)\))?\s*$")
_MATCH_RE = re.compile(r"/match/(\d+)")

_token: dict = {"value": "", "expires_at": 0.0}
_cache: dict = {"matches": [], "updated_at": 0.0, "by_cal": {}}
_cal_list: dict = {"ids": [], "updated_at": 0.0}
_lock = asyncio.Lock()


def is_configured() -> bool:
    # GCAL_CALENDAR_ID 는 선택 — 없으면 구독 캘린더를 자동으로 찾는다
    return all(os.getenv(k) for k in ("GCAL_CLIENT_ID", "GCAL_CLIENT_SECRET", "GCAL_REFRESH_TOKEN"))


def _explicit_ids() -> list[str]:
    """.env 의 GCAL_CALENDAR_ID (쉼표로 여러 개 가능). 이 캘린더는 OWTICS 링크가 없는 일정도 읽는다."""
    return [c.strip() for c in os.getenv("GCAL_CALENDAR_ID", "").split(",") if c.strip()]


def _auto_discover() -> bool:
    return os.getenv("GCAL_AUTO_DISCOVER", "1").strip().lower() not in ("0", "false", "off", "no")


async def _discover(session: aiohttp.ClientSession, token: str) -> list[str]:
    """URL로 구독한 캘린더(…@import.calendar.google.com) 목록. 1시간 캐시, 실패하면 이전 목록."""
    if time.time() - _cal_list["updated_at"] < CAL_LIST_TTL:
        return _cal_list["ids"]
    try:
        async with session.get(CAL_LIST_URL, params={"maxResults": "250"},
                               headers={"Authorization": f"Bearer {token}"},
                               timeout=aiohttp.ClientTimeout(total=15)) as resp:
            body = await resp.json(content_type=None)
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}: {body.get('error', {}).get('message')}")
        ids = [c["id"] for c in body.get("items", []) if c.get("id", "").endswith("@import.calendar.google.com")]
        if ids != _cal_list["ids"]:
            print(f"GCAL: 구독 캘린더 {len(ids)}개 발견: " + ", ".join(c.get("summary", "?") for c in body.get("items", []) if c.get("id") in ids))
        _cal_list["ids"] = ids
    except Exception as e:
        print(f"GCAL: 캘린더 목록 조회 실패 (이전 목록 사용): {e}")
    _cal_list["updated_at"] = time.time()
    return _cal_list["ids"]


async def _access_token(session: aiohttp.ClientSession) -> str:
    if _token["value"] and time.time() < _token["expires_at"] - 60:
        return _token["value"]
    data = {
        "client_id":     os.getenv("GCAL_CLIENT_ID", ""),
        "client_secret": os.getenv("GCAL_CLIENT_SECRET", ""),
        "refresh_token": os.getenv("GCAL_REFRESH_TOKEN", ""),
        "grant_type":    "refresh_token",
    }
    async with session.post(TOKEN_URL, data=data, timeout=aiohttp.ClientTimeout(total=15)) as resp:
        body = await resp.json(content_type=None)
        if resp.status != 200:
            # invalid_grant = refresh token 만료/폐기 → gcal_auth.py 다시 실행 필요
            raise RuntimeError(f"구글 토큰 갱신 실패 ({resp.status}): {body.get('error')}")
    _token["value"] = body["access_token"]
    _token["expires_at"] = time.time() + int(body.get("expires_in", 3600))
    return _token["value"]


def _parse_dt(obj: dict) -> datetime | None:
    if "dateTime" in obj:
        return datetime.fromisoformat(obj["dateTime"].replace("Z", "+00:00")).astimezone(KST)
    return None  # 종일 일정은 경기 아님


def _parse_event(ev: dict) -> dict | None:
    if ev.get("status") == "cancelled":
        return None
    start = _parse_dt(ev.get("start", {}))
    end   = _parse_dt(ev.get("end", {}))
    m = _TITLE_RE.match(ev.get("summary", ""))
    if not (start and m):
        return None
    desc = ev.get("description", "") or ""
    mid  = _MATCH_RE.search(desc)
    url  = re.search(r"https?://\S+", desc)
    finished = m.group("s1") is not None
    return {
        "id":       mid.group(1) if mid else ev["id"],
        "dt":       start,
        "end":      end or start + timedelta(hours=1, minutes=30),
        "team1":    m.group("t1").strip(),
        "team2":    m.group("t2").strip(),
        "score1":   int(m.group("s1")) if finished else None,
        "score2":   int(m.group("s2")) if finished else None,
        "finished": finished,
        "label":    desc.split("\n", 1)[0].strip() or "OWCS",
        "url":      url.group(0) if url else "",
    }


def _read_extra() -> dict:
    """special_events.json 읽기. 형식:
    {
      "calendar_time_offset_minutes": 0,     # (선택) 모든 캘린더 경기 시각 보정 (분)
      "match_time_overrides": {"2951": "2026-12-06T18:00:00+09:00"},   # (선택) 경기별 시작 시각
      "events": [{"id": "...", "title": "...", "start": "2026-12-06T17:30:00+09:00",
                  "end": "...(선택, 기본 30분)", "label": "...(선택)", "emoji": "📢(선택)"}]
    }
    (예전 형식인 events 목록만 있는 배열도 허용)"""
    try:
        with open(EVENTS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"GCAL: special_events.json 읽기 실패: {e}")
        return {}
    return {"events": data} if isinstance(data, list) else data


def load_events(extra: dict | None = None) -> list:
    """특별 일정 → 경기와 같은 모양의 dict 목록 (kind="event")."""
    extra = _read_extra() if extra is None else extra
    events = []
    for ev in extra.get("events", []):
        try:
            start = datetime.fromisoformat(ev["start"]).astimezone(KST)
            end = datetime.fromisoformat(ev["end"]).astimezone(KST) if ev.get("end") else start + timedelta(minutes=30)
            events.append({
                "kind":     "event",
                "id":       f"ev_{ev['id']}",
                "dt":       start,
                "end":      end,
                "title":    ev["title"],
                "emoji":    ev.get("emoji", "📢"),
                "team1":    ev["title"],
                "team2":    "",
                "score1":   None,
                "score2":   None,
                "finished": False,
                "label":    ev.get("label", "OWCS"),
                "url":      ev.get("url", ""),
            })
        except Exception as e:
            print(f"GCAL: 특별 일정 항목 무시 ({ev}): {e}")
    return events


def is_event(m: dict) -> bool:
    return m.get("kind") == "event"


def source_name(matches: list) -> str:
    return "Liquipedia" if any(m.get("source") == "liquipedia" for m in matches) else "OWTICS.GG (구글 캘린더)"


async def fetch_matches(force: bool = False) -> list:
    """경기 + 특별 일정(special_events.json), 시간순.
    경기: Liquipedia 자동 탐색(lp_owcs) → 못 받으면(차단·꺼짐) 구글 캘린더(설정돼 있을 때)."""
    matches = []
    try:
        matches = list(await lp_owcs.fetch_matches(force))
    except Exception as e:
        print(f"Liquipedia 일정 오류: {e}")
    if not matches and is_configured():
        matches = await _fetch_calendar(force)
    extra = _read_extra()
    # 전체 시각 보정 (분)
    try:
        offset = timedelta(minutes=int(extra.get("calendar_time_offset_minutes", 0)))
    except (TypeError, ValueError):
        offset = timedelta(0)
    if offset:
        matches = [{**m, "dt": m["dt"] + offset, "end": m["end"] + offset} for m in matches]
    # 경기별 시작 시각 지정 (키 = 경기 id). 경기 길이는 유지
    overrides = extra.get("match_time_overrides", {}) or {}
    if overrides:
        fixed = []
        for m in matches:
            if m["id"] in overrides:
                try:
                    new = datetime.fromisoformat(overrides[m["id"]]).astimezone(KST)
                    m = {**m, "dt": new, "end": new + (m["end"] - m["dt"])}
                except Exception as e:
                    print(f"GCAL: match_time_overrides[{m['id']}] 무시: {e}")
            fixed.append(m)
        matches = fixed
    return apply_delays(sorted(matches + load_events(extra), key=lambda x: x["dt"]))


# ── 앞 경기가 길어질 때 다음 일정 밀기 ─────────────────────

MAX_BLOCK = timedelta(hours=4)


def _break() -> timedelta:
    try:
        return timedelta(minutes=int(os.getenv("DELAY_BREAK_MINUTES", "10")))
    except ValueError:
        return timedelta(minutes=10)


def apply_delays(items: list, now: datetime | None = None) -> list:
    """같은 날·같은 대회(한 방송) 안에서 앞 경기가 길어지면 뒤 일정을 민다.
    - 앞 경기가 진행 중이면 그 뒤 일정은 '대기'(waiting) → 시작 전 알림을 보류
    - 앞 경기가 끝나면(Liquipedia에서 종료 확인 시각) + 쉬는 시간(기본 10분)부터 다음 일정 시작으로 봄
      → 원래 시각보다 늦으면 dt 를 그만큼 미루고 delay(분), planned_dt 를 남긴다
    - 특별 일정(발표 등)은 그 길이만큼 자리를 차지한다
    - 같은 시각에 동시에 시작하는 경기끼리는 서로 막지 않는다"""
    now = now or datetime.now(KST)
    groups: dict[tuple, list] = {}
    for m in items:
        key = (m["dt"].date(), (m.get("label") or "").split(" · ")[0])
        groups.setdefault(key, []).append(m)
    out = []
    for g in groups.values():
        free = None          # 다음 일정이 시작할 수 있는 가장 빠른 시각
        busy_from = None     # 진행 중인 앞 경기의 원래 시작 시각 (이보다 늦게 잡힌 일정만 대기)
        for m in sorted(g, key=lambda x: x["dt"]):
            m = dict(m)
            planned = m["dt"]
            if not m["finished"] and not (is_event(m) and now >= m["end"]):
                if busy_from is not None and planned > busy_from:
                    m["waiting"] = True
                elif free is not None and free > planned:
                    shift = free - planned
                    m.update(planned_dt=planned, dt=free, end=m["end"] + shift,
                             delay=int(shift.total_seconds() // 60))
            # 다음 일정이 시작할 수 있는 시각
            if m.get("waiting"):
                pass                                   # 계속 대기 (busy_from 유지)
            elif is_event(m):
                free = m["end"]
            elif m["finished"]:
                fa = lp_owcs.finished_at(m["id"])
                free = fa + _break() if fa else None
                busy_from = None
            elif m["dt"] <= now < m["dt"] + MAX_BLOCK:
                busy_from = planned                    # 진행 중 (결과가 안 올라와도 4시간 뒤엔 대기 해제)
            out.append(m)
    return sorted(out, key=lambda x: x["dt"])


async def _fetch_calendar(force: bool = False) -> list:
    """지난 10일 ~ 앞으로 30일 경기.
    읽는 캘린더 = GCAL_CALENDAR_ID(있으면) + URL로 구독한 캘린더 전부(자동 탐색).
    자동으로 찾은 캘린더에서는 OWTICS 경기 링크가 있는 일정만 쓴다 (카카오톡 캘린더 등 제외).
    캘린더별로 실패하면 그 캘린더는 이전 결과를 유지한다."""
    if not force and time.time() - _cache["updated_at"] < CACHE_TTL:
        return _cache["matches"]
    async with _lock:
        if not force and time.time() - _cache["updated_at"] < CACHE_TTL:
            return _cache["matches"]
        now = datetime.now(timezone.utc)
        params = {
            "timeMin":      (now - timedelta(days=10)).isoformat(),   # 대진표용으로 대회 첫날까지
            "timeMax":      (now + timedelta(days=30)).isoformat(),
            "singleEvents": "true",
            "orderBy":      "startTime",
            "maxResults":   "250",
        }
        explicit = _explicit_ids()
        try:
            async with aiohttp.ClientSession() as session:
                token = await _access_token(session)
                discovered = await _discover(session, token) if _auto_discover() else []
                cal_ids = explicit + [c for c in discovered if c not in explicit]
                if not cal_ids:
                    print("GCAL: 읽을 캘린더가 없습니다 — OWTICS 캘린더를 구글 캘린더에 URL로 구독해 주세요")
                for cal in cal_ids:
                    try:
                        async with session.get(EVENTS_URL.format(cal=quote(cal, safe="@.")), params=params,
                                               headers={"Authorization": f"Bearer {token}"},
                                               timeout=aiohttp.ClientTimeout(total=15)) as resp:
                            body = await resp.json(content_type=None)
                            if resp.status != 200:
                                raise RuntimeError(f"HTTP {resp.status}: {body.get('error', {}).get('message')}")
                        items = body.get("items", [])
                        if cal not in explicit:
                            items = [ev for ev in items if _MATCH_RE.search(ev.get("description", "") or "")
                                     and "owtics" in (ev.get("description", "") or "").lower()]
                        _cache["by_cal"][cal] = [m for ev in items if (m := _parse_event(ev))]
                    except Exception as e:
                        print(f"GCAL: 캘린더 {cal[:12]}… 로드 실패 (이전 결과 유지): {e}")
                # 구독을 해지한 캘린더는 제외
                for cal in list(_cache["by_cal"]):
                    if cal not in cal_ids:
                        del _cache["by_cal"][cal]
            merged = {}
            for cal_matches in _cache["by_cal"].values():
                for m in cal_matches:
                    merged.setdefault(m["id"], m)      # 같은 경기가 여러 캘린더에 있으면 하나만
            _cache["matches"] = sorted(merged.values(), key=lambda x: x["dt"])
            print(f"GCAL: 캘린더 {len(_cache['by_cal'])}개에서 {len(_cache['matches'])}경기 로드")
        except Exception as e:
            print(f"GCAL: 로드 실패: {e}")
        _cache["updated_at"] = time.time()
        return _cache["matches"]


# ── 알림 대상 선별 ────────────────────────────────────────

def get_reminders(matches: list, leads=REMIND_MINUTES) -> list:
    """(경기, 알림 시점(분), 이번에 함께 '보낸 것'으로 처리할 시점들) 목록.
    시작까지 남은 시간이 lead분 이하가 되면 해당 알림. 봇이 늦게 켜져 여러 시점이 한꺼번에
    지났으면 가장 가까운 시점 하나만 보내고 나머지는 보낸 것으로 처리한다(중복 방지)."""
    now = datetime.now(KST)
    out = []
    for m in matches:
        if m["finished"] or m.get("waiting"):      # 앞 경기가 아직 진행 중이면 보류
            continue
        left = (m["dt"] - now).total_seconds() / 60
        if left < -5:                      # 시작 5분 지나면 알림 안 함
            continue
        due = sorted(l for l in leads if left <= l)
        if due:
            out.append((m, due[0], due))
    return out


def get_map_updates(matches: list) -> list:
    """진행 중이고 끝난 맵이 하나 이상 있는 경기 (맵 종료 알림 대상). 경기가 끝나면 결과 알림으로 넘어간다."""
    now = datetime.now(KST)
    return [m for m in matches
            if not is_event(m) and not m["finished"] and m.get("maps")
            and now - MAX_BLOCK <= m["dt"] <= now + timedelta(minutes=30)]


def get_result_targets(matches: list, hours: int = 12) -> list:
    """결과(점수)가 붙은 경기 중 최근 hours시간 안에 끝난 것.
    구글 캘린더 구독 갱신이 2~4시간 늦으므로 넉넉히 잡는다.
    (봇을 처음 켰을 때 예전 결과가 쏟아지지 않게 하는 범위이기도 함)"""
    now = datetime.now(KST)
    return [m for m in matches
            if m["finished"] and now - timedelta(hours=hours) <= m["end"] <= now + timedelta(hours=1)]


def get_upcoming(matches: list, days: int = 7, limit: int | None = None) -> list:
    now = datetime.now(KST)
    up = [m for m in matches if not m["finished"] and not (is_event(m) and now >= m["end"])
          and (m.get("waiting") or now <= m["dt"]) and m["dt"] <= now + timedelta(days=days)]
    return up[:limit] if limit else up


def matchup(m: dict) -> str:
    if is_event(m):
        return f"{m['emoji']} **{m['title']}**"
    if m["finished"]:
        t1 = f"**{m['team1']}**" if m["score1"] > m["score2"] else m["team1"]
        t2 = f"**{m['team2']}**" if m["score2"] > m["score1"] else m["team2"]
        return f"{t1} {m['score1']} : {m['score2']} {t2}"
    return f"**{m['team1']}** vs **{m['team2']}**"


def schedule_lines(matches: list) -> str:
    """'12/06(토) 15:00  TBD vs TBD' 형식의 줄 목록."""
    wd = "월화수목금토일"
    return "\n".join(
        f"`{m['dt']:%m/%d}({wd[m['dt'].weekday()]}) {m['dt']:%H:%M}` "
        + ("⏳ " if m.get("waiting") else (f"(+{m['delay']}분) " if m.get("delay") else ""))
        + (f"{m['emoji']} {m['title']}" if is_event(m) else f"{m['team1']} vs {m['team2']}")
        for m in matches
    )


# ── 종합 이미지용 ─────────────────────────────────────────

def status(m: dict, now: datetime | None = None) -> str:
    """done(결과 있음) / live(진행 중) / pending(끝날 시간 지났는데 결과 미반영) / upcoming(예정)."""
    now = now or datetime.now(KST)
    if m["finished"] or (is_event(m) and now >= m["end"]):
        return "done"
    if m.get("waiting"):
        return "waiting"
    # 캘린더의 종료 시각은 대략값(1시간 30분 등)이라 5전3선승·7전4선승은 더 길어짐 → 경기는 최소 3시간까지 진행 중으로 봄
    live_until = m["end"] if is_event(m) else max(m["end"], m["dt"] + LIVE_MIN_DURATION)
    if m["dt"] <= now < live_until:
        return "live"
    if now >= m["end"]:
        return "pending"
    return "upcoming"


def get_overview(matches: list, days: int = 7, limit: int = 20) -> list:
    """오늘(KST) 0시부터 days일 뒤까지 — 오늘 끝난 경기 결과·진행 중·예정을 모두 포함."""
    now = datetime.now(KST)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    picked = [m for m in matches if start <= m["dt"] <= now + timedelta(days=days)]
    return picked[:limit]
