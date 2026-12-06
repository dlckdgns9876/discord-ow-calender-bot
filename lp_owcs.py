"""Liquipedia 위키에서 OWCS 일정·결과·대진표를 자동으로 가져오는 모듈 (구글 캘린더 불필요).

동작
  1) 대회 페이지 자동 탐색 (6시간마다)
     'Overwatch Champions Series/<올해>/' 아래 모든 페이지 목록 → 원문을 50개씩 묶어 받아
     지금 ~ 30일 뒤 / 지난 10일 사이에 경기가 있는(또는 대회 기간인) 페이지만 '진행 중'으로 고른다.
     11~12월엔 다음 해, 1월엔 지난해 페이지도 본다.
  2) 진행 중 페이지만 다시 읽기: 경기 중이면 5분, 평소 30분마다 (요청 1번에 여러 페이지)
  3) 페이지 안의 {{Bracket}} / {{Matchlist}} / {{SingleMatch}} → 경기 목록·대진표 구조

Liquipedia 공식 위키 API(api.php)만 쓰고, 모든 요청은 liquipedia.py 의 간격 제한을 거친다.
HTML 페이지를 긁지 않는다.

.env (모두 선택):
  LP_SCHEDULE       0 이면 끔 → 구글 캘린더(GCAL_*)가 설정돼 있으면 그쪽 사용
  LP_EXCLUDE        제외할 지역(페이지 경로 이름), ; 구분.
                    기본: NA;North America;EMEA;China;Japan;Pacific;Japan Pacific
                    (한국 + 아시아 + 국제전만 알림. 전부 받으려면 LP_EXCLUDE=none)
  LP_PAGES          탐색 대신 이 페이지들만 읽기, ; 구분 (예외 상황용)
  LP_RESULTS_TTL    평소 다시 읽는 간격(초, 기본 1800). 경기 중이면 300초

출처: Liquipedia (CC-BY-SA 3.0)
"""

import asyncio
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import liquipedia

KST = timezone(timedelta(hours=9))

SERIES_PREFIX   = "Overwatch Champions Series/{year}/"
DISCOVER_TTL    = 6 * 3600
LIVE_TTL        = 300
WINDOW_PAST     = timedelta(days=10)
WINDOW_FUTURE   = timedelta(days=30)
BATCH           = 50
MAX_WAIT        = 30
DEFAULT_EXCLUDE = "NA;North America;EMEA;China;Japan;Pacific;Japan Pacific"
CACHE_FILE      = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lp_owcs_cache.json")
PAGE_URL        = "https://liquipedia.net/overwatch/{}"

# 경기 길이 추정 (bestof → 시간)
DURATION = {1: timedelta(minutes=45), 3: timedelta(hours=1, minutes=30),
            5: timedelta(hours=2, minutes=30), 7: timedelta(hours=3, minutes=30)}

TZ_OFFSETS = {
    "UTC": 0, "GMT": 0, "WET": 0, "BST": 1, "CET": 1, "CEST": 2, "EET": 2, "EEST": 3,
    "MSK": 3, "AST": 3, "GST": 4, "IST": 5.5, "ICT": 7, "WIB": 7, "CST": 8, "SGT": 8,
    "PHT": 8, "HKT": 8, "AWST": 8, "KST": 9, "JST": 9, "AEST": 10, "AEDT": 11,
    "EST": -5, "EDT": -4, "CDT": -5, "MST": -7, "MDT": -6, "PST": -8, "PDT": -7,
}
GENERIC_HEADINGS = {"results", "result", "bracket", "brackets", "schedule", "matches", "match"}

_state: dict = {
    "pages":        [],     # 진행 중 페이지 제목
    "meta":         {},     # 제목 → {name, sdate, edate, city}
    "matches":      [],     # 경기 dict
    "brackets":     [],     # 대진표 구조
    "discovered_at": 0.0,
    "updated_at":   0.0,
    "finished_at":  {},     # 경기 id → 끝난 걸 처음 확인한 시각(epoch). 다음 일정 지연 계산용
}
_lock = asyncio.Lock()


def enabled() -> bool:
    return os.getenv("LP_SCHEDULE", "1").strip().lower() not in ("0", "false", "off", "no")


def norm(name: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", (name or "").casefold())


# ── 위키텍스트 파싱 ───────────────────────────────────────

def _template_end(text: str, start: int) -> int:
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
    """템플릿 본문의 최상위 |key=value (중첩 템플릿·링크 안의 | 는 무시)."""
    params, depth, cur, parts, i = {}, 0, [], [], 0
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
        if body[i] == "|" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(body[i])
        i += 1
    parts.append("".join(cur))
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip()] = re.sub(r"<!--.*?-->", "", v, flags=re.S).strip()
    return params


def _parse_date(raw: str) -> datetime | None:
    raw = (raw or "").strip()
    tz = re.search(r"\{\{\s*Abbr/(\w+)\s*\}\}", raw)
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


def _clean_heading(h: str) -> str:
    h = re.sub(r"\{\{\s*Stage\s*\|([^}|]*)[^}]*\}\}", r"\1", h, flags=re.I)
    h = re.sub(r"\{\{[^}]*\}\}", "", h)
    h = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", h)
    return h.strip(" =")


def _page_meta(title: str, text: str) -> dict:
    meta = {"name": "", "sdate": "", "edate": "", "city": ""}
    m = re.search(r"\{\{\s*Infobox league", text, re.I)
    if m:
        p = _top_params(text[m.start() + 2:_template_end(text, m.start()) - 2])
        meta.update(name=p.get("name", ""), sdate=p.get("sdate", ""), edate=p.get("edate", ""),
                    city=p.get("city", ""))
    return meta


def _match_record(p: dict, key: str, bestof: int) -> dict:
    t1, t2 = _opponent(p.get("opponent1", "")), _opponent(p.get("opponent2", ""))
    s1 = s2 = 0
    maps = []
    for k in sorted((k for k in p if re.fullmatch(r"map\d+", k)), key=lambda k: int(k[3:])):
        v = p[k]
        w = re.search(r"\|\s*winner\s*=\s*([12])\b", v)
        if w:
            s1 += w.group(1) == "1"
            s2 += w.group(1) == "2"
            def field(name):
                f = re.search(r"\|\s*" + name + r"\s*=\s*([^|}\n]*)", v)
                return f.group(1).strip() if f else ""
            maps.append({"map": field("map"), "winner": int(w.group(1)),
                         "score1": field("score1"), "score2": field("score2")})
    o1, o2 = _opp_score(p.get("opponent1", "")), _opp_score(p.get("opponent2", ""))
    if o1 is not None and o2 is not None and (o1 or o2):
        s1, s2 = o1, o2
    finished = (max(s1, s2) >= bestof // 2 + 1
                or p.get("finished", "").lower() in ("true", "1", "yes")
                or bool(p.get("walkover"))) and s1 != s2
    return {"key": key, "team1": t1, "team2": t2, "s1": s1, "s2": s2, "bestof": bestof,
            "finished": finished, "dt": _parse_date(p.get("date", "")), "maps": maps}


def parse_page(title: str, text: str) -> dict:
    """페이지 원문 → {meta, matches(raw), brackets}."""
    headings = [(m.start(), len(m.group(1)), _clean_heading(m.group(2)))
                for m in re.finditer(r"^(={2,6})(.+?)\1\s*$", text, re.M)]
    out = {"meta": _page_meta(title, text), "matches": [], "brackets": []}
    bestof = 5
    for c in re.finditer(r"\{\{\s*(Bracket|Matchlist|SingleMatch)\s*\|", text):
        start = c.start()
        if any(start < e for _, e in out.get("_spans", [])):
            continue
        end = _template_end(text, start)
        out.setdefault("_spans", []).append((start, end))
        body = text[start + 2:end - 2]
        head = re.search(r"\|\s*id\s*=\s*([A-Za-z0-9_]+)", body[:body.find("{{Match") if "{{Match" in body else len(body)])
        cid = head.group(1) if head else f"{norm(title)[:24]}{start}"
        tmpl = re.match(r"\s*Bracket\s*\|\s*([^|\n]+)", body) if c.group(1) == "Bracket" else None
        section, chain = "", {}
        for pos, lvl, h in headings:
            if pos < start:
                section = h
                chain = {k: v for k, v in chain.items() if k < lvl}
                chain[lvl] = h
        if any("showmatch" in norm(h) for h in chain.values()):
            continue                                 # 쇼매치는 경기 알림에서 제외 (special_events.json 으로)
        rows = []
        for i, mm in enumerate(re.finditer(r"\|\s*(?:(R\d+M\d+|M\d+)\s*=\s*)?\{\{\s*Match\b", body)):
            ms = mm.start() + mm.group(0).index("{{")
            p = _top_params(body[ms + 2:_template_end(body, ms) - 2])
            if p.get("bestof", "").isdigit():
                bestof = int(p["bestof"])
            key = mm.group(1) or f"M{i + 1}"
            rec = _match_record(p, key, bestof)
            comments = re.findall(r"<!--(.*?)-->", body[:mm.start()], re.S)
            rec.update(id=f"lp_{cid}_{key}", section=section, page=title,
                       comment=comments[-1].strip() if comments else "")
            rows.append(rec)
        out["matches"].extend(rows)
        if c.group(1) == "Bracket" and rows:
            out["brackets"].append({"cid": cid, "page": title, "section": section,
                                    "template": tmpl.group(1).strip() if tmpl else "",
                                    "rows": [{"id": r["id"], "key": r["key"], "comment": r["comment"],
                                              "bestof": r["bestof"]} for r in rows]})
    out.pop("_spans", None)
    return out


