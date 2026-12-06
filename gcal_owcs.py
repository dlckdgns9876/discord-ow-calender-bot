"""구글 캘린더(OWTICS 피드를 구독한 캘린더)에서 OWCS 경기 일정을 읽는 모듈.

Liquipedia 대신 구글 캘린더 API를 사용한다.
필요한 환경변수 (.env):
    GCAL_CLIENT_ID      OAuth 클라이언트 ID
    GCAL_CLIENT_SECRET  OAuth 클라이언트 보안 비밀번호
    GCAL_REFRESH_TOKEN  gcal_auth.py 로 한 번 발급받은 refresh token
    GCAL_CALENDAR_ID    구독한 캘린더 ID (예: xxxx@import.calendar.google.com)

이벤트 형식 (OWTICS 피드):
    제목: "🎮 Team Liquid vs TSM (2-0)"   ← 종료 후 점수가 붙음
    설명: "2026 OWCS WORLD FINALS · World Finals\nMatch details: https://owtics.gg/.../match/2932"
"""

import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone

import aiohttp

KST = timezone(timedelta(hours=9))

TOKEN_URL  = "https://oauth2.googleapis.com/token"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/{cal}/events"

CACHE_TTL = 300  # 5분. 구글 쪽 구독 갱신 자체가 몇 시간 단위라 더 자주 볼 필요는 없음

_TITLE_RE = re.compile(r"^\W*(?P<t1>.+?)\s+vs\s+(?P<t2>.+?)(?:\s*\((?P<s1>\d+)\s*-\s*(?P<s2>\d+)\))?\s*$")
_MATCH_RE = re.compile(r"/match/(\d+)")

_token: dict = {"value": "", "expires_at": 0.0}
_cache: dict = {"matches": [], "updated_at": 0.0}
_lock = asyncio.Lock()


def is_configured() -> bool:
    return all(os.getenv(k) for k in
               ("GCAL_CLIENT_ID", "GCAL_CLIENT_SECRET", "GCAL_REFRESH_TOKEN", "GCAL_CALENDAR_ID"))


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


async def fetch_matches(force: bool = False) -> list:
    """지난 3일 ~ 앞으로 30일 경기. 실패하면 이전 캐시를 그대로 돌려준다."""
    if not force and time.time() - _cache["updated_at"] < CACHE_TTL:
        return _cache["matches"]
    async with _lock:
        if not force and time.time() - _cache["updated_at"] < CACHE_TTL:
            return _cache["matches"]
        now = datetime.now(timezone.utc)
        params = {
            "timeMin":      (now - timedelta(days=3)).isoformat(),
            "timeMax":      (now + timedelta(days=30)).isoformat(),
            "singleEvents": "true",
            "orderBy":      "startTime",
            "maxResults":   "250",
        }
        url = EVENTS_URL.format(cal=os.getenv("GCAL_CALENDAR_ID", ""))
        try:
            async with aiohttp.ClientSession() as session:
                token = await _access_token(session)
                async with session.get(url, params=params,
                                       headers={"Authorization": f"Bearer {token}"},
                                       timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    body = await resp.json(content_type=None)
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}: {body.get('error', {}).get('message')}")
            matches = [m for ev in body.get("items", []) if (m := _parse_event(ev))]
            _cache["matches"] = sorted(matches, key=lambda x: x["dt"])
            print(f"GCAL: {len(matches)}경기 로드")
        except Exception as e:
            print(f"GCAL: 로드 실패: {e}")
        _cache["updated_at"] = time.time()
        return _cache["matches"]


# ── 알림 대상 선별 ────────────────────────────────────────

def get_prematch_targets(matches: list, minutes: int = 30) -> list:
    """시작 minutes분 전 ~ 시작 직후 5분 사이, 아직 결과가 없는 경기."""
    now = datetime.now(KST)
    return [m for m in matches
            if not m["finished"]
            and now - timedelta(minutes=5) <= m["dt"] <= now + timedelta(minutes=minutes)]


def get_result_targets(matches: list, hours: int = 12) -> list:
    """결과(점수)가 붙은 경기 중 최근 hours시간 안에 끝난 것.
    구글 캘린더 구독 갱신이 2~4시간 늦으므로 넉넉히 잡는다.
    (봇을 처음 켰을 때 예전 결과가 쏟아지지 않게 하는 범위이기도 함)"""
    now = datetime.now(KST)
    return [m for m in matches
            if m["finished"] and now - timedelta(hours=hours) <= m["end"] <= now + timedelta(hours=1)]


def get_upcoming(matches: list, days: int = 7, limit: int | None = None) -> list:
    now = datetime.now(KST)
    up = [m for m in matches if not m["finished"] and now <= m["dt"] <= now + timedelta(days=days)]
    return up[:limit] if limit else up


def matchup(m: dict) -> str:
    if m["finished"]:
        t1 = f"**{m['team1']}**" if m["score1"] > m["score2"] else m["team1"]
        t2 = f"**{m['team2']}**" if m["score2"] > m["score1"] else m["team2"]
        return f"{t1} {m['score1']} : {m['score2']} {t2}"
    return f"**{m['team1']}** vs **{m['team2']}**"


def schedule_lines(matches: list) -> str:
    """'12/06(토) 15:00  TBD vs TBD' 형식의 줄 목록."""
    wd = "월화수목금토일"
    return "\n".join(
        f"`{m['dt']:%m/%d}({wd[m['dt'].weekday()]}) {m['dt']:%H:%M}` {m['team1']} vs {m['team2']}"
        for m in matches
    )


# ── 종합 이미지용 ─────────────────────────────────────────

def status(m: dict, now: datetime | None = None) -> str:
    """done(결과 있음) / live(진행 중) / pending(끝날 시간 지났는데 결과 미반영) / upcoming(예정)."""
    now = now or datetime.now(KST)
    if m["finished"]:
        return "done"
    if m["dt"] <= now < m["end"]:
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
