import asyncio
import io
import os
import re
import sys
import time
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
if sys.platform == "win32":
    import ctypes
    ctypes.windll.kernel32.SetConsoleOutputCP(65001)
    ctypes.windll.kernel32.SetConsoleCP(65001)

import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv

import db
import calendar_image
import owcs as owcs_module
import owwc as owwc_module
import owcs_international_exhibition as owcs_int_module
import owcs_image
import gcal_owcs
import gcal_image
import bracket_image
import lp_owcs
import alert_image

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
# 예전 OWCS Korea 30분 전 알림(/owcs알림설정, v3 API). 새 알림(/owcs캘린더알림설정)과 겹치므로 기본 끔
LEGACY_OWCS_ALERTS = os.getenv("LEGACY_OWCS_ALERTS", "0") == "1"
# 맵이 끝날 때마다 세트 스코어 알림 (0 이면 끔)
MAP_ALERTS = os.getenv("MAP_ALERTS", "1") != "0"

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    await db.init_db()
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} slash command(s) globally")
    except Exception as e:
        print(f"Failed to sync commands: {e}")
    if not check_owcs.is_running():
        check_owcs.start()
    if not check_gcal.is_running():
        check_gcal.start()


@tasks.loop(minutes=10)
async def check_owcs():
    try:
        schedules = await owcs_module.fetch_schedules()

        # Liquipedia 호출 간격·429 대기는 liquipedia 모듈이 모든 모듈에 걸쳐 함께 관리

        # ── 경기 30분 전 알림 ───────────────────────────────
        # v3 API에 없는 위키 경기(LCQ/Seeding/Playoffs)도 포함 — 캐시 주기(1시간)마다 위키도 갱신
        targets = []
        if LEGACY_OWCS_ALERTS:
            wiki = await owcs_module.fetch_page_schedule()
            all_schedules = list({owcs_module.match_id(m): m for m in schedules + wiki}.values())
            targets = owcs_module.get_notify_targets(all_schedules)
        for match in targets:
            mid = owcs_module.match_id(match)
            if await db.is_owcs_notified(mid):
                continue

            info = owcs_module.format_info(match)
            card = {"dt": match["dt"], "team1": match.get("team1", "TBD"), "team2": match.get("team2", "TBD"),
                    "label": info["label"], "source": "liquipedia"}
            png = await _card_png(alert_image.draw_reminder(card, 30))
            embed = discord.Embed(title="🎮 OWCS 경기 30분 전 알림!", color=discord.Color.orange(),
                                  description=f"{info['matchup']}\n{info['time']} · [📺 SOOP]({owcs_module.SOOP_URL})")
            if png:
                embed.set_image(url=f"attachment://{ALERT_IMG_NAME}")
            if await _broadcast(await db.get_all_owcs_channels(), "OWCS 알림", image=png, filename=ALERT_IMG_NAME, embed=embed):
                await db.mark_owcs_notified(mid)

        # ── OWWC 1시간 전 알림 ──────────────────────────────
        owwc_matches = await owwc_module.fetch_matches()
        for match in owwc_module.get_notify_targets(owwc_matches):
            mid = owwc_module.match_id(match)
            if await db.is_owcs_notified(mid):
                continue

            card = {"dt": match["dt"], "team1": match["team1"], "team2": match["team2"],
                    "label": "OWWC 2026" + (f" · {match['venue']}" if match.get("venue") else ""),
                    "source": "liquipedia"}
            png = await _card_png(alert_image.draw_reminder(card, 30))
            embed = discord.Embed(title="🌍 OWWC 2026 경기 30분 전 알림!", color=discord.Color.blue(),
                                  description=f"**{match['team1']}** vs **{match['team2']}**\n"
                                              f"<t:{int(match['dt'].timestamp())}:t> (<t:{int(match['dt'].timestamp())}:R>)")
            if png:
                embed.set_image(url=f"attachment://{ALERT_IMG_NAME}")
            if await _broadcast(await db.get_all_owwc_channels(), "OWWC 알림", image=png, filename=ALERT_IMG_NAME, embed=embed):
                await db.mark_owcs_notified(mid)

        # ── MSC 30분 전 알림 ────────────────────────────────
        msc_matches = await owcs_int_module.fetch_matches()
        if not msc_matches:
            msc_matches = await owcs_int_module.fetch_page_schedule()
        for match in owcs_int_module.get_notify_targets(msc_matches):
            mid = owcs_int_module.match_id(match)
            if await db.is_owcs_notified(mid):
                continue

            card = {"dt": match["dt"], "team1": match["team1"], "team2": match["team2"],
                    "label": "OWCS MSC 2026" + (f" · {match['venue']}" if match.get("venue") else ""),
                    "source": "liquipedia"}
            png = await _card_png(alert_image.draw_reminder(card, 30))
            embed = discord.Embed(title="🌐 OWCS MSC 2026 경기 30분 전 알림!", color=discord.Color.gold(),
                                  description=f"**{match['team1']}** vs **{match['team2']}**\n"
                                              f"<t:{int(match['dt'].timestamp())}:t> (<t:{int(match['dt'].timestamp())}:R>)")
            if png:
                embed.set_image(url=f"attachment://{ALERT_IMG_NAME}")
            if await _broadcast(await db.get_all_owcs_int_channels(), "MSC 알림", image=png, filename=ALERT_IMG_NAME, embed=embed):
                await db.mark_owcs_notified(mid)

        # ── 주차 종료 알림 ───────────────────────────────────
        rs_only = [m for m in schedules if "Regular Season" in m.get("label", "")]
        week_lasts = owcs_module.get_week_last_matches(rs_only)
        for week_no, last_match in enumerate(week_lasts, start=1):
            if not owcs_module.is_week_just_ended(last_match):
                continue
            wid = f"week_end_{owcs_module.match_id(last_match)}"
            if await db.is_owcs_notified(wid):
                continue
            # 순위표 이미지 생성
            standings = owcs_module.fetch_standings()
            buf = await owcs_image.draw_standings(
                standings, title=f"WEEK {week_no} STANDINGS"
            )

            sent = False
            week_channels = await db.get_all_owcs_week_channels()
            for guild_id, channel_id in week_channels:
                ch = bot.get_channel(channel_id)
                if ch is None:
                    try:
                        ch = await bot.fetch_channel(channel_id)
                    except Exception as e:
                        print(f"OWCS 주차 알림: 채널 {channel_id} 조회 실패: {e}")
                        continue
                try:
                    buf.seek(0)
                    await ch.send(
                        content=f"📊 **{week_no}주차 경기가 모두 종료됐습니다! 현재 순위입니다.**",
                        file=discord.File(buf, filename="owcs_standings.png"),
                    )
                    sent = True
                except discord.Forbidden:
                    print(f"OWCS 주차 알림: 채널 {channel_id} 권한 없음 (Missing Permissions)")
                except Exception as e:
                    print(f"OWCS 주차 알림: 채널 {channel_id} 전송 실패: {e}")
            if sent:
                await db.mark_owcs_notified(wid)

    except Exception as e:
        print(f"OWCS 알림 오류: {e}")


@check_owcs.before_loop
async def before_check_owcs():
    await bot.wait_until_ready()
    remaining = owcs_module.CACHE_TTL - (time.time() - owcs_module._cache["updated_at"])
    if remaining > 0:
        print(f"OWCS: 캐시 유효 — {int(remaining)}초 후 첫 API 호출 예정")
    else:
        await asyncio.sleep(60)


# ── 구글 캘린더(OWTICS 구독) 기반 OWCS 알림 ────────────────

GCAL_IMG_NAME = "owcs_overview.png"
ALERT_IMG_NAME = "owcs_alert.png"


async def _overview_png(matches: list) -> bytes | None:
    """종합 이미지 PNG. 실패해도 알림은 나가도록 None."""
    try:
        return (await gcal_image.draw_overview(matches)).getvalue()
    except Exception as e:
        print(f"GCAL 이미지 생성 실패: {e}")
        return None


def _footer(matches: list) -> str:
    if gcal_owcs.source_name(matches) == "Liquipedia":
        return "출처: Liquipedia (CC-BY-SA)"
    return "출처: OWTICS.GG (구글 캘린더 구독)"


async def _seed_liquipedia(matches: list):
    """구글 캘린더 → Liquipedia 로 처음 바꿀 때 경기 id가 달라져 오늘 결과·알림이 다시 나가지 않도록,
    그 시점에 이미 끝났거나 곧 시작하는 경기는 '보낸 것'으로 표시해 둔다 (한 번만)."""
    if await db.is_owcs_notified("lp_seed_v1"):
        return
    lp = [m for m in matches if m.get("source") == "liquipedia"]
    if not lp:
        return
    now = datetime.now(gcal_owcs.KST)
    n = 0
    for m in lp:
        if m["finished"]:
            await db.mark_owcs_notified(f"gcal_res_{m['id']}")
            n += 1
        if m["dt"] <= now + timedelta(minutes=31):
            for lead in gcal_owcs.REMIND_MINUTES:
                await db.mark_owcs_notified(f"gcal_pre{lead}_{m['id']}")
    await db.mark_owcs_notified("lp_seed_v1")
    print(f"Liquipedia: 첫 실행 — 이미 지난 경기 {n}개는 다시 알리지 않음")


async def _card_png(coro) -> bytes | None:
    """알림 카드 PNG. 실패해도 알림은 글자로라도 나가도록 None."""
    try:
        return (await coro).getvalue()
    except Exception as e:
        print(f"알림 이미지 생성 실패: {e}")
        return None


def _reminder_embed(m: dict, lead: int, png: bytes | None, color) -> discord.Embed:
    """이미지 카드 + 알림 미리보기용 한 줄."""
    ts = int(m["dt"].timestamp())
    head = f"{m.get('emoji', '📢')} {m['title']}" if gcal_owcs.is_event(m) else gcal_owcs.matchup(m)
    if m.get("delay") and m.get("planned_dt"):
        head += f"\n⏳ 앞 경기가 길어져 {m['delay']}분 늦게 시작 (원래 {m['planned_dt']:%H:%M})"
    embed = discord.Embed(
        title=f"⏰ {lead}분 뒤 시작",
        description=f"{head}\n<t:{ts}:t> (<t:{ts}:R>) · [📺 SOOP]({owcs_module.SOOP_URL})",
        color=color,
    )
    if png:
        embed.set_image(url=f"attachment://{ALERT_IMG_NAME}")
    else:
        embed.add_field(name="대회", value=m.get("label", "OWCS"), inline=False)
    return embed


async def _broadcast(channels, tag: str, image: bytes | None = None, filename: str = GCAL_IMG_NAME, **kwargs) -> bool:
    """image 를 주면 채널마다 새 파일로 첨부 (discord.File 은 한 번만 보낼 수 있음)."""
    sent = False
    for guild_id, channel_id in channels:
        ch = bot.get_channel(channel_id)
        try:
            if ch is None:
                ch = await bot.fetch_channel(channel_id)
            if image:
                kwargs["file"] = discord.File(io.BytesIO(image), filename=filename)
            await ch.send(**kwargs)
            sent = True
        except discord.Forbidden:
            print(f"{tag}: 채널 {channel_id} 권한 없음 (Missing Permissions)")
        except Exception as e:
            print(f"{tag}: 채널 {channel_id} 전송 실패: {e}")
    return sent


@tasks.loop(minutes=1)   # 15분 전 알림 시각을 맞추려고 1분 주기 (캘린더 API는 5분 캐시)
async def check_gcal():
    try:
        channels = await db.get_all_gcal_channels()
        # 맵 알림: 서버마다 맵 알림 채널이 있으면 그쪽, 없으면 OWCS 알림 채널
        map_channels = {g: c for g, c in channels}
        map_channels.update({g: c for g, c in await db.get_all_map_channels()})
        map_channels = list(map_channels.items())
        if not channels and not map_channels:
            return
        matches = await gcal_owcs.fetch_matches()
        await _seed_liquipedia(matches)

        # 경기·특별 일정 시작 전 알림 (30분 전, 15분 전)
        for m, lead, due in (gcal_owcs.get_reminders(matches) if channels else []):
            keys = [f"gcal_pre{l}_{m['id']}" for l in due]
            if lead == 30 and await db.is_owcs_notified(f"gcal_pre_{m['id']}"):
                continue                     # 이전 버전(30분 전 알림만 있던 때)에 이미 보낸 것
            if await db.is_owcs_notified(keys[0]):
                continue
            png = await _card_png(alert_image.draw_reminder(m, lead))
            color = (discord.Color.purple() if gcal_owcs.is_event(m)
                     else discord.Color.red() if lead <= 15 else discord.Color.orange())
            embed = _reminder_embed(m, lead, png, color)
            if await _broadcast(channels, f"GCAL {lead}분전", image=png, filename=ALERT_IMG_NAME, embed=embed):
                for k in keys:
                    await db.mark_owcs_notified(k)

        # 맵 종료 알림 — 진행 중 경기의 끝난 맵 수가 늘면 (마지막 맵은 결과 알림으로)
        if MAP_ALERTS:
            for m in gcal_owcs.get_map_updates(matches):
                n = len(m["maps"])
                key = f"map_{m['id']}_{n}"
                if await db.is_owcs_notified(key):
                    continue
                last = m["maps"][-1]
                winner = m["team1"] if last["winner"] == 1 else m["team2"]
                png = await _card_png(alert_image.draw_map_update(m))
                embed = discord.Embed(
                    title=f"🗺️ MAP {n} 종료 · {m['team1']} {m.get('live_score1', 0)} : {m.get('live_score2', 0)} {m['team2']}",
                    description=f"{last['map'] or f'MAP {n}'} — **{winner}** 승리",
                    color=discord.Color.blue(),
                )
                if png:
                    embed.set_image(url=f"attachment://{ALERT_IMG_NAME}")
                if await _broadcast(map_channels, "맵 종료", image=png, filename=ALERT_IMG_NAME, embed=embed):
                    for k in range(1, n + 1):          # 한꺼번에 여러 맵이 들어와도 한 번만
                        await db.mark_owcs_notified(f"map_{m['id']}_{k}")

        # 경기 결과 알림 — 이번에 새로 들어온 결과를 한 메시지로 묶음
        new_results = [m for m in (gcal_owcs.get_result_targets(matches) if channels else [])
                       if not await db.is_owcs_notified(f"gcal_res_{m['id']}")]
        if new_results:
            upcoming = gcal_owcs.get_upcoming(matches, days=7, limit=5)
            png = await _card_png(alert_image.draw_results(new_results[:6], upcoming))
            lines = []
            for m in new_results[:10]:
                link = f" · [경기 정보]({m['url']})" if m.get("url") else ""
                lines.append(gcal_owcs.matchup(m) + link)
            embed = discord.Embed(title="🏁 OWCS 경기 결과", description="\n".join(lines), color=discord.Color.green())
            if png:
                embed.set_image(url=f"attachment://{ALERT_IMG_NAME}")
            elif upcoming:
                embed.add_field(name="📅 다음 경기", value=gcal_owcs.schedule_lines(upcoming), inline=False)
            embed.set_footer(text=_footer(matches))
            if await _broadcast(channels, "GCAL 결과", image=png, filename=ALERT_IMG_NAME, embed=embed):
                for m in new_results:
                    await db.mark_owcs_notified(f"gcal_res_{m['id']}")
    except Exception as e:
        print(f"GCAL 알림 오류: {e}")


@check_gcal.before_loop
async def before_check_gcal():
    await bot.wait_until_ready()


@bot.tree.command(name="owcs캘린더알림설정", description="OWCS 경기 30분·15분 전 알림과 경기 결과를 받을 채널을 설정합니다 (Liquipedia 자동)")
@discord.app_commands.describe(채널="알림을 받을 채널")
async def set_gcal_channel(interaction: discord.Interaction, 채널: discord.TextChannel):
    await db.set_gcal_channel(interaction.guild_id, 채널.id)
    await interaction.response.send_message(
        f"{채널.mention} 채널에 OWCS 경기·특별 일정 30분 전·15분 전 알림과 경기 결과를 보냅니다.", ephemeral=True
    )


@bot.tree.command(name="owcs맵알림설정", description="맵이 끝날 때마다 오는 세트 스코어 알림을 받을 채널을 따로 설정합니다")
@discord.app_commands.describe(채널="맵 알림을 받을 채널")
async def set_map_channel(interaction: discord.Interaction, 채널: discord.TextChannel):
    await db.set_map_channel(interaction.guild_id, 채널.id)
    note = "" if MAP_ALERTS else "\n⚠️ 지금은 .env 의 MAP_ALERTS=0 이라 맵 알림이 꺼져 있습니다."
    await interaction.response.send_message(
        f"{채널.mention} 채널에 맵 종료 스코어 알림을 보냅니다. (시작 전·결과 알림은 기존 채널 그대로){note}",
        ephemeral=True,
    )


@bot.tree.command(name="owcs맵알림해제", description="맵 알림 채널 설정을 지우고 OWCS 알림 채널로 되돌립니다")
async def clear_map_channel(interaction: discord.Interaction):
    removed = await db.delete_map_channel(interaction.guild_id)
    await interaction.response.send_message(
        "맵 알림 채널 설정을 지웠습니다. 이제 맵 알림도 `/owcs캘린더알림설정` 채널로 갑니다."
        if removed else "따로 설정된 맵 알림 채널이 없습니다. (맵 알림은 `/owcs캘린더알림설정` 채널로 갑니다)",
        ephemeral=True,
    )


@bot.tree.command(name="owcs캘린더일정", description="오늘 경기 결과·진행 중(LIVE)·예정 경기를 이미지로 보여줍니다")
@discord.app_commands.describe(일수="며칠 뒤까지 볼지 (기본 7일)")
async def show_gcal_schedule(interaction: discord.Interaction, 일수: int = 7):
    await interaction.response.defer()
    matches = await gcal_owcs.fetch_matches()
    overview = gcal_owcs.get_overview(matches, days=일수)
    if not overview:
        await interaction.followup.send(f"오늘부터 {일수}일 내 경기가 없습니다.")
        return
    png = await _overview_png(overview)
    if png:
        live = sum(1 for m in overview if gcal_owcs.status(m) == "live")
        head = "🔴 **경기 진행 중!**  " if live else ""
        await interaction.followup.send(
            content=f"{head}📅 **OWCS 경기 결과 · 일정** (오늘 ~ {일수}일 후)",
            file=discord.File(io.BytesIO(png), filename=GCAL_IMG_NAME),
        )
        return
    # 이미지 생성 실패 시 텍스트로
    upcoming = gcal_owcs.get_upcoming(matches, days=일수)
    embed = discord.Embed(title=f"📅 OWCS 일정 (향후 {일수}일)", color=discord.Color.blurple(),
                          description=gcal_owcs.schedule_lines(upcoming[:25]))
    embed.set_footer(text=_footer(matches))
    await interaction.followup.send(embed=embed)


async def _send_bracket(interaction: discord.Interaction, region: str, what: str):
    await interaction.response.defer()
    matches = await gcal_owcs.fetch_matches()
    bracket = lp_owcs.pick_bracket(lp_owcs.bracket_models(matches), matches, region=region)
    if not bracket:
        await interaction.followup.send(f"지금 진행 중인 {what} 대진표(플레이오프·토너먼트)가 없습니다.", ephemeral=True)
        return
    try:
        buf = await bracket_image.draw_bracket(bracket, matches)
    except Exception as e:
        print(f"대진표 이미지 생성 실패: {e}")
        await interaction.followup.send(f"대진표를 그리지 못했습니다: {e}", ephemeral=True)
        return
    await interaction.followup.send(
        content=f"🏆 **{bracket.get('title', '대진표').replace('Overwatch Champions Series', 'OWCS')}** 대진표",
        file=discord.File(buf, filename="owcs_bracket.png"),
    )


@bot.tree.command(name="owcs국제전대진표", description="진행 중인 국제전(월드 파이널·MSC 등)의 포맷과 대진표를 이미지로 보여줍니다")
async def show_bracket(interaction: discord.Interaction):
    await _send_bracket(interaction, "international", "국제전")


@bot.tree.command(name="owcs대진표", description="진행 중인 OWCS Korea(아시아 포함) 플레이오프 대진표를 이미지로 보여줍니다")
async def show_kr_bracket(interaction: discord.Interaction):
    await _send_bracket(interaction, "korea", "OWCS Korea")


@bot.tree.command(name="ping", description="봇 응답 확인")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"Pong! 응답 지연: {round(bot.latency * 1000)}ms"
    )


def validate_time(t: str) -> bool:
    match = re.fullmatch(r"(오전|오후)\s+(\d{1,2}):([0-5]\d)", t.strip())
    if not match:
        return False
    hour = int(match.group(2))
    return 1 <= hour <= 12


def _to_minutes(t: str) -> int:
    m = re.fullmatch(r"(오전|오후)\s+(\d{1,2}):([0-5]\d)", t.strip())
    ampm, h, mi = m.group(1), int(m.group(2)), int(m.group(3))
    if ampm == "오후" and h != 12:
        h += 12
    elif ampm == "오전" and h == 12:
        h = 0
    return h * 60 + mi


@bot.tree.command(name="일정추가", description="일정을 추가합니다")
@discord.app_commands.describe(
    날짜="날짜 (형식: YYYY-MM-DD, 예: 2025-07-10) 또는 오늘",
    제목="일정 제목",
    시작시간="시작 시간 (예: 오전 9:00, 오후 2:30, 선택)",
    종료시간="종료 시간 (예: 오전 11:00, 오후 6:00, 선택)",
    설명="일정 설명 (선택)",
)
async def add_schedule(
    interaction: discord.Interaction,
    날짜: str,
    제목: str,
    시작시간: str = None,
    종료시간: str = None,
    설명: str = None,
):
    if 날짜.strip() == "오늘":
        날짜 = datetime.today().strftime("%Y-%m-%d")
    else:
        try:
            datetime.strptime(날짜, "%Y-%m-%d")
        except ValueError:
            await interaction.response.send_message(
                "날짜 형식이 올바르지 않습니다. `YYYY-MM-DD` 형식으로 입력하거나 `오늘`을 입력해주세요.\n예) `2025-07-10`",
                ephemeral=True,
            )
            return

    if 시작시간 and not validate_time(시작시간):
        await interaction.response.send_message(
            "시작 시간 형식이 올바르지 않습니다.\n예) `오전 9:00` / `오후 2:30`",
            ephemeral=True,
        )
        return

    if 종료시간 and not validate_time(종료시간):
        await interaction.response.send_message(
            "종료 시간 형식이 올바르지 않습니다.\n예) `오전 11:00` / `오후 6:00`",
            ephemeral=True,
        )
        return

    await db.add_schedule(
        interaction.guild_id, 날짜, 제목, 설명, 시작시간, 종료시간,
        user_id=interaction.user.id,
        user_name=interaction.user.display_name,
    )

    # 자정을 넘는 일정이면 다음 날에도 자동 등록
    next_date = None
    if 시작시간 and 종료시간 and _to_minutes(시작시간) > _to_minutes(종료시간):
        next_date = (datetime.strptime(날짜, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        await db.add_schedule(
            interaction.guild_id, next_date, 제목, 설명, 시작시간, 종료시간,
            user_id=interaction.user.id,
            user_name=interaction.user.display_name,
        )

    embed = discord.Embed(title="일정 추가 완료", color=discord.Color.green())
    날짜표시 = f"{날짜} ~ {next_date}" if next_date else 날짜
    embed.add_field(name="날짜", value=날짜표시, inline=True)
    embed.add_field(name="제목", value=제목, inline=True)
    if 시작시간 or 종료시간:
        시간표시 = f"{시작시간 or '?'} ~ {종료시간 or '?'}"
        embed.add_field(name="시간", value=시간표시, inline=True)
    if next_date:
        embed.add_field(name="안내", value="자정을 넘는 일정으로 다음 날에도 자동 등록됐습니다.", inline=False)
    if 설명:
        embed.add_field(name="설명", value=설명, inline=False)

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="일정목록", description="특정 날짜의 일정 목록을 보여줍니다")
@discord.app_commands.describe(날짜="날짜 (YYYY-MM-DD 또는 오늘)")
async def list_schedules(interaction: discord.Interaction, 날짜: str):
    if 날짜.strip() == "오늘":
        날짜 = datetime.today().strftime("%Y-%m-%d")
    else:
        try:
            datetime.strptime(날짜, "%Y-%m-%d")
        except ValueError:
            await interaction.response.send_message(
                "날짜 형식이 올바르지 않습니다. `YYYY-MM-DD` 또는 `오늘`을 입력해주세요.",
                ephemeral=True,
            )
            return

    rows = await db.get_schedules_by_date(interaction.guild_id, 날짜)

    if not rows:
        await interaction.response.send_message(f"`{날짜}` 에 등록된 일정이 없습니다.", ephemeral=True)
        return

    embed = discord.Embed(title=f"{날짜} 일정 목록", color=discord.Color.blue())
    for row in rows:
        lines = [f"ID: `{row['id']}`"]
        if row["start_time"] or row["end_time"]:
            lines.append(f"시간: {row['start_time'] or '?'} ~ {row['end_time'] or '?'}")
        if row["description"]:
            lines.append(row["description"])
        if row["user_name"]:
            lines.append(f"등록자: {row['user_name']}")
        embed.add_field(name=row["title"], value="\n".join(lines), inline=False)

    embed.set_footer(text="수정: /일정수정 [ID]  |  삭제: /일정삭제 [ID]")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="일정삭제", description="일정을 삭제합니다")
@discord.app_commands.describe(id="삭제할 일정 ID (/일정목록에서 확인)")
async def delete_schedule(interaction: discord.Interaction, id: int):
    result = await db.delete_schedule(id, interaction.guild_id, interaction.user.id)
    messages = {
        "ok":        f"ID `{id}` 일정을 삭제했습니다.",
        "not_found": f"ID `{id}` 일정을 찾을 수 없습니다.",
        "forbidden": "본인이 등록한 일정만 삭제할 수 있습니다.",
    }
    await interaction.response.send_message(messages[result], ephemeral=True)


@bot.tree.command(name="일정수정", description="등록한 일정을 수정합니다")
@discord.app_commands.describe(
    id="수정할 일정 ID (/일정목록에서 확인)",
    날짜="변경할 날짜 (YYYY-MM-DD 또는 오늘, 선택)",
    제목="변경할 제목 (선택)",
    시작시간="변경할 시작 시간, 삭제하려면 없음 (선택)",
    종료시간="변경할 종료 시간, 삭제하려면 없음 (선택)",
    설명="변경할 설명, 삭제하려면 없음 (선택)",
)
async def edit_schedule(
    interaction: discord.Interaction,
    id: int,
    날짜: str = None,
    제목: str = None,
    시작시간: str = None,
    종료시간: str = None,
    설명: str = None,
):
    if 날짜 is not None:
        if 날짜.strip() == "오늘":
            날짜 = datetime.today().strftime("%Y-%m-%d")
        else:
            try:
                datetime.strptime(날짜, "%Y-%m-%d")
            except ValueError:
                await interaction.response.send_message(
                    "날짜 형식이 올바르지 않습니다. `YYYY-MM-DD` 또는 `오늘`을 입력해주세요.",
                    ephemeral=True,
                )
                return

    if 시작시간 is not None and 시작시간 != "없음" and not validate_time(시작시간):
        await interaction.response.send_message(
            "시작 시간 형식이 올바르지 않습니다.\n예) `오전 9:00` / `오후 2:30`",
            ephemeral=True,
        )
        return

    if 종료시간 is not None and 종료시간 != "없음" and not validate_time(종료시간):
        await interaction.response.send_message(
            "종료 시간 형식이 올바르지 않습니다.\n예) `오전 11:00` / `오후 6:00`",
            ephemeral=True,
        )
        return

    updates = {}
    if 날짜     is not None: updates["date"]        = 날짜
    if 제목     is not None: updates["title"]       = 제목
    if 시작시간 is not None: updates["start_time"]  = None if 시작시간 == "없음" else 시작시간
    if 종료시간 is not None: updates["end_time"]    = None if 종료시간 == "없음" else 종료시간
    if 설명     is not None: updates["description"] = None if 설명     == "없음" else 설명

    if not updates:
        await interaction.response.send_message(
            "수정할 내용을 하나 이상 입력해주세요.", ephemeral=True
        )
        return

    result = await db.update_schedule(id, interaction.guild_id, interaction.user.id, updates)
    messages = {
        "ok":        f"ID `{id}` 일정을 수정했습니다.",
        "not_found": f"ID `{id}` 일정을 찾을 수 없습니다.",
        "forbidden": "본인이 등록한 일정만 수정할 수 있습니다.",
    }
    await interaction.response.send_message(messages[result], ephemeral=True)


@bot.tree.command(name="캘린더", description="월간 캘린더를 이미지로 보여줍니다")
@discord.app_commands.describe(
    년도="조회할 년도 (기본: 올해)",
    월="조회할 월 1~12 (기본: 이번 달)",
)
async def show_calendar(
    interaction: discord.Interaction,
    년도: int = None,
    월: int = None,
):
    today = datetime.today()
    year  = 년도 or today.year
    month = 월  or today.month

    if not (1 <= month <= 12):
        await interaction.response.send_message(
            "월은 1~12 사이로 입력해주세요.", ephemeral=True
        )
        return

    await interaction.response.defer()

    schedules = await db.get_schedules_by_month(interaction.guild_id, year, month)
    buf = calendar_image.draw_calendar(year, month, schedules)
    file = discord.File(buf, filename=f"calendar_{year}_{month:02d}.png")
    await interaction.followup.send(file=file)


@bot.tree.command(name="owcs알림설정", description="OWCS 경기 30분 전 알림을 받을 채널을 설정합니다")
@discord.app_commands.describe(채널="알림을 받을 채널")
async def set_owcs_channel(interaction: discord.Interaction, 채널: discord.TextChannel):
    await db.set_owcs_channel(interaction.guild_id, 채널.id)
    await interaction.response.send_message(
        f"{채널.mention} 채널에 OWCS 경기 시작 30분 전 알림을 보냅니다.", ephemeral=True
    )


@bot.tree.command(name="owcs일정", description="다가오는 OWCS 경기 일정을 날짜별 이미지로 보여줍니다")
@discord.app_commands.describe(일수="며칠 이내 일정을 볼지 (기본: 7일)")
async def show_owcs_schedule(interaction: discord.Interaction, 일수: int = 7):
    await interaction.response.defer()
    try:
        schedules = await owcs_module.fetch_schedules()
        upcoming  = owcs_module.get_upcoming(schedules, days=일수)
        if not upcoming:
            # v3 API에 LCQ/세딩/플레이오프 데이터 없으면 위키텍스트 fallback
            page_matches = await owcs_module.fetch_page_schedule()
            print(f"OWCS: 위키 fallback {len(page_matches)}경기 → upcoming {len(owcs_module.get_upcoming(page_matches, days=일수))}경기")
            upcoming = owcs_module.get_upcoming(page_matches, days=일수)
    except Exception as e:
        await interaction.followup.send(f"일정을 불러오지 못했습니다: {e}", ephemeral=True)
        return

    if not upcoming:
        await interaction.followup.send(f"향후 {일수}일 내 예정된 OWCS 경기가 없습니다.")
        return

    day_groups = owcs_module.group_by_day(upcoming)
    has_ongoing = any(owcs_module.is_ongoing(m) for m in upcoming)

    files = []
    for day_key, day_matches in list(day_groups.items())[:4]:
        buf = await owcs_image.draw_match_day(day_matches)
        files.append(discord.File(buf, filename=f"owcs_{day_key}.png"))

    content = f"📅 **OWCS 경기 일정 (향후 {일수}일)**"
    if has_ongoing:
        content += f"\n🔴 현재 경기 진행 중! 📺 [SOOP 바로가기]({owcs_module.SOOP_URL})"
    content += "\n*출처: Liquipedia*"

    await interaction.followup.send(content=content, files=files)


@bot.tree.command(name="owcs순위", description="OWCS Korea 현재 순위표를 보여줍니다")
async def show_owcs_standings(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        standings = owcs_module.fetch_standings()
    except Exception as e:
        await interaction.followup.send(f"순위를 불러오지 못했습니다: {e}", ephemeral=True)
        return

    if not standings:
        await interaction.followup.send("순위 데이터가 없습니다.", ephemeral=True)
        return

    buf  = await owcs_image.draw_standings(standings)
    file = discord.File(buf, filename="owcs_standings.png")
    await interaction.followup.send(file=file)


@bot.tree.command(name="owwc일정", description="다가오는 OWWC 2026 경기 일정을 보여줍니다")
@discord.app_commands.describe(일수="며칠 이내 일정을 볼지 (기본: 30일)")
async def show_owwc_schedule(interaction: discord.Interaction, 일수: int = 30):
    await interaction.response.defer()
    try:
        matches = await owwc_module.fetch_matches()
        upcoming = owwc_module.get_upcoming(matches, days=일수)
    except Exception as e:
        await interaction.followup.send(f"일정을 불러오지 못했습니다: {e}", ephemeral=True)
        return

    if not upcoming:
        await interaction.followup.send(
            f"향후 {일수}일 내 예정된 OWWC 경기가 없습니다.\n"
            "*(Liquipedia에 아직 날짜가 등록되지 않았을 수 있습니다)*"
        )
        return

    day_groups = owwc_module.group_by_day(upcoming)
    files = []
    for day_key, day_matches in list(day_groups.items())[:4]:
        buf = await owcs_image.draw_match_day(day_matches)
        files.append(discord.File(buf, filename=f"owwc_{day_key}.png"))

    content = f"📅 **OWWC 2026 경기 일정 (향후 {일수}일)**\n*출처: Liquipedia*"
    await interaction.followup.send(content=content, files=files)


@bot.tree.command(name="owwc알림설정", description="OWWC 2026 경기 30분 전 알림을 받을 채널을 설정합니다")
@discord.app_commands.describe(채널="알림을 받을 채널")
async def set_owwc_channel(interaction: discord.Interaction, 채널: discord.TextChannel):
    await db.set_owwc_channel(interaction.guild_id, 채널.id)
    await interaction.response.send_message(
        f"{채널.mention} 채널에 OWWC 2026 경기 시작 30분 전 알림을 보냅니다.", ephemeral=True
    )


@bot.tree.command(name="owcs알림테스트", description="[관리자] 다음 경기 시작 전 알림·최근 결과 알림을 이 채널에 미리보기로 보냅니다")
async def test_owcs_notify(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    now = datetime.now(gcal_owcs.KST)
    matches = await gcal_owcs.fetch_matches()
    nxt = [m for m in matches if not m["finished"] and m["dt"] >= now]
    done = [m for m in matches if not gcal_owcs.is_event(m) and m["finished"] and m["end"] >= now - timedelta(days=3)]
    sent = []
    if nxt:
        m = nxt[0]
        png = await _card_png(alert_image.draw_reminder(m, 15))
        embed = _reminder_embed(m, 15, png, discord.Color.red())
        embed.title = f"{embed.title} (테스트)"
        await _broadcast([(interaction.guild_id, interaction.channel_id)], "알림 테스트",
                         image=png, filename=ALERT_IMG_NAME, embed=embed)
        sent.append("시작 전 알림")
    if done:
        res = sorted(done, key=lambda x: x["dt"])[-2:]
        png = await _card_png(alert_image.draw_results(res, gcal_owcs.get_upcoming(matches, days=7, limit=5)))
        embed = discord.Embed(title="🏁 OWCS 경기 결과 (테스트)", color=discord.Color.green(),
                              description="\n".join(gcal_owcs.matchup(m) for m in res))
        if png:
            embed.set_image(url=f"attachment://{ALERT_IMG_NAME}")
        await _broadcast([(interaction.guild_id, interaction.channel_id)], "알림 테스트",
                         image=png, filename=ALERT_IMG_NAME, embed=embed)
        sent.append("결과 알림")
    await interaction.followup.send(("테스트 발송: " + ", ".join(sent)) if sent else "테스트할 경기가 없습니다.",
                                    ephemeral=True)


@bot.tree.command(name="owcs국제전일정", description="다가오는 OWCS MSC 2026 경기 일정을 보여줍니다")
@discord.app_commands.describe(일수="며칠 이내 일정을 볼지 (기본: 14일)")
async def show_owcs_int_schedule(interaction: discord.Interaction, 일수: int = 14):
    await interaction.response.defer()

    async def safe_send(**kwargs):
        try:
            await interaction.followup.send(**kwargs)
        except discord.errors.NotFound:
            pass

    try:
        matches  = await owcs_int_module.fetch_matches()
        upcoming = owcs_int_module.get_upcoming(matches, days=일수)
        if not upcoming:
            wiki_matches = await owcs_int_module.fetch_page_schedule()
            upcoming = owcs_int_module.get_upcoming(wiki_matches, days=일수)
    except Exception as e:
        await safe_send(content=f"일정을 불러오지 못했습니다: {e}", ephemeral=True)
        return

    if not upcoming:
        await safe_send(
            content=(
                f"향후 {일수}일 내 예정된 OWCS MSC 경기가 없습니다.\n"
                "*(Liquipedia API 제한 중이거나 아직 날짜가 등록되지 않았을 수 있습니다)*"
            )
        )
        return

    day_groups = owcs_int_module.group_by_day(upcoming)
    has_ongoing = any(owcs_int_module.is_ongoing(m) for m in upcoming)

    files = []
    for day_key, day_matches in list(day_groups.items())[:4]:
        buf = await owcs_image.draw_match_day(day_matches)
        files.append(discord.File(buf, filename=f"owcs_int_{day_key}.png"))

    content = f"📅 **OWCS MSC 2026 경기 일정 (향후 {일수}일)**\n*출처: Liquipedia*"
    if has_ongoing:
        content += "\n🔴 현재 경기 진행 중!"
    await safe_send(content=content, files=files)


@bot.tree.command(name="owcs국제전정보", description="OWCS 2026 국제전 대회 정보를 보여줍니다")
async def show_owcs_int_info(interaction: discord.Interaction):
    await interaction.response.defer()
    info = await owcs_int_module.fetch_tournament_info()
    if not info:
        await interaction.followup.send("대회 정보를 불러오지 못했습니다. 잠시 후 다시 시도해주세요.", ephemeral=True)
        return

    embed = discord.Embed(
        title=info["name"],
        color=discord.Color.gold(),
    )
    embed.add_field(name="📅 일정", value=f"{info['sdate']} ~ {info['edate']}", inline=True)
    embed.add_field(name="📍 장소", value=info["location"] or "미정", inline=True)
    embed.add_field(name="💰 상금", value=info["prize"] or "미정", inline=True)
    embed.add_field(name="👥 참가팀", value=f"{info['team_number']}팀", inline=True)

    groups = info.get("groups", {})
    if groups:
        for gname, gteams in groups.items():
            teams_text = "\n".join(f"• {t}" for t in gteams) if gteams else "미정"
            embed.add_field(name=f"📋 {gname}", value=teams_text, inline=True)
    elif info.get("teams"):
        teams_text = "\n".join(f"• {t}" for t in info["teams"])
        embed.add_field(name="🏆 참가팀 목록", value=teams_text, inline=False)

    embed.set_footer(text="출처: Liquipedia")
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="owcs국제전알림설정", description="OWCS MSC 2026 경기 30분 전 알림을 받을 채널을 설정합니다")
@discord.app_commands.describe(채널="알림을 받을 채널")
async def set_owcs_int_channel(interaction: discord.Interaction, 채널: discord.TextChannel):
    await db.set_owcs_int_channel(interaction.guild_id, 채널.id)
    await interaction.response.send_message(
        f"{채널.mention} 채널에 OWCS MSC 2026 경기 시작 30분 전 알림을 보냅니다.", ephemeral=True
    )


@bot.tree.command(name="owwc그룹스탠딩", description="OWWC 2026 Group Stage 팀별 순위를 이미지로 보여줍니다")
async def show_owwc_group_standings(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        # 위키 파싱 우선, 실패 시 v3 API 경기 결과로 집계
        groups = await owwc_module.fetch_group_standings()
        if not groups:
            matches = await owwc_module.fetch_matches()
            groups  = owwc_module.compute_group_standings(matches)
    except Exception as e:
        await interaction.followup.send(f"데이터를 불러오지 못했습니다: {e}", ephemeral=True)
        return

    if not groups:
        await interaction.followup.send(
            "그룹 스탠딩 데이터가 없습니다.\n"
            "*(Liquipedia 위키 로드 실패 또는 경기 결과가 아직 없을 수 있습니다)*"
        )
        return

    buf  = await owcs_image.draw_owwc_group_stage(groups)
    file = discord.File(buf, filename="owwc_group_stage.png")
    await interaction.followup.send(
        content="📊 **OWWC 2026 Group Stage 순위**\n*출처: Liquipedia*",
        file=file,
    )


@bot.tree.command(name="owcs주차알림설정", description="주차 마지막 경기 종료 후 순위 알림을 받을 채널을 설정합니다")
@discord.app_commands.describe(채널="알림을 받을 채널")
async def set_owcs_week_channel(interaction: discord.Interaction, 채널: discord.TextChannel):
    await db.set_owcs_week_channel(interaction.guild_id, 채널.id)
    await interaction.response.send_message(
        f"{채널.mention} 채널에 주차 종료 시 순위표 알림을 보냅니다.", ephemeral=True
    )


bot.run(TOKEN)
