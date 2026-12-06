"""대진표(포맷) 이미지 — brackets.json 의 구조 + 구글 캘린더(OWTICS) 경기 결과."""

import io
import json
import os
from datetime import datetime

from PIL import Image, ImageDraw

import gcal_owcs
import gcal_image
from owcs_image import FONT_BOLD, FONT_REGULAR, _font

KST = gcal_owcs.KST
BRACKETS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "brackets.json")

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


def load_bracket(key: str | None = None) -> dict | None:
    try:
        with open(BRACKETS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"대진표: brackets.json 읽기 실패: {e}")
        return None
    key = key or data.get("default")
    return data.get("tournaments", {}).get(key)


def _resolve(bracket: dict, matches: list) -> dict:
    """경기 번호 → {m(캘린더 경기 or None), teams[2], placeholder[2], winner idx}."""
    by_id = {m["id"]: m for m in matches if not gcal_owcs.is_event(m)}
    out: dict[int, dict] = {}

    def winner_loser(no: int):
        r = out.get(no)
        if not r or r["winner"] is None:
            return None, None
        w = r["winner"]
        return r["teams"][w], r["teams"][1 - w]

    for no in sorted(int(k) for k in bracket["matches"]):
        info = bracket["matches"][str(no)]
        m = by_id.get(str(info["id"]))
        slots = info.get("slots", ["", ""])
        teams, holders = [None, None], ["TBD", "TBD"]
        for i in range(2):
            name = (m["team1"], m["team2"])[i] if m else "TBD"
            src = slots[i] if i < len(slots) else ""
            if name and name.upper() != "TBD":
                teams[i] = name
                continue
            if src[:1] in ("W", "L") and src[1:].isdigit():
                w, l = winner_loser(int(src[1:]))
                teams[i] = w if src[0] == "W" else l
                holders[i] = f"M{src[1:]} {'승자' if src[0] == 'W' else '패자'}"
        winner = None
        if m and m["finished"] and m["score1"] != m["score2"]:
            winner = 0 if m["score1"] > m["score2"] else 1
        out[no] = {"m": m, "teams": teams, "holders": holders, "winner": winner}
    return out


def _layout(bracket: dict) -> tuple[dict, int, int]:
    """경기 번호 → (x, y_center). 첫 라운드는 고르게, 이후 라운드는 같은 구역 승자 출처들의 가운데."""
    pos: dict[int, tuple[int, int]] = {}
    y = HEAD_H
    max_cols = max(len(s["rounds"]) for s in bracket["sections"])
    for sec in bracket["sections"]:
        top = y + SEC_H + ROUND_H
        sec_nos = {n for r in sec["rounds"] for n in r["matches"]}
        first = sec["rounds"][0]["matches"]
        for col, rnd in enumerate(sec["rounds"]):
            x = PAD + col * (BOX_W + COL_GAP)
            for k, no in enumerate(rnd["matches"]):
                feeders = [int(s[1:]) for s in bracket["matches"][str(no)].get("slots", [])
                           if s[:1] == "W" and s[1:].isdigit() and int(s[1:]) in sec_nos and int(s[1:]) in pos]
                if col == 0 or not feeders:
                    yc = top + k * SLOT + BOX_H // 2
                else:
                    yc = sum(pos[f][1] for f in feeders) // len(feeders)
                pos[no] = (x, yc)
        y = top + len(first) * SLOT + 10
    # 그랜드 파이널: 맨 오른쪽 열, 출처 경기들 사이 가운데
    gf = bracket.get("grand_final")
    gf_col = max_cols
    if gf:
        feeders = [int(s[1:]) for s in bracket["matches"][str(gf["match"])].get("slots", [])
                   if s[:1] == "W" and int(s[1:]) in pos]
        yc = sum(pos[f][1] for f in feeders) // max(len(feeders), 1) if feeders else HEAD_H + 200
        pos[gf["match"]] = (PAD + gf_col * (BOX_W + COL_GAP), yc)
    width = PAD * 2 + (gf_col + 1) * BOX_W + gf_col * COL_GAP
    return pos, width, y + 40


def _connect(draw, src: tuple, dst: tuple):
    sx, sy = src[0] + BOX_W, src[1]
    dx, dy = dst[0], dst[1]
    mx = dx - COL_GAP // 2
    draw.line([(sx, sy), (mx, sy), (mx, dy), (dx, dy)], fill=CONNECT, width=2)


async def draw_bracket(bracket: dict, matches: list, now: datetime | None = None) -> io.BytesIO:
    now = now or datetime.now(KST)
    res = _resolve(bracket, matches)
    pos, width, height = _layout(bracket)
    short = bracket.get("short_names", {})
    seeds = bracket.get("seeds", {})
    seed_rounds = {n for s in bracket["sections"] for r in s["rounds"] if r.get("show_seeds") for n in r["matches"]}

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
    draw.text((PAD, 22), bracket.get("title", ""), font=f_title, fill=TEXT)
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
        y += SEC_H + ROUND_H + len(sec["rounds"][0]["matches"]) * SLOT + 10
    gf = bracket.get("grand_final")
    if gf and gf["match"] in pos:
        gx, gy = pos[gf["match"]]
        label = f"{gf['name']}  ·  {gf['bo']}" if gf.get("bo") else gf["name"]
        draw.text((gx + (BOX_W - draw.textlength(label, font=f_round)) / 2, gy - BOX_H // 2 - 26), label, font=f_round, fill=ORANGE)

    # ── 연결선 (승자 진출만) ──
    for no, info in bracket["matches"].items():
        no = int(no)
        for s in info.get("slots", []):
            if s[:1] == "W" and s[1:].isdigit() and int(s[1:]) in pos and no in pos:
                _connect(draw, pos[int(s[1:])], pos[no])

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
        draw.text((x + 10, top + 4), f"Match {no}", font=f_hdr, fill=GRAY)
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
                name = short.get(team, team)
                font = f_lose if lose else f_team
                draw.text((x + 38, cy - 10), name, font=font, fill=DIM if lose else TEXT)
                if no in seed_rounds and team in seeds:
                    sx = x + 38 + draw.textlength(name, font=font) + 6
                    draw.text((sx, cy - 8), f"(#{seeds[team]})", font=f_seed, fill=DIM)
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

    foot = "출처: OWTICS.GG (구글 캘린더 구독) · 결과: Liquipedia (CC-BY-SA)"
    draw.text((PAD, height - 28), foot, font=f_hdr, fill=DIM)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf
