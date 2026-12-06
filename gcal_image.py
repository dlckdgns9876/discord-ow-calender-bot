"""OWCS 경기 종합 이미지 — 결과 · 진행 중(🔴 LIVE) · 예정을 한 장으로."""

import io
import json
import os
from datetime import datetime

from PIL import Image, ImageDraw
from pilmoji import Pilmoji

import gcal_owcs
from owcs_image import FONT_BOLD, FONT_REGULAR, _BASE, _download_logo, _fetch_team_logo_url, _font

KST = gcal_owcs.KST

W        = 1000
PAD      = 32
HEADER_H = 112
DAY_H    = 46
ROW_H    = 86
FOOT_H   = 46
LOGO     = 48
STATUS_W = 170                         # 왼쪽 상태 칸
CX       = (PAD + STATUS_W + W - PAD) // 2   # 대진 영역 가운데
NAME_MAX = 230

BG       = (255, 255, 255)
HEADER   = (255, 255, 255)
DAY_BAR  = (243, 245, 249)
ROW_A    = (255, 255, 255)
ROW_B    = (250, 251, 253)
LIVE_BG  = (255, 237, 239)
LINE     = (228, 231, 238)
TEXT     = (22, 26, 42)
GRAY     = (108, 114, 136)
DIM      = (165, 170, 186)
RED      = (222, 38, 50)
GOLD     = (232, 118, 0)     # 이긴 쪽 점수 (흰 배경에서 잘 보이는 주황)
AMBER    = (204, 120, 16)
EVENT_BG = (246, 242, 255)
PURPLE   = (110, 72, 200)

WEEKDAY = "월화수목금토일"


def _truncate(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…"


def _cutout(img: Image.Image) -> Image.Image:
    """배경이 칠해진 로고면 네 모서리와 이어진 배경색을 투명하게 지움 (이미 투명하면 그대로)."""
    img = img.convert("RGBA")
    alpha = img.getchannel("A")
    if sum(1 for a in alpha.getdata() if a < 128) / (img.width * img.height) >= 0.02:
        return img                      # 이미 누끼된 로고
    w, h = img.size
    for corner in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        if img.getpixel(corner)[3] > 0:
            ImageDraw.floodfill(img, corner, (0, 0, 0, 0), thresh=40)
    return img


def _fit(img: Image.Image, size: int = LOGO) -> Image.Image:
    img = _cutout(img)
    img.thumbnail((size, size), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.paste(img, ((size - img.width) // 2, (size - img.height) // 2), img)
    return canvas


async def _logos(teams: set, size: int = LOGO) -> dict:
    """로컬 logos/ 우선, 없으면 위키(대기열이 밀려 있으면 이번엔 건너뜀)."""
    try:
        with open(os.path.join(_BASE, "logos", "mapping.json"), encoding="utf-8") as f:
            mapping = json.load(f)
    except Exception:
        mapping = {}
    lower = {k.casefold(): v for k, v in mapping.items()}
    out = {}
    for team in teams:
        if not team or team.upper() == "TBD":
            continue
        fname = mapping.get(team) or lower.get(team.casefold())   # ZETA Division == ZETA DIVISION
        path = os.path.join(_BASE, "logos", fname) if fname else None
        try:
            if path and os.path.exists(path):
                out[team] = _fit(Image.open(path), size)
                continue
            logo = await _download_logo(await _fetch_team_logo_url(team) or "")
            if logo:
                out[team] = _fit(logo, size)
        except Exception:
            pass
    return out


def _relative(dt: datetime, now: datetime) -> str:
    mins = int((dt - now).total_seconds() // 60)
    if mins < 60:
        return f"{max(mins, 0)}분 후"
    if mins < 24 * 60:
        return f"{mins // 60}시간 후"
    return f"{mins // (24 * 60)}일 후"


def _live_label(pm: Pilmoji, draw: ImageDraw.ImageDraw, x: int, y: int, font):
    """🔴 LIVE — 이모지를 못 그리면(네트워크 등) 빨간 원으로 대신."""
    try:
        pm.text((x, y), "🔴 LIVE", font=font, fill=RED)
    except Exception:
        draw.ellipse([x, y + 5, x + 14, y + 19], fill=RED)
        draw.text((x + 20, y), "LIVE", font=font, fill=RED)


async def draw_overview(matches: list, now: datetime | None = None) -> io.BytesIO:
    now = now or datetime.now(KST)
    matches = sorted(matches, key=lambda m: m["dt"])
    days = []
    for m in matches:
        d = m["dt"].date()
        if not days or days[-1][0] != d:
            days.append((d, []))
        days[-1][1].append(m)

    h = HEADER_H + sum(DAY_H + len(ms) * ROW_H for _, ms in days) + FOOT_H
    if not matches:
        h += ROW_H
    img = Image.new("RGB", (W, h), BG)
    draw = ImageDraw.Draw(img)

    f_title  = _font(FONT_BOLD, 30)
    f_sub    = _font(FONT_REGULAR, 16)
    f_day    = _font(FONT_BOLD, 18)
    f_status = _font(FONT_BOLD, 17)
    f_time   = _font(FONT_BOLD, 22)
    f_meta   = _font(FONT_REGULAR, 14)
    f_win    = _font(FONT_BOLD, 22)
    f_lose   = _font(FONT_REGULAR, 22)
    f_score  = _font(FONT_BOLD, 32)
    f_vs     = _font(FONT_BOLD, 20)
    f_foot   = _font(FONT_REGULAR, 13)

    games = [m for m in matches if not gcal_owcs.is_event(m)]
    logos = await _logos({m["team1"] for m in games} | {m["team2"] for m in games})
    states = {id(m): gcal_owcs.status(m, now) for m in matches}

    with Pilmoji(img) as pm:
        # ── 헤더 ────────────────────────────────────────
        draw.rectangle([0, 0, W, HEADER_H], fill=HEADER)
        draw.line([(0, HEADER_H - 1), (W, HEADER_H - 1)], fill=LINE, width=2)
        real = [m for m in matches if m.get("kind") != "event"]
        label = (real or matches)[0]["label"] if matches else "OWCS"
        label = label.replace("Overwatch Champions Series", "OWCS")
        title, _, stage = label.partition(" · ")
        draw.text((PAD, 22), title, font=f_title, fill=TEXT)
        draw.text((PAD, 66), f"{stage or 'OWCS'}  |  경기 결과 · 일정", font=f_sub, fill=GRAY)

        counts = {s: sum(1 for v in states.values() if v == s) for s in ("live", "done", "upcoming")}
        counts["upcoming"] += sum(1 for v in states.values() if v == "waiting")
        right = f"LIVE {counts['live']}  ·  종료 {counts['done']}  ·  예정 {counts['upcoming']}"
        rw = draw.textlength(right, font=f_sub)
        draw.text((W - PAD - rw, 30), right, font=f_sub, fill=RED if counts["live"] else GRAY)
        stamp = f"{now:%m.%d %H:%M} KST 기준"
        sw = draw.textlength(stamp, font=f_meta)
        draw.text((W - PAD - sw, 66), stamp, font=f_meta, fill=DIM)

        y = HEADER_H
        if not matches:
            msg = "예정된 경기가 없습니다"
            draw.text(((W - draw.textlength(msg, font=f_sub)) // 2, y + ROW_H // 2 - 10), msg, font=f_sub, fill=GRAY)
            y += ROW_H

        for d, ms in days:
            # ── 날짜 바 ──────────────────────────────────
            draw.rectangle([0, y, W, y + DAY_H], fill=DAY_BAR)
            diff = (d - now.date()).days
            tag = {0: "  ·  오늘", 1: "  ·  내일"}.get(diff, "")
            draw.text((PAD, y + 11), f"{d:%m.%d} ({WEEKDAY[d.weekday()]}){tag}", font=f_day, fill=TEXT)
            y += DAY_H

            for i, m in enumerate(ms):
                st = states[id(m)]
                cy = y + ROW_H // 2
                event = gcal_owcs.is_event(m)
                if st == "live":
                    bg = LIVE_BG
                elif event:
                    bg = EVENT_BG
                else:
                    bg = ROW_A if i % 2 == 0 else ROW_B
                draw.rectangle([0, y, W, y + ROW_H], fill=bg)
                if st == "live":
                    draw.rectangle([0, y, 6, y + ROW_H], fill=RED)
                elif event:
                    draw.rectangle([0, y, 6, y + ROW_H], fill=PURPLE)
                draw.line([(0, y + ROW_H - 1), (W, y + ROW_H - 1)], fill=LINE)

                # ── 상태 칸 ──
                hhmm = f"{m['dt']:%H:%M}"
                if st == "live":
                    _live_label(pm, draw, PAD, cy - 22, f_status)
                    draw.text((PAD, cy + 4), f"{hhmm} 시작", font=f_meta, fill=GRAY)
                elif st == "done":
                    draw.text((PAD, cy - 22), "종료", font=f_status, fill=GRAY)
                    draw.text((PAD, cy + 4), hhmm, font=f_meta, fill=DIM)
                elif st == "pending":
                    draw.text((PAD, cy - 22), "결과 대기", font=f_status, fill=AMBER)
                    draw.text((PAD, cy + 4), f"{hhmm} 시작", font=f_meta, fill=DIM)
                elif st == "waiting":
                    draw.text((PAD, cy - 22), "대기", font=f_status, fill=AMBER)
                    draw.text((PAD, cy + 4), f"앞 경기 후 · 원래 {hhmm}", font=f_meta, fill=DIM)
                elif m.get("delay"):
                    draw.text((PAD, cy - 24), hhmm, font=f_time, fill=AMBER)
                    draw.text((PAD, cy + 6), f"+{m['delay']}분 지연 · {_relative(m['dt'], now)}", font=f_meta, fill=AMBER)
                else:
                    draw.text((PAD, cy - 24), hhmm, font=f_time, fill=TEXT)
                    draw.text((PAD, cy + 6), _relative(m["dt"], now), font=f_meta, fill=GRAY)

                # ── 특별 일정: 가운데에 제목 ──
                if event:
                    text = f"{m['emoji']} {m['title']}"
                    col = DIM if st == "done" else PURPLE
                    try:
                        tw = pm.getsize(text, font=f_win)[0]
                        pm.text((int(CX - tw / 2), cy - 15), text, font=f_win, fill=col)
                    except Exception:
                        tw = draw.textlength(m["title"], font=f_win)
                        draw.text((CX - tw / 2, cy - 15), m["title"], font=f_win, fill=col)
                    y += ROW_H
                    continue

                # ── 대진 ──
                t1, t2 = m["team1"], m["team2"]
                if st == "done":
                    w1 = m["score1"] > m["score2"]
                    w2 = m["score2"] > m["score1"]
                    font1, col1 = (f_win, TEXT) if w1 else (f_lose, DIM)
                    font2, col2 = (f_win, TEXT) if w2 else (f_lose, DIM)
                    # 점수: 이긴 쪽 금색
                    s1, s2 = str(m["score1"]), str(m["score2"])
                    colon_w = draw.textlength(":", font=f_score)
                    draw.text((CX - colon_w / 2, cy - 22), ":", font=f_score, fill=DIM)
                    draw.text((CX - colon_w / 2 - 14 - draw.textlength(s1, font=f_score), cy - 22), s1,
                              font=f_score, fill=GOLD if w1 else DIM)
                    draw.text((CX + colon_w / 2 + 14, cy - 22), s2, font=f_score, fill=GOLD if w2 else DIM)
                else:
                    font1 = font2 = f_win
                    col1 = col2 = TEXT if t1 != "TBD" else GRAY
                    if t2 == "TBD":
                        col2 = GRAY
                    if st == "live" and m.get("live_score1") is not None:
                        # 진행 중 세트 스코어 (Liquipedia)
                        s1, s2 = str(m["live_score1"]), str(m["live_score2"])
                        colon_w = draw.textlength(":", font=f_score)
                        draw.text((CX - colon_w / 2, cy - 22), ":", font=f_score, fill=RED)
                        draw.text((CX - colon_w / 2 - 14 - draw.textlength(s1, font=f_score), cy - 22), s1,
                                  font=f_score, fill=RED)
                        draw.text((CX + colon_w / 2 + 14, cy - 22), s2, font=f_score, fill=RED)
                    else:
                        vs = "VS"
                        draw.text((CX - draw.textlength(vs, font=f_vs) / 2, cy - 14), vs,
                                  font=f_vs, fill=RED if st == "live" else DIM)

                n1 = _truncate(draw, t1, font1, NAME_MAX)
                n2 = _truncate(draw, t2, font2, NAME_MAX)
                x1 = CX - 70 - draw.textlength(n1, font=font1)
                draw.text((x1, cy - 15), n1, font=font1, fill=col1)
                x2 = CX + 70
                draw.text((x2, cy - 15), n2, font=font2, fill=col2)
                if t1 in logos:
                    img.paste(logos[t1], (int(x1 - LOGO - 12), cy - LOGO // 2), logos[t1])
                if t2 in logos:
                    img.paste(logos[t2], (int(x2 + draw.textlength(n2, font=font2) + 12), cy - LOGO // 2), logos[t2])

                y += ROW_H

        # ── 푸터 ────────────────────────────────────────
        foot = ("출처: Liquipedia (CC-BY-SA)" if any(m.get("source") == "liquipedia" for m in matches)
                else "출처: OWTICS.GG (구글 캘린더 구독)")
        draw.text((PAD, y + 15), foot, font=f_foot, fill=DIM)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf
