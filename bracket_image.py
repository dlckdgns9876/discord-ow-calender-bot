"""대진표(포맷) 이미지 — Liquipedia 대진표 구조(lp_owcs.bracket_models) + 경기 결과."""

import io
from datetime import datetime

from PIL import Image, ImageDraw

import gcal_owcs
import gcal_image
from owcs_image import FONT_BOLD, FONT_REGULAR, _font

KST = gcal_owcs.KST

PAD      = 32
HEAD_H   = 120
SEC_H    = 44      # 구역 제목(승자조/패자조)
ROUND_H  = 30      # 라운드 이름 줄
BOX_W    = 210
BOX_H    = 78
COL_GAP  = 46
SLOT     = BOX_H + 20
BOX_HDR  = 22
ROW_H    = (BOX_H - BOX_HDR) // 2
LOGO_SM  = 20

BG       = (255, 255, 255)
SEC_BG   = (243, 245, 249)
LINE     = (220, 224, 232)
CONNECT  = (190, 196, 208)
TEXT     = (22, 26, 42)
GRAY     = (108, 114, 136)
DIM      = (170, 175, 190)
RED      = (222, 38, 50)
GREEN_BG = (236, 249, 241)
ORANGE   = (232, 118, 0)


def _resolve(bracket: dict, matches: list) -> dict:
    """경기 id → {m, teams[2], holders[2], winner idx}."""
    by_id = {m["id"]: m for m in matches if not gcal_owcs.is_event(m)}
    out = {}
    for mid in bracket["ids"]:
        m = by_id.get(mid)
        teams = [None, None]
        if m:
            for i, name in enumerate((m["team1"], m["team2"])):
                if name and name.upper() != "TBD":
                    teams[i] = name
        winner = None
        if m and m["finished"] and m["score1"] != m["score2"]:
            winner = 0 if m["score1"] > m["score2"] else 1
        out[mid] = {"m": m, "teams": teams, "holders": ["TBD", "TBD"], "winner": winner}
    return out


def _layout(bracket: dict) -> tuple[dict, int, int]:
    """경기 id → (x, y_center). 첫 라운드는 고르게, 이후는 이어지는 앞 경기들의 가운데."""
    pos: dict[str, tuple[int, int]] = {}
    feeders = bracket.get("feeders", {})
    y = HEAD_H
    max_cols = max(len(s["rounds"]) for s in bracket["sections"])
    for sec in bracket["sections"]:
        top = y + SEC_H + ROUND_H
        rows = max(len(r["matches"]) for r in sec["rounds"])
        for col, rnd in enumerate(sec["rounds"]):
            x = PAD + col * (BOX_W + COL_GAP)
            n = len(rnd["matches"])
            for k, mid in enumerate(rnd["matches"]):
                f = [pos[i][1] for i in feeders.get(mid, []) if i in pos]
                if col and f:
                    yc = sum(f) // len(f)
                else:
                    span = rows * SLOT
                    yc = top + int((k + 0.5) * span / n)
                pos[mid] = (x, yc)
        y = top + rows * SLOT + 10
    gf = bracket.get("grand_final")
    gf_col = max_cols if gf else max_cols - 1
    if gf:
        f = [pos[i][1] for i in feeders.get(gf["match"], []) if i in pos]
        yc = sum(f) // len(f) if f else HEAD_H + 200
        pos[gf["match"]] = (PAD + gf_col * (BOX_W + COL_GAP), yc)
    width = PAD * 2 + (gf_col + 1) * BOX_W + gf_col * COL_GAP
    return pos, max(width, 760), y + 40


SHORT = {
    "crazyraccoon": "CR", "zetadivision": "ZETA", "dallasfuel": "DAL", "teamliquid": "TL",
    "teampeps": "PEPS", "spacestationgaming": "SSG", "allgamers": "AG", "varrel": "VL",
    "twistedminds": "TM", "weibogaming": "WBG", "torontodefiant": "TOR", "geekayesports": "GK",
    "teamfalcons": "FLC", "zanesports": "ZAN", "newmetaesports": "NEW",
}


def short_name(team: str) -> str:
    """대진표 칸이 좁아 긴 이름은 약어로. 모르는 이름은 그대로(길면 잘라서)."""
    import re as _re
    return SHORT.get(_re.sub(r"[^0-9a-z ]", "", team.casefold()).replace(" ", ""), team)


def _fit(draw, text: str, font, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…"


def _connect(draw, src: tuple, dst: tuple):
    sx, sy = src[0] + BOX_W, src[1]
    dx, dy = dst[0], dst[1]
    mx = dx - COL_GAP // 2
    draw.line([(sx, sy), (mx, sy), (mx, dy), (dx, dy)], fill=CONNECT, width=2)


async def draw_bracket(bracket: dict, matches: list, now: datetime | None = None) -> io.BytesIO:
    now = now or datetime.now(KST)
    res = _resolve(bracket, matches)
    pos, width, height = _layout(bracket)
    numbers = bracket.get("numbers", {})

    img = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(img)

    f_title = _font(FONT_BOLD, 30)
    f_sub   = _font(FONT_REGULAR, 16)
    f_fmt   = _font(FONT_BOLD, 16)
    f_sec   = _font(FONT_BOLD, 18)
    f_round = _font(FONT_BOLD, 14)
    f_hdr   = _font(FONT_REGULAR, 12)
    f_team  = _font(FONT_BOLD, 15)
    f_lose  = _font(FONT_REGULAR, 15)
    f_seed  = _font(FONT_REGULAR, 12)
    f_score = _font(FONT_BOLD, 16)

    all_teams = {t for r in res.values() for t in r["teams"] if t}
    logos48 = await gcal_image._logos(all_teams)
    logos = {}
    for t, lg in logos48.items():
        small = lg.copy()
        small.thumbnail((LOGO_SM, LOGO_SM), Image.LANCZOS)
        logos[t] = small

    # ── 헤더 ──
    draw.text((PAD, 22), bracket.get("title", "").replace("Overwatch Champions Series", "OWCS"), font=f_title, fill=TEXT)
    draw.text((PAD, 66), "포맷", font=f_fmt, fill=TEXT)
    draw.text((PAD + 44, 66), bracket.get("format", ""), font=f_sub, fill=GRAY)
    if bracket.get("period"):
        draw.text((PAD + 44, 90), bracket["period"], font=f_hdr, fill=DIM)
    stamp = f"{now:%m.%d %H:%M} KST 기준"
    draw.text((width - PAD - draw.textlength(stamp, font=f_hdr), 30), stamp, font=f_hdr, fill=DIM)
    draw.line([(0, HEAD_H - 8), (width, HEAD_H - 8)], fill=LINE, width=2)

    # ── 구역 제목 · 라운드 이름 ──
    y = HEAD_H
    for sec in bracket["sections"]:
        draw.rectangle([0, y, width, y + SEC_H - 8], fill=SEC_BG)
        draw.text((PAD, y + 8), sec["name"], font=f_sec, fill=TEXT)
        for col, rnd in enumerate(sec["rounds"]):
            x = PAD + col * (BOX_W + COL_GAP)
            label = f"{rnd['name']}  ·  {rnd['bo']}" if rnd.get("bo") else rnd["name"]
            draw.text((x + (BOX_W - draw.textlength(label, font=f_round)) / 2, y + SEC_H), label, font=f_round, fill=GRAY)
        y += SEC_H + ROUND_H + max(len(r["matches"]) for r in sec["rounds"]) * SLOT + 10
    gf = bracket.get("grand_final")
    if gf and gf["match"] in pos:
        gx, gy = pos[gf["match"]]
        label = f"{gf['name']}  ·  {gf['bo']}" if gf.get("bo") else gf["name"]
        draw.text((gx + (BOX_W - draw.textlength(label, font=f_round)) / 2, gy - BOX_H // 2 - 26), label, font=f_round, fill=ORANGE)

    # ── 연결선 (승자 진출) ──
    for dst, srcs in bracket.get("feeders", {}).items():
        for src in srcs:
            if src in pos and dst in pos:
                _connect(draw, pos[src], pos[dst])

    # ── 경기 상자 ──
    for no, (x, yc) in pos.items():
        r = res.get(no)
        if r is None:
            continue
        m = r["m"]
        st = gcal_owcs.status(m, now) if m else "upcoming"
        top = yc - BOX_H // 2
        live = st == "live"
        draw.rounded_rectangle([x, top, x + BOX_W, top + BOX_H], radius=6,
                               fill=GREEN_BG if live else BG, outline=RED if live else LINE, width=2 if live else 1)
        # 머리줄: Match N · 날짜 or LIVE
        draw.text((x + 10, top + 4), f"Match {numbers.get(no, '')}", font=f_hdr, fill=GRAY)
        if live:
            lw = draw.textlength("LIVE", font=f_hdr)
            draw.ellipse([x + BOX_W - 10 - lw - 12, top + 9, x + BOX_W - 10 - lw - 4, top + 17], fill=RED)
            draw.text((x + BOX_W - 10 - lw, top + 4), "LIVE", font=f_hdr, fill=RED)
        elif m:
            dt = f"{m['dt'].month}/{m['dt'].day} {m['dt']:%H:%M}"
            draw.text((x + BOX_W - 10 - draw.textlength(dt, font=f_hdr), top + 4), dt, font=f_hdr, fill=DIM)
        draw.line([(x + 1, top + BOX_HDR), (x + BOX_W - 1, top + BOX_HDR)], fill=LINE)

        for i in range(2):
            ry = top + BOX_HDR + i * ROW_H
            cy = ry + ROW_H // 2
            team = r["teams"][i]
            win = r["winner"] == i
            lose = r["winner"] is not None and not win
            if team:
                if team in logos:
                    lg = logos[team]
                    img.paste(lg, (x + 10 + (LOGO_SM - lg.width) // 2, cy - lg.height // 2), lg)
                font = f_lose if lose else f_team
                name = _fit(draw, short_name(team), font, BOX_W - 38 - 34)
                draw.text((x + 38, cy - 10), name, font=font, fill=DIM if lose else TEXT)
            else:
                draw.text((x + 38, cy - 9), r["holders"][i], font=f_seed, fill=DIM)
            if m and m["finished"]:
                sc = str((m["score1"], m["score2"])[i])
                draw.text((x + BOX_W - 14 - draw.textlength(sc, font=f_score), cy - 11), sc,
                          font=f_score, fill=DIM if lose else TEXT)
            elif live and m.get("live_score1") is not None:
                sc = str((m["live_score1"], m["live_score2"])[i])
                draw.text((x + BOX_W - 14 - draw.textlength(sc, font=f_score), cy - 11), sc,
                          font=f_score, fill=RED)
            if i == 0:
                draw.line([(x + 8, ry + ROW_H), (x + BOX_W - 8, ry + ROW_H)], fill=(238, 240, 245))

    foot = "출처: Liquipedia (CC-BY-SA)"
    draw.text((PAD, height - 28), foot, font=f_hdr, fill=DIM)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf
