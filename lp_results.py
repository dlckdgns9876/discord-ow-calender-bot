"""Liquipedia 대진표 위키텍스트에서 경기 결과를 읽어 구글 캘린더 경기에 덮어쓰는 모듈.

구글 캘린더(OWTICS 구독)는 결과가 2~4시간 늦게 들어오므로, Liquipedia 대회 페이지의
{{Bracket}} / {{Match}} 원문을 읽어 끝난 경기의 점수를 먼저 반영한다.
Liquipedia가 막히거나 실패하면 아무것도 바꾸지 않는다(구글 캘린더 값 그대로).

.env (모두 선택):
  LP_RESULTS        0 이면 끔 (기본 켬)
  LP_RESULT_PAGES   읽을 위키 페이지, ; 로 구분 (기본: 2026 World Finals)
  LP_RESULTS_TTL    평소 다시 읽는 간격(초, 기본 1800). 경기 중이면 300초

출처: Liquipedia (CC-BY-SA 3.0)
"""

import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone

import liquipedia

KST = timezone(timedelta(hours=9))

DEFAULT_PAGES = ["Overwatch_Champions_Series/2026/World_Finals"]
LIVE_TTL = 300
MAX_WAIT = 10   # 다른 모듈이 방금 parse 를 했으면 최대 10초만 기다리고 이번엔 건너뜀

# {{Abbr/CST}} 등 → UTC 기준 시차(시간)
TZ_OFFSETS = {
    "UTC": 0, "GMT": 0, "WET": 0, "BST": 1, "CET": 1, "CEST": 2, "EET": 2, "EEST": 3,
    "MSK": 3, "AST": 3, "GST": 4, "IST": 5.5, "ICT": 7, "WIB": 7, "CST": 8, "SGT": 8,
    "PHT": 8, "HKT": 8, "AWST": 8, "KST": 9, "JST": 9, "AEST": 10, "AEDT": 11,
    "EST": -5, "EDT": -4, "CDT": -5, "MST": -7, "MDT": -6, "PST": -8, "PDT": -7,
}

_cache: dict = {"matches": [], "updated_at": 0.0}
_lock = asyncio.Lock()


def enabled() -> bool:
    return os.getenv("LP_RESULTS", "1").strip().lower() not in ("0", "false", "off", "no")


def _pages() -> list[str]:
    raw = os.getenv("LP_RESULT_PAGES", "")
    pages = [p.strip() for p in re.split(r"[;\n]", raw) if p.strip()]
    return pages or DEFAULT_PAGES


def norm(name: str) -> str:
    """팀 이름 비교용: 대소문자·공백·기호 무시 (ZETA Division == ZETA DIVISION)."""
    return re.sub(r"[^0-9a-z가-힣]", "", (name or "").casefold())


# ── 위키텍스트 파싱 ───────────────────────────────────────

def _template_end(text: str, start: int) -> int:
    """text[start] 가 '{{' 일 때, 짝이 맞는 '}}' 바로 뒤 위치."""
    depth, i = 0, start
    while i < len(text) - 1:
        two = text[i:i + 2]
        if two == "{{":
            depth += 1
            i += 2
        elif two == "}}":
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    return len(text)


def _top_params(body: str) -> dict:
    """{{Match ...}} 안의 최상위 |key=value 만 (중첩 템플릿 안의 | 는 무시)."""
    params, depth, cur = {}, 0, []
    parts = []
    i = 0
    while i < len(body):
        two = body[i:i + 2]
        if two in ("{{", "[["):
            depth += 1
            cur.append(two)
            i += 2
            continue
        if two in ("}}", "]]"):
            depth -= 1
            cur.append(two)
            i += 2
            continue
        ch = body[i]
        if ch == "|" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip()] = v.strip()
    return params


def _parse_date(raw: str) -> datetime | None:
    raw = re.sub(r"<!--.*?-->", "", raw or "").strip()
    tz = re.search(r"\{\{Abbr/(\w+)\}\}", raw)
    offset = TZ_OFFSETS.get(tz.group(1).upper(), 0) if tz else 0
    raw = re.sub(r"\{\{[^}]*\}\}", "", raw).strip()
    m = re.match(r"(.+?)\s*-\s*(\d{1,2}:\d{2})", raw)
    if not m:
        return None
    day, hm = m.group(1).strip(), m.group(2)
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y"):
        try:
            d = datetime.strptime(f"{day} {hm}", f"{fmt} %H:%M")
            return d.replace(tzinfo=timezone(timedelta(hours=offset))).astimezone(KST)
        except ValueError:
            continue
    return None


def _opponent(raw: str) -> str:
    m = re.match(r"\{\{\s*TeamOpponent\s*\|([^|}]*)", raw or "", re.I)
    name = m.group(1).strip() if m else ""
    return "" if name.upper() in ("", "TBD", "TBA") else name


def _opp_score(raw: str) -> int | None:
    m = re.search(r"\|\s*score\s*=\s*(\d+)", raw or "")
    return int(m.group(1)) if m else None


def parse_matches(wikitext: str, page: str = "") -> list:
    """대진표·단일 경기의 {{Match}} 전부. bestof 는 문서 순서대로 앞 경기 값을 이어받는다
    (Liquipedia 대진표 관례: R1M1 에만 bestof=3, 그 뒤 경기는 생략)."""
    out = []
    bestof = 5
    for m in re.finditer(r"\|\s*(R\d+M\d+|M\d+)?\s*=?\s*\{\{\s*Match\s*\n?", wikitext):
        start = m.start() + m.group(0).index("{{")
        end = _template_end(wikitext, start)
        body = wikitext[start + 2:end - 2]
        p = _top_params(body)
        if p.get("bestof", "").isdigit():
            bestof = int(p["bestof"])
        t1, t2 = _opponent(p.get("opponent1", "")), _opponent(p.get("opponent2", ""))
        s1 = s2 = 0
        for k, v in p.items():
            if re.fullmatch(r"map\d+", k):
                w = re.search(r"\|\s*winner\s*=\s*([12])\b", v)
                if w:
                    if w.group(1) == "1":
                        s1 += 1
                    else:
                        s2 += 1
        # 맵 대신 상대 칸에 점수가 적힌 경우(몰수승 등)
        o1, o2 = _opp_score(p.get("opponent1", "")), _opp_score(p.get("opponent2", ""))
        if o1 is not None and o2 is not None and (o1 or o2):
            s1, s2 = o1, o2
        need = bestof // 2 + 1
        finished = (max(s1, s2) >= need
                    or p.get("finished", "").lower() in ("true", "1", "yes")
                    or bool(p.get("walkover")))
        out.append({
            "key":      f"{page}#{m.group(1) or len(out)}",
            "team1":    t1,
            "team2":    t2,
            "score1":   s1,
            "score2":   s2,
            "bestof":   bestof,
            "finished": finished and s1 != s2,
            "started":  bool(s1 or s2),
            "dt":       _parse_date(p.get("date", "")),
        })
    return out


# ── 가져오기 ──────────────────────────────────────────────

async def fetch(live: bool = False) -> list:
    """캐시된 Liquipedia 경기 목록. 경기 중(live=True)이면 5분, 아니면 LP_RESULTS_TTL 마다 갱신."""
    if not enabled():
        return []
    try:
        base_ttl = int(os.getenv("LP_RESULTS_TTL", "1800"))
    except ValueError:
        base_ttl = 1800
    ttl = min(LIVE_TTL, base_ttl) if live else base_ttl
    if time.time() - _cache["updated_at"] < ttl:
        return _cache["matches"]
    async with _lock:
        if time.time() - _cache["updated_at"] < ttl:
            return _cache["matches"]
        _cache["updated_at"] = time.time()   # 실패해도 다음 주기까지 다시 부르지 않음
        found, ok = [], False
        for page in _pages():
            text = await liquipedia.wiki_parse(page, redirects=True, max_wait=MAX_WAIT)
            if text is None:
                continue
            ok = True
            found.extend(parse_matches(text, page))
        if ok:
            _cache["matches"] = found
            done = sum(1 for x in found if x["finished"])
            print(f"Liquipedia 결과: {len(found)}경기 중 {done}경기 종료")
        else:
            _cache["updated_at"] = time.time() - ttl + 120   # 건너뛰었으면 2분 뒤 재시도
        return _cache["matches"]


# ── 구글 캘린더 경기에 반영 ───────────────────────────────

MATCH_WINDOW = timedelta(hours=12)   # 같은 두 팀이 하루 뒤 다시 만날 수 있음(승자조→패자조) → 가장 가까운 시각


def _find(m: dict, lp: list):
    """같은 경기 찾기 → (Liquipedia 경기, 팀 순서 뒤집힘 여부) / 없으면 (None, None).
    후보가 여럿이면 시작 시각이 가장 가까운 것."""
    tbd = {"", "tbd", "tba"}
    a, b = norm(m["team1"]), norm(m["team2"])
    best = None   # (시각 차, 경기, 뒤집힘)
    for x in lp:
        if not x["dt"]:
            continue
        gap = abs(x["dt"] - m["dt"])
        xa, xb = norm(x["team1"]), norm(x["team2"])
        if a not in tbd and b not in tbd:
            if gap > MATCH_WINDOW or {a, b} != {xa, xb}:
                continue
            cand = (gap, x, a != xa)
        else:
            # 캘린더에 TBD가 있으면: 아는 팀이 같고 시각이 3시간 이내일 때만
            if gap > timedelta(hours=3):
                continue
            if a not in tbd and a in (xa, xb):
                cand = (gap, x, a != xa)
            elif b not in tbd and b in (xa, xb):
                cand = (gap, x, b != xb)
            else:
                continue
        if best is None or cand[0] < best[0]:
            best = cand
    return (best[1], best[2]) if best else (None, None)


def apply(matches: list, lp: list) -> list:
    """구글 캘린더 경기 목록에 Liquipedia 결과를 덮어쓴 새 목록.
    - 캘린더에 아직 결과가 없고 Liquipedia에서 끝났으면 점수·종료 반영
    - 캘린더 팀이 TBD 인데 Liquipedia에 정해졌으면 팀 이름 채움
    - 시작 시각은 건드리지 않음 (캘린더·special_events.json 값 유지)"""
    if not lp:
        return matches
    out = []
    for m in matches:
        if m.get("kind") == "event":
            out.append(m)
            continue
        x, flipped = _find(m, lp)
        if x is None:
            out.append(m)
            continue
        t1, t2 = (x["team2"], x["team1"]) if flipped else (x["team1"], x["team2"])
        s1, s2 = (x["score2"], x["score1"]) if flipped else (x["score1"], x["score2"])
        new = dict(m)
        if norm(m["team1"]) in ("", "tbd", "tba") and t1:
            new["team1"] = t1
        if norm(m["team2"]) in ("", "tbd", "tba") and t2:
            new["team2"] = t2
        if not m["finished"] and x["finished"]:
            new.update(score1=s1, score2=s2, finished=True, source="liquipedia")
        elif not m["finished"] and x["started"]:
            new.update(live_score1=s1, live_score2=s2)
        out.append(new)
    return out