# ── 경기 dict (알림·이미지 공용 모양) ─────────────────────

def _tournament_name(page: str, meta: dict) -> str:
    """페이지(또는 상위 페이지)의 Infobox 이름. 없으면 제목으로 만든다."""
    parts = page.split("/")
    for n in range(len(parts), 0, -1):
        name = meta.get("/".join(parts[:n]), {}).get("name")
        if name:
            return name
    return page.replace("Overwatch Champions Series", "OWCS").replace("/", " ")


def _to_match(r: dict, meta: dict) -> dict | None:
    if not r["dt"]:
        return None                                  # 시각 미정 경기는 알림 불가
    name = _tournament_name(r["page"], meta)
    sec = r["section"]
    label = f"{name} · {sec}" if sec and norm(sec) not in GENERIC_HEADINGS and norm(sec) not in norm(name) else name
    m = {
        "id":       r["id"],
        "dt":       r["dt"],
        "end":      r["dt"] + DURATION.get(r["bestof"], timedelta(hours=2)),
        "team1":    r["team1"] or "TBD",
        "team2":    r["team2"] or "TBD",
        "score1":   r["s1"] if r["finished"] else None,
        "score2":   r["s2"] if r["finished"] else None,
        "finished": r["finished"],
        "label":    label,
        "url":      PAGE_URL.format(quote(r["page"].replace(" ", "_"), safe="/")),
        "bestof":   r["bestof"],
        "maps":     r.get("maps", []),        # 끝난 맵 [{map, winner(1|2), score1, score2}]
        "source":   "liquipedia",
    }
    if not r["finished"] and (r["s1"] or r["s2"]):
        m.update(live_score1=r["s1"], live_score2=r["s2"])
    return m


# ── 가져오기 ──────────────────────────────────────────────

def _excluded(title: str) -> bool:
    raw = os.getenv("LP_EXCLUDE", DEFAULT_EXCLUDE)
    if raw.strip().lower() == "none":
        return False
    words = {norm(w) for w in raw.split(";") if w.strip()}
    return any(norm(seg) in words for seg in title.split("/")[2:])


async def _list_pages() -> list[str] | None:
    fixed = [p.strip().replace("_", " ") for p in re.split(r"[;\n]", os.getenv("LP_PAGES", "")) if p.strip()]
    if fixed:
        return fixed
    now = datetime.now(KST)
    years = {now.year}
    if now.month >= 11:
        years.add(now.year + 1)
    if now.month == 1:
        years.add(now.year - 1)
    titles = []
    for y in sorted(years):
        params = {"action": "query", "list": "allpages", "apprefix": SERIES_PREFIX.format(year=y),
                  "apnamespace": "0", "apfilterredir": "nonredirects", "aplimit": "500", "formatversion": "2"}
        while True:
            data = await liquipedia.wiki_query(params, max_wait=MAX_WAIT)
            if not data or "query" not in data:
                return None
            titles += [p["title"] for p in data["query"].get("allpages", [])]
            cont = data.get("continue", {}).get("apcontinue")
            if not cont:
                break
            params = {**params, "apcontinue": cont}
    return [t for t in titles if not _excluded(t)]


async def _contents(titles: list[str]) -> dict | None:
    """제목 → 원문. 50개씩 묶어 요청."""
    out = {}
    for i in range(0, len(titles), BATCH):
        chunk = titles[i:i + BATCH]
        data = await liquipedia.wiki_query({
            "action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
            "titles": "|".join(chunk), "formatversion": "2",
        }, max_wait=MAX_WAIT)
        if not data or "query" not in data:
            return None
        for p in data["query"].get("pages", []):
            revs = p.get("revisions") or []
            if revs:
                out[p["title"]] = revs[0].get("slots", {}).get("main", {}).get("content", "")
    return out


def _active(meta: dict, rows: list, now: datetime) -> bool:
    if any(r["dt"] and now - WINDOW_PAST <= r["dt"] <= now + WINDOW_FUTURE for r in rows):
        return True
    try:
        s = datetime.fromisoformat(meta.get("sdate", "")).replace(tzinfo=KST)
        e = datetime.fromisoformat(meta.get("edate", "") or meta.get("sdate", "")).replace(tzinfo=KST)
        return s - WINDOW_FUTURE <= now <= e + timedelta(days=1)
    except ValueError:
        return False


def _build(texts: dict, keep_all: bool) -> tuple[list, dict, list, list]:
    now = datetime.now(KST)
    parsed = {t: parse_page(t, x) for t, x in texts.items()}
    meta = {**_state["meta"], **{t: p["meta"] for t, p in parsed.items()}}
    pages = [t for t, p in parsed.items() if keep_all or _active(p["meta"], p["matches"], now)]
    matches, seen, brackets = [], set(), []
    for t in pages:
        for r in parsed[t]["matches"]:
            m = _to_match(r, meta)
            if not m or m["id"] in seen:
                continue
            seen.add(m["id"])
            matches.append(m)
        brackets += parsed[t]["brackets"]
    # 같은 경기가 두 페이지에 있으면 하나만 (팀·시각 기준)
    uniq = {}
    for m in matches:
        uniq.setdefault((frozenset((norm(m["team1"]), norm(m["team2"]))), m["dt"]), m)
    return pages, meta, sorted(uniq.values(), key=lambda m: m["dt"]), brackets


def _live_soon(matches: list) -> bool:
    now = datetime.now(KST)
    return any(not m["finished"] and now - timedelta(hours=4) <= m["dt"] <= now + timedelta(minutes=40)
               for m in matches)


def _stamp_finished(new: list):
    """이번에 새로 '종료'가 된 경기의 종료 시각을 기록 (처음 보는 경기는 기록하지 않음)."""
    prev = {m["id"]: m["finished"] for m in _state["matches"]}
    fa = _state.setdefault("finished_at", {})
    now = time.time()
    for m in new:
        if m["finished"] and prev.get(m["id"]) is False and m["id"] not in fa:
            fa[m["id"]] = now
    # 오래된 기록 정리 (3일)
    for k in [k for k, v in fa.items() if now - v > 3 * 86400]:
        del fa[k]


def finished_at(mid: str) -> datetime | None:
    v = _state.get("finished_at", {}).get(mid)
    return datetime.fromtimestamp(v, KST) if v else None


async def _discover() -> bool:
    titles = await _list_pages()
    if titles is None:
        return False
    texts = await _contents(titles)
    if texts is None:
        return False
    pages, meta, matches, brackets = _build(texts, keep_all=bool(os.getenv("LP_PAGES", "").strip()))
    _stamp_finished(matches)
    # 진행 중 페이지의 상위 페이지 이름(Infobox)만 남겨 둔다
    _state.update(pages=pages, meta={t: meta[t] for t in meta if any(p.startswith(t) for p in pages)},
                  matches=matches, brackets=brackets, discovered_at=time.time(), updated_at=time.time())
    print(f"Liquipedia: 페이지 {len(titles)}개 확인 → 진행 중 {len(pages)}개, 경기 {len(matches)}개"
          + (f" ({', '.join(pages[:4])}{' …' if len(pages) > 4 else ''})" if pages else ""))
    return True


async def _refresh() -> bool:
    if not _state["pages"]:
        return True
    texts = await _contents(_state["pages"])
    if texts is None:
        return False
    _, meta, matches, brackets = _build(texts, keep_all=True)
    _stamp_finished(matches)
    _state.update(matches=matches, brackets=brackets, updated_at=time.time())
    done = sum(1 for m in matches if m["finished"])
    print(f"Liquipedia: 경기 {len(matches)}개 갱신 (종료 {done})")
    return True


async def fetch_matches(force: bool = False) -> list:
    """진행 중 대회의 경기 목록 (시각순). 실패하면 마지막으로 받은 값."""
    if not enabled():
        return []
    if not _state["updated_at"]:
        _load_cache()
    try:
        base_ttl = int(os.getenv("LP_RESULTS_TTL", "1800"))
    except ValueError:
        base_ttl = 1800
    ttl = min(LIVE_TTL, base_ttl) if _live_soon(_state["matches"]) else base_ttl
    now = time.time()
    need_disc = force or now - _state["discovered_at"] >= DISCOVER_TTL
    need_ref = now - _state["updated_at"] >= ttl
    if not (need_disc or need_ref):
        return _state["matches"]
    async with _lock:
        now = time.time()
        if now - _state["discovered_at"] >= DISCOVER_TTL or force:
            ok = await _discover()
        elif now - _state["updated_at"] >= ttl:
            ok = await _refresh()
        else:
            return _state["matches"]
        if ok:
            _save_cache()
        else:
            # 실패(429·네트워크 등): 2분 뒤 다시 시도, 그동안은 이전 값
            _state["updated_at"] = time.time() - ttl + 120
            if now - _state["discovered_at"] >= DISCOVER_TTL:
                _state["discovered_at"] = time.time() - DISCOVER_TTL + 600
        return _state["matches"]


# ── 대진표 구조 ───────────────────────────────────────────

def _section_of(comment: str) -> str:
    c = comment.lower()
    if "grand final" in c:
        return "GF"
    if "lower" in c or "loser" in c:
        return "LB"
    if "upper" in c or "winner" in c:
        return "UB"
    return ""


def _round_name(comment: str, key: str) -> str:
    c = re.sub(r"\s+", " ", comment).strip()
    c = re.sub(r"^Upper Bracket ", "UB ", c, flags=re.I)
    c = re.sub(r"^Lower Bracket ", "LB ", c, flags=re.I)
    if c:
        return c
    r = re.match(r"R(\d+)", key)
    return f"Round {r.group(1)}" if r else key


def _ft(bestof: int) -> str:
    return f"{bestof // 2 + 1}선승"


REGION_WORDS = {"asia", "korea", "na", "northamerica", "emea", "china", "japan", "pacific", "japanpacific"}


def region_of(page: str) -> str:
    """대회 페이지 → 'international'(국제전) / 'korea'(한국·아시아) / 'other'(그 외 지역).
    예) .../2026/World Finals → international, .../2026/Asia/Stage 2/Korea → korea"""
    segs = [norm(x) for x in page.split("/")[2:]]
    if not any(x in REGION_WORDS for x in segs):
        return "international"
    if "korea" in segs or ("asia" in segs and not {"japan", "pacific", "japanpacific"} & set(segs)):
        return "korea"
    return "other"


