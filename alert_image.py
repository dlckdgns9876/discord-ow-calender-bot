"""알림 카드 이미지 — 경기 시작 전 알림 · 특별 일정 알림 · 경기 결과 알림.

종합 이미지(gcal_image)와 같은 흰 배경 + 로고 누끼 스타일.
"""

import io
from datetime import datetime

from PIL import Image, ImageDraw

import gcal_owcs
from gcal_image import (BG, DAY_BAR, DIM, GOLD, GRAY, LINE, PURPLE, RED, TEXT, WEEKDAY,
                        _logos, _truncate)
from owcs_image import FONT_BOLD, FONT_REGULAR, _font

KST = gcal_owcs.KST

W        = 1000
PAD      = 36
ORANGE   = (240, 128, 20)
EVENT_BG = (246, 242, 255)
WIN_BG   = (255, 246, 232)


def _png(img: Image.Image) -> io.BytesIO:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _ampm(dt: datetime) -> str:
    h = dt.hour % 12 or 12
    return f"{'오전' if dt.hour < 12 else '오후'} {h}:{dt:%M}"


def _date(dt: datetime) -> str:
    return f"{dt.month}/{dt.day}({WEEKDAY[dt.weekday()]})"


def _short_label(label: str) -> str:
    return (label or "OWCS").replace("Overwatch Champions Series", "OWCS")


def _bo_text(m: dict) -> str:
    bo = m.get("bestof")
    return f"{bo}전 {bo // 2 + 1}선승" if bo else ""


def _center(draw, text, font, cx, y, fill):
    draw.text((cx - draw.textlength(text, font=font) / 2, y), text, font=font, fill=fill)


def _paste_logo(img, logo, cx, cy):
    if logo:
        img.paste(logo, (int(cx - logo.width / 2), int(cy - logo.height / 2)), logo)


def _footer(draw, h, text):
    draw.line([(0, h - 44), (W, h - 44)], fill=LINE)
    draw.text((PAD, h - 32), text, font=_font(FONT_REGULAR, 13), fill=DIM)


def _source(matches) -> str:
    if any(m.get("source") == "liquipedia" for m in matches):
        return "출처: Liquipedia (CC-BY-SA)"
    return "출처: OWTICS.GG"


# ── 시작 전 알림 ──────────────────────────────────────────

async def draw_reminder(m: dict, lead: int, now: datetime | None = None) -> io.BytesIO:
    """'경기 시작 15분 전' 카드. 특별 일정(kind=event)이면 보라색 카드."""
    now = now or datetime.now(KST)
    event = gcal_owcs.is_event(m)
    H = 400 if not event else 300
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    band = PURPLE if event else (RED if lead <= 15 else ORANGE)
    draw.rectangle([0, 0, W, 86], fill=band)
    title = f"{'일정' if event else '경기'} 시작 {lead}분 전"
    draw.text((PAD, 20), title, font=_font(FONT_BOLD, 36), fill=(255, 255, 255))
    t = f"{_date(m['dt'])}  {_ampm(m['dt'])}"
    f_t = _font(FONT_BOLD, 24)
    draw.text((W - PAD - draw.textlength(t, font=f_t), 30), t, font=f_t, fill=(255, 255, 255))

    sub = _short_label(m.get("label"))
    bo = _bo_text(m)
    f_sub = _font(FONT_REGULAR, 18)
    sub = _truncate(draw, sub + (f"  ·  {bo}" if bo else ""), f_sub, W - 2 * PAD - 260)
    draw.text((PAD, 104), sub, font=f_sub, fill=GRAY)
    if m.get("delay") and m.get("planned_dt"):
        note = f"앞 경기 지연 +{m['delay']}분 (원래 {m['planned_dt']:%H:%M})"
        f_note = _font(FONT_BOLD, 17)
        draw.text((W - PAD - draw.textlength(note, font=f_note), 104), note, font=f_note, fill=band)

    if event:
        draw.rounded_rectangle([PAD, 148, W - PAD, 232], radius=14, fill=EVENT_BG)
        _center(draw, _truncate(draw, m["title"], _font(FONT_BOLD, 40), W - 4 * PAD),
                _font(FONT_BOLD, 40), W / 2, 164, PURPLE)
        _footer(draw, H, f"{_ampm(m['dt'])} ~ {_ampm(m['end'])}")
        return _png(img)

    logos = await _logos({m["team1"], m["team2"]}, size=120)
    f_name = _font(FONT_BOLD, 28)
    for team, cx in ((m["team1"], W * 0.24), (m["team2"], W * 0.76)):
        tbd = not team or team.upper() == "TBD"
        if team in logos:
            _paste_logo(img, logos[team], cx, 218)
        else:
            draw.ellipse([cx - 52, 166, cx + 52, 270], outline=LINE, width=3)
            _center(draw, "?" if tbd else team[:2].upper(), _font(FONT_BOLD, 40), cx, 192, DIM)
        _center(draw, _truncate(draw, "TBD" if tbd else team, f_name, 330), f_name, cx, 292,
                GRAY if tbd else TEXT)

    _center(draw, "VS", _font(FONT_BOLD, 44), W / 2, 176, band)
    _center(draw, f"{m['dt']:%H:%M}", _font(FONT_BOLD, 30), W / 2, 236, TEXT)
    mins = max(int((m["dt"] - now).total_seconds() // 60), 0)
    _center(draw, f"{mins}분 후 시작", _font(FONT_REGULAR, 16), W / 2, 276, GRAY)
    _footer(draw, H, "공식 방송: SOOP owesports  ·  " + _source([m]))
    return _png(img)


# ── 결과 알림 ─────────────────────────────────────────────

async def draw_results(results: list, upcoming: list | None = None, now: datetime | None = None) -> io.BytesIO:
    """새로 끝난 경기 결과(큰 점수판) + 다음 경기 목록."""
    now = now or datetime.now(KST)
    upcoming = upcoming or []
    RES_H, UP_H, HEAD, SEC = 132, 60, 104, 48
    H = HEAD + len(results) * RES_H + (SEC + len(upcoming) * UP_H if upcoming else 0) + 60
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, W, 6], fill=GOLD)
    draw.text((PAD, 24), "경기 결과", font=_font(FONT_BOLD, 34), fill=TEXT)
    sub = _short_label(results[0].get("label") if results else "")
    draw.text((PAD, 70), _truncate(draw, sub, _font(FONT_REGULAR, 17), 640), font=_font(FONT_REGULAR, 17), fill=GRAY)
    stamp = f"{now:%m.%d %H:%M} KST"
    f_st = _font(FONT_REGULAR, 14)
    draw.text((W - PAD - draw.textlength(stamp, font=f_st), 34), stamp, font=f_st, fill=DIM)

    teams = {t for m in results + upcoming if not gcal_owcs.is_event(m) for t in (m["team1"], m["team2"])}
    big = await _logos(teams, size=72)
    small = {t: lg.resize((36, 36)) for t, lg in big.items()}

    y = HEAD
    f_name, f_lose = _font(FONT_BOLD, 26), _font(FONT_REGULAR, 26)
    f_score = _font(FONT_BOLD, 54)
    for m in results:
        draw.line([(PAD, y), (W - PAD, y)], fill=LINE)
        cy = y + RES_H // 2
        w1 = m["score1"] > m["score2"]
        # 이긴 쪽 배경
        wx0, wx1 = (PAD, W / 2 - 70) if w1 else (W / 2 + 70, W - PAD)
        draw.rounded_rectangle([wx0, y + 12, wx1, y + RES_H - 12], radius=12, fill=WIN_BG)
        draw.text((PAD + 6, y + 16), f"{_date(m['dt'])} {m['dt']:%H:%M}", font=_font(FONT_REGULAR, 13), fill=DIM)
        for i, (team, side) in enumerate(((m["team1"], -1), (m["team2"], 1))):
            win = (i == 0) == w1
            lx = W / 2 + side * 330
            if team in big:
                _paste_logo(img, big[team], lx, cy + 6)
            font = f_name if win else f_lose
            name = _truncate(draw, team, font, 190)
            tw = draw.textlength(name, font=font)
            nx = (lx + 50) if side < 0 else (lx - 50 - tw)
            draw.text((nx, cy - 10), name, font=font, fill=TEXT if win else DIM)
            if win:
                tag = "WIN"
                f_tag = _font(FONT_BOLD, 13)
                tx = nx if side < 0 else nx + tw - draw.textlength(tag, font=f_tag)
                draw.text((tx, cy - 30), tag, font=f_tag, fill=GOLD)
        s1, s2 = str(m["score1"]), str(m["score2"])
        colon = draw.textlength(":", font=f_score)
        _center(draw, ":", f_score, W / 2, cy - 30, DIM)
        draw.text((W / 2 - colon / 2 - 16 - draw.textlength(s1, font=f_score), cy - 30), s1,
                  font=f_score, fill=GOLD if w1 else DIM)
        draw.text((W / 2 + colon / 2 + 16, cy - 30), s2, font=f_score, fill=DIM if w1 else GOLD)
        y += RES_H

    if upcoming:
        draw.rectangle([0, y, W, y + SEC - 8], fill=DAY_BAR)
        draw.text((PAD, y + 9), "다음 경기", font=_font(FONT_BOLD, 18), fill=TEXT)
        y += SEC
        f_up, f_time = _font(FONT_BOLD, 19), _font(FONT_REGULAR, 16)
        for m in upcoming:
            cy = y + UP_H // 2
            when = (f"{_date(m['dt'])} 앞 경기 후" if m.get("waiting")
                    else f"{_date(m['dt'])} {m['dt']:%H:%M}" + (f" (+{m['delay']}분)" if m.get("delay") else ""))
            draw.text((PAD, cy - 10), when, font=f_time, fill=GRAY)
            if gcal_owcs.is_event(m):
                draw.rounded_rectangle([250, y + 8, W - PAD, y + UP_H - 8], radius=10, fill=EVENT_BG)
                _center(draw, m["title"], f_up, (250 + W - PAD) / 2, cy - 12, PURPLE)
            else:
                cx = (250 + W - PAD) / 2
                _center(draw, "vs", f_time, cx, cy - 10, DIM)
                for team, side in ((m["team1"], -1), (m["team2"], 1)):
                    name = _truncate(draw, team, f_up, 230)
                    tw = draw.textlength(name, font=f_up)
                    nx = cx - 40 - tw if side < 0 else cx + 40
                    draw.text((nx, cy - 12), name, font=f_up, fill=GRAY if team.upper() == "TBD" else TEXT)
                    if team in small:
                        lx = nx - 46 if side < 0 else nx + tw + 10
                        img.paste(small[team], (int(lx), int(cy - 18)), small[team])
            draw.line([(PAD, y + UP_H), (W - PAD, y + UP_H)], fill=LINE)
            y += UP_H

    _footer(draw, H, _source(results))
    return _png(img)


# ── 맵 종료 알림 ──────────────────────────────────────────

MAP_BLUE = (24, 120, 210)


def _fmt_map_score(v: str) -> str:
    """'141.97' → '141.97m' (푸시 맵 거리), 그 외 그대로."""
    return f"{v}m" if v and "." in v else (v or "-")


async def draw_map_update(m: dict, now: datetime | None = None) -> io.BytesIO:
    """'MAP N 종료' 카드 — 현재 세트 스코어 + 맵별 결과."""
    now = now or datetime.now(KST)
    maps = m.get("maps") or []
    s1, s2 = m.get("live_score1", 0), m.get("live_score2", 0)
    ROW = 46
    H = 360 + len(maps) * ROW + 60
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, W, 86], fill=MAP_BLUE)
    draw.text((PAD, 20), f"MAP {len(maps)} 종료", font=_font(FONT_BOLD, 36), fill=(255, 255, 255))
    bo = _bo_text(m)
    right = bo or f"{now:%H:%M}"
    f_r = _font(FONT_BOLD, 24)
    draw.text((W - PAD - draw.textlength(right, font=f_r), 30), right, font=f_r, fill=(255, 255, 255))
    f_sub = _font(FONT_REGULAR, 18)
    draw.text((PAD, 104), _truncate(draw, _short_label(m.get("label")), f_sub, W - 2 * PAD), font=f_sub, fill=GRAY)

    logos = await _logos({m["team1"], m["team2"]}, size=96)
    f_name = _font(FONT_BOLD, 26)
    lead = 1 if s1 > s2 else 2 if s2 > s1 else 0
    for i, (team, cx) in enumerate(((m["team1"], W * 0.2), (m["team2"], W * 0.8)), start=1):
        if team in logos:
            _paste_logo(img, logos[team], cx, 198)
        _center(draw, _truncate(draw, team, f_name, 300), f_name, cx, 256, TEXT)
    f_score = _font(FONT_BOLD, 72)
    colon = draw.textlength(":", font=f_score)
    _center(draw, ":", f_score, W / 2, 152, DIM)
    a, b = str(s1), str(s2)
    draw.text((W / 2 - colon / 2 - 22 - draw.textlength(a, font=f_score), 152), a, font=f_score,
              fill=GOLD if lead == 1 else TEXT if lead == 0 else DIM)
    draw.text((W / 2 + colon / 2 + 22, 152), b, font=f_score, fill=GOLD if lead == 2 else TEXT if lead == 0 else DIM)
    # 매치 포인트
    bo_n = m.get("bestof")
    if bo_n:
        need = bo_n // 2 + 1
        mp = [t for t, s in ((m["team1"], s1), (m["team2"], s2)) if s == need - 1]
        if mp:
            note = "매치 포인트: " + " · ".join(mp)
            _center(draw, note, _font(FONT_BOLD, 18), W / 2, 252, RED)
        else:
            _center(draw, f"{need}선승", _font(FONT_REGULAR, 16), W / 2, 254, GRAY)

    # 맵별 결과
    y = 300
    draw.rectangle([0, y, W, y + 44], fill=DAY_BAR)
    draw.text((PAD, y + 11), "맵 결과", font=_font(FONT_BOLD, 18), fill=TEXT)
    y += 52
    f_map, f_ms, f_w = _font(FONT_REGULAR, 18), _font(FONT_BOLD, 18), _font(FONT_BOLD, 18)
    for n, mp in enumerate(maps, start=1):
        cy = y + ROW // 2
        latest = n == len(maps)
        if latest:
            draw.rounded_rectangle([PAD - 10, y + 3, W - PAD + 10, y + ROW - 3], radius=8, fill=(236, 245, 255))
        draw.text((PAD, cy - 11), f"MAP {n}", font=_font(FONT_BOLD, 16), fill=MAP_BLUE if latest else GRAY)
        draw.text((PAD + 90, cy - 12), _truncate(draw, mp["map"] or "-", f_map, 300), font=f_map, fill=TEXT)
        sc = f"{_fmt_map_score(mp['score1'])} : {_fmt_map_score(mp['score2'])}"
        _center(draw, sc, f_ms, W / 2 + 60, cy - 12, TEXT)
        winner = m["team1"] if mp["winner"] == 1 else m["team2"]
        wname = _truncate(draw, winner, f_w, 220)
        wx = W - PAD - draw.textlength(wname, font=f_w)
        draw.text((wx, cy - 12), wname, font=f_w, fill=GOLD)
        small = logos.get(winner)
        if small:
            sm = small.resize((28, 28))
            img.paste(sm, (int(wx - 36), int(cy - 14)), sm)
        draw.line([(PAD, y + ROW), (W - PAD, y + ROW)], fill=LINE)
        y += ROW
    _footer(draw, H, _source([m]))
    return _png(img)
