"""Liquipedia 호출 공용 창구.

모든 모듈(owcs / owwc / 국제전 / 로고)은 Liquipedia를 반드시 이 모듈을 거쳐 호출한다.
요청을 한 줄로 세워 Liquipedia 규칙의 간격을 지키고, 429를 받으면 모든 모듈이 함께 쉰다.

  위키 api.php   : action=parse 는 30초에 1번, 그 외 요청은 2초에 1번
  v3 API (키 필요): 호출 사이 최소 65초 (기존 코드가 쓰던 간격 유지)

.env:
  LIQUIPEDIA_API_KEY     v3 API 키
  LIQUIPEDIA_CONTACT     User-Agent에 넣을 연락처 (Liquipedia가 요구함, 예: 이메일)
  OWCS_TOURNAMENTS       (선택) OWCS v3 대회 이름 목록, ; 로 구분 — 없으면 코드 기본값
  OWCS_INT_TOURNAMENTS   (선택) 국제전 v3 대회 이름 목록, ; 로 구분 — 없으면 코드 기본값
"""

import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone

import aiohttp
from dotenv import load_dotenv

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


def tournaments(env_name: str, default: list[str]) -> list[str]:
    """대회 이름 목록. .env 에 값이 있으면(; 또는 줄바꿈 구분) 그것을, 없으면 default."""
    load_dotenv()   # 모듈 import 시점에 불리므로 bot.py 의 load_dotenv() 보다 먼저 읽어 둔다
    raw = os.getenv(env_name, "")
    names = [t.strip() for t in re.split(r"[;\n]", raw) if t.strip()]
    if names:
        print(f"Liquipedia: {env_name} 에서 대회 {len(names)}개 사용")
        return names
    return default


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


def _ready_at(gate: _Gate, min_gap: float, is_parse: bool) -> float:
    ready_at = gate.last_any + min_gap
    if is_parse:
        ready_at = max(ready_at, gate.last_parse + PARSE_INTERVAL)
    return ready_at


async def _request(gate: _Gate, url: str, params: dict, headers: dict,
                   min_gap: float, is_parse: bool = False,
                   max_wait: float | None = None) -> tuple[int, dict | None]:
    """(HTTP 상태, JSON) 반환. 쉬는 중이거나 실패하면 JSON은 None.
    상태 0 = 네트워크 오류, 429 = 제한(또는 쉬는 중), -1 = max_wait 초과로 건너뜀.
    max_wait: 줄이 밀려 이보다 오래 기다려야 하면 호출하지 않고 바로 돌아온다(로고처럼 없어도 되는 데이터용)."""
    if max_wait is not None and (
        gate.lock.locked() or _ready_at(gate, min_gap, is_parse) - time.monotonic() > max_wait
    ):
        return -1, None
    async with gate.lock:
        now = time.monotonic()
        if now < gate.blocked_until:
            print(f"Liquipedia {gate.name}: 429 대기 중 ({int(gate.blocked_until - now)}초 남음) — 호출 생략")
            return 429, None

        ready_at = _ready_at(gate, min_gap, is_parse)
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


async def wiki_parse(page: str, redirects: bool = False, max_wait: float | None = None) -> str | None:
    """위키 페이지 원문(wikitext). 실패·없는 페이지·max_wait 초과면 None."""
    params = {"action": "parse", "page": page, "prop": "wikitext", "format": "json"}
    if redirects:
        params["redirects"] = "1"
    _, data = await _request(_wiki, WIKI_API, params, _wiki_headers(), WIKI_INTERVAL,
                             is_parse=True, max_wait=max_wait)
    if data is None:
        return None
    if "error" in data:  # 없는 페이지 등 (MediaWiki는 200 + error로 응답)
        print(f"Liquipedia 위키: {page} — {data['error'].get('code')}")
        return None
    return data.get("parse", {}).get("wikitext", {}).get("*", "")


async def wiki_query(params: dict, max_wait: float | None = None) -> dict | None:
    """action=query 등 가벼운 위키 요청."""
    _, data = await _request(_wiki, WIKI_API, {**params, "format": "json"}, _wiki_headers(),
                             WIKI_INTERVAL, max_wait=max_wait)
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
