"""Liquipedia 호출 공용 창구.

모든 모듈(owcs / owwc / 국제전 / 로고)은 Liquipedia를 반드시 이 모듈을 거쳐 호출한다.
요청을 한 줄로 세워 Liquipedia 규칙의 간격을 지키고, 429를 받으면 모든 모듈이 함께 쉰다.

  위키 api.php   : action=parse 는 30초에 1번, 그 외 요청은 2초에 1번
  v3 API (키 필요): 호출 사이 최소 65초 (기존 코드가 쓰던 간격 유지)

.env:
  LIQUIPEDIA_API_KEY   v3 API 키
  LIQUIPEDIA_CONTACT   User-Agent에 넣을 연락처 (Liquipedia가 요구함, 예: 이메일)
"""

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone

import aiohttp

WIKI_API = "https://liquipedia.net/overwatch/api.php"
V3_BASE  = "https://api.liquipedia.net/api/v3"

PARSE_INTERVAL   = 30.0   # action=parse
WIKI_INTERVAL    = 2.5    # 그 외 위키 요청
V3_INTERVAL      = 65.0
DEFAULT_COOLDOWN = 600    # 429인데 Retry-After가 없으면 10분 쉼
TIMEOUT          = aiohttp.ClientTimeout(total=20)

KST = timezone(timedelta(hours=9))


def user_agent() -> str:
    contact = os.getenv("LIQUIPEDIA_CONTACT", "").strip()
    if contact:
        return f"DiscordOWCSBot/1.0 (personal Discord bot; contact: {contact})"
    return "DiscordOWCSBot/1.0 (personal Discord bot)"


class _Gate:
    """한 호스트로 가는 요청을 한 줄로 세우는 문."""

    def __init__(self, name: str):
        self.name = name
        self.lock = asyncio.Lock()
        self.last_any = 0.0
        self.last_parse = 0.0
        self.blocked_until = 0.0


_wiki = _Gate("위키")
_v3   = _Gate("v3")


def _retry_after(resp: aiohttp.ClientResponse) -> int:
    try:
        return max(int(resp.headers.get("Retry-After", DEFAULT_COOLDOWN)), 60)
    except (TypeError, ValueError):
        return DEFAULT_COOLDOWN


async def _request(gate: _Gate, url: str, params: dict, headers: dict,
                   min_gap: float, is_parse: bool = False) -> tuple[int, dict | None]:
    """(HTTP 상태, JSON) 반환. 쉬는 중이거나 실패하면 JSON은 None.
    상태 0 = 네트워크 오류, 429 = 제한(또는 쉬는 중)."""
    async with gate.lock:
        now = time.monotonic()
        if now < gate.blocked_until:
            print(f"Liquipedia {gate.name}: 429 대기 중 ({int(gate.blocked_until - now)}초 남음) — 호출 생략")
            return 429, None

        ready_at = gate.last_any + min_gap
        if is_parse:
            ready_at = max(ready_at, gate.last_parse + PARSE_INTERVAL)
        if ready_at > now:
            await asyncio.sleep(ready_at - now)

        try:
            async with aiohttp.ClientSession(headers=headers) as session:
                async with session.get(url, params=params, timeout=TIMEOUT) as resp:
                    if resp.status == 429:
                        wait = _retry_after(resp)
                        gate.blocked_until = time.monotonic() + wait
                        print(f"Liquipedia {gate.name}: 429 — {wait}초 동안 모든 호출 중지")
                        return 429, None
                    if resp.status != 200:
                        print(f"Liquipedia {gate.name}: HTTP {resp.status} ({params.get('page') or params.get('action') or url})")
                        return resp.status, None
                    return 200, await resp.json(content_type=None)
        except Exception as e:
            print(f"Liquipedia {gate.name}: 요청 실패: {e}")
            return 0, None
        finally:
            gate.last_any = time.monotonic()
            if is_parse:
                gate.last_parse = gate.last_any


def _wiki_headers() -> dict:
    return {"User-Agent": user_agent(), "Accept-Encoding": "gzip"}


async def wiki_parse(page: str, redirects: bool = False) -> str | None:
    """위키 페이지 원문(wikitext). 실패·없는 페이지면 None."""
    params = {"action": "parse", "page": page, "prop": "wikitext", "format": "json"}
    if redirects:
        params["redirects"] = "1"
    _, data = await _request(_wiki, WIKI_API, params, _wiki_headers(), WIKI_INTERVAL, is_parse=True)
    if data is None:
        return None
    if "error" in data:  # 없는 페이지 등 (MediaWiki는 200 + error로 응답)
        print(f"Liquipedia 위키: {page} — {data['error'].get('code')}")
        return None
    return data.get("parse", {}).get("wikitext", {}).get("*", "")


async def wiki_query(params: dict) -> dict | None:
    """action=query 등 가벼운 위키 요청."""
    _, data = await _request(_wiki, WIKI_API, {**params, "format": "json"}, _wiki_headers(), WIKI_INTERVAL)
    return data


async def v3(endpoint: str, params: dict) -> tuple[int, dict | None]:
    """LiquipediaDB v3 API (예: endpoint="match")."""
    key = os.getenv("LIQUIPEDIA_API_KEY", "")
    if not key:
        print("Liquipedia v3: 경고: LIQUIPEDIA_API_KEY 환경변수가 설정되지 않았습니다!")
    headers = {
        "Authorization": f"Apikey {key}",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": user_agent(),
    }
    status, data = await _request(_v3, f"{V3_BASE}/{endpoint}", params, headers, V3_INTERVAL)
    if data is not None and data.get("error"):
        print(f"Liquipedia v3: API 오류: {data['error']}")
        return status, None
    return status, data


def adaptive_ttl(matches: list, base: int, live: int = 900) -> int:
    """진행 중이거나 곧 시작하는 경기가 있으면 짧은 TTL(기본 15분), 아니면 base."""
    now = datetime.now(KST)
    for m in matches:
        dt = m.get("dt")
        if dt and not m.get("finished") and now - timedelta(hours=4) <= dt <= now + timedelta(hours=1):
            return min(live, base)
    return base