def bracket_models(matches: list) -> list:
    """진행 중 대진표들 → 그리기용 구조. 경기는 matches(시각 보정까지 끝난 목록)에서 id로 찾는다."""
    by_id = {m["id"]: m for m in matches}
    models = []
    for b in _state["brackets"]:
        rows = [r for r in b["rows"] if r["id"] in by_id]
        if not rows:
            continue
        double = any(_section_of(r["comment"]) == "LB" for r in rows)
        cols: dict[tuple, list] = {}
        order: list[tuple] = []
        gf = None
        for r in rows:
            sec = _section_of(r["comment"]) if double else "ALL"
            if double and sec == "GF":
                gf = r
                continue
            if double and not sec:
                sec = "UB"
            name = _round_name(r["comment"], r["key"])
            k = (sec, name)
            if k not in cols:
                cols[k] = []
                order.append(k)
            cols[k].append(r)
        def mnum(r):
            x = re.search(r"M(\d+)$", r["key"])
            return int(x.group(1)) if x else 0
        sections = []
        for sec, title in (("UB", "승자조 (Upper Bracket)"), ("LB", "패자조 (Lower Bracket)"), ("ALL", "대진표")):
            rounds = [{"name": k[1], "bo": _ft(cols[k][0]["bestof"]),
                       "matches": [r["id"] for r in sorted(cols[k], key=mnum)]}
                      for k in order if k[0] == sec]
            if rounds:
                sections.append({"name": title, "rounds": rounds})
        # 연결선: 같은 구역 다음 열 — 경기 수가 같으면 i→i, 절반이면 i→i//2
        feeders: dict[str, list] = {}
        for s in sections:
            for a, b2 in zip(s["rounds"], s["rounds"][1:]):
                na, nb = len(a["matches"]), len(b2["matches"])
                for i, mid in enumerate(a["matches"]):
                    j = i if na == nb else (i // 2 if na == nb * 2 else None)
                    if j is not None:
                        feeders.setdefault(b2["matches"][j], []).append(mid)
        grand = None
        if gf:
            grand = {"name": "Grand Final", "bo": _ft(gf["bestof"]), "match": gf["id"]}
            feeders[gf["id"]] = [s["rounds"][-1]["matches"][-1] for s in sections if s["rounds"]]
        # 경기 번호: 시작 시각 순 (OWTICS·방송 표기와 같음)
        ids = [r["id"] for r in rows]
        numbers = {mid: n for n, mid in enumerate(sorted(ids, key=lambda x: (by_id[x]["dt"], x)), start=1)}
        meta = _state["meta"]
        name = _tournament_name(b["page"], meta)
        info = next((meta[p] for p in sorted(meta, key=len, reverse=True) if b["page"].startswith(p) and meta[p].get("sdate")), {})
        period = ""
        try:
            s_ = datetime.fromisoformat(info["sdate"])
            e_ = datetime.fromisoformat(info.get("edate") or info["sdate"])
            period = f"{s_.month}월 {s_.day}일 – {e_.month}월 {e_.day}일" + (f" · {info['city']}" if info.get("city") else "")
        except (KeyError, ValueError):
            pass
        fts = []
        for s in sections:
            for r in s["rounds"]:
                if r["bo"] not in fts:
                    fts.append(r["bo"])
        fmt = ("더블 엘리미네이션" if double else "싱글 엘리미네이션") + " · " + ", ".join(fts)
        if grand:
            fmt += f" (결승 {grand['bo']})"
        models.append({
            "title": name + (f" · {b['section']}" if b["section"] and norm(b["section"]) not in GENERIC_HEADINGS else ""),
            "period": period, "format": fmt, "sections": sections, "grand_final": grand,
            "feeders": feeders, "numbers": numbers, "ids": ids, "region": region_of(b["page"]),
        })
    return models


def pick_bracket(models: list, matches: list, region: str | None = None) -> dict | None:
    """지금과 가장 가까운 경기가 있는 대진표. region 을 주면 그 구분(international/korea)만."""
    if region:
        models = [md for md in models if md.get("region") == region]
    if not models:
        return None
    now = datetime.now(KST)
    by_id = {m["id"]: m for m in matches}
    def score(md):
        return min(abs((by_id[i]["dt"] - now).total_seconds()) for i in md["ids"] if i in by_id)
    return min(models, key=score)


# ── 디스크 캐시 (재시작해도 바로 알림 가능) ────────────────

def _save_cache():
    try:
        data = {**_state, "matches": [{**m, "dt": m["dt"].isoformat(), "end": m["end"].isoformat()}
                                      for m in _state["matches"]]}
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        print(f"Liquipedia: 캐시 저장 실패: {e}")


def _load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        data["matches"] = [{**m, "dt": datetime.fromisoformat(m["dt"]), "end": datetime.fromisoformat(m["end"])}
                           for m in data.get("matches", [])]
        _state.update(data)
        print(f"Liquipedia: 디스크 캐시 로드: 페이지 {len(_state['pages'])}개, 경기 {len(_state['matches'])}개")
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"Liquipedia: 캐시 읽기 실패: {e}")
