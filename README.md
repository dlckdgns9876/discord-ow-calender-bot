# 디스코드 오버워치 캘린더 봇

OWCS(오버워치 챔피언스 시리즈) 경기 일정·결과·대진표를 디스코드로 알려 주는 봇.
경기 데이터는 **Liquipedia에서 자동으로** 가져오므로, 새 시즌·새 대회가 시작돼도 따로 설정할 필요가 없다.
서버 멤버끼리 쓰는 일정 캘린더 기능도 함께 있다.

## 실행

```
pip install -r requirements.txt
python bot.py
```

`.env` 에 최소 `DISCORD_TOKEN` 이 있어야 한다. 그 밖의 값은 아래 [설정](#설정-env) 참고.
업데이트는 `git pull` 후 봇을 다시 켜면 된다. 새 슬래시 명령은 디스코드에 반영되기까지 몇 분 걸릴 수 있다.

## 데이터 출처

| 항목 | 출처 | 자동 |
|---|---|---|
| 일정 · 결과 · 진행 중 세트 스코어 | Liquipedia 위키 API | ✅ |
| 대진표 구조 (승자조·패자조·결승) | Liquipedia 대진표 원문으로 자동 생성 | ✅ |
| 특별 일정 (발표, 쇼매치 등) | `special_events.json` | 직접 입력 |
| 예비 | 구글 캘린더 (OWTICS 구독) | Liquipedia를 못 받을 때만 |

- **대회 자동 탐색**: 6시간마다 `Overwatch Champions Series/<연도>/` 아래 페이지를 확인해,
  지난 10일 ~ 앞으로 30일 사이에 경기가 있는 대회만 고른다. 11~12월엔 다음 해 페이지도 본다.
- **갱신 간격**: 경기 중 5분, 평소 30분. 진행 중인 대회 페이지만 한 번의 요청으로 다시 읽는다.
- **요청 규칙**: 웹페이지(HTML)를 긁지 않고 공식 위키 API(`api.php`)만 쓴다.
  모든 Liquipedia 요청은 `liquipedia.py` 를 거쳐 간격 제한(parse 30초, 그 외 2.5초)과 429 대기를 지킨다.
- **지역**: 기본은 한국·아시아·국제전만 (NA·EMEA·중국·일본/퍼시픽 제외, `LP_EXCLUDE` 로 변경).
- **디스크 캐시**: 받은 데이터를 `lp_owcs_cache.json` 에 저장해, 재시작해도 바로 알림이 이어진다.
- **출처 표기**: Liquipedia 데이터는 CC-BY-SA 3.0. 이미지·알림 하단에 출처를 표기한다.

## 알림 (모두 이미지 카드)

`/owcs캘린더알림설정` 으로 정한 채널에 보낸다.

| 알림 | 시점 | 카드 |
|---|---|---|
| 경기 시작 전 | 30분 전(주황), 15분 전(빨강) | 큰 로고 · VS · 시작 시각 · 대회명 · 경기 방식(7전 4선승 등) |
| 특별 일정 | 30분 전, 15분 전 | 보라색 카드 |
| 맵 종료 | 진행 중 경기의 맵이 끝날 때마다 | 현재 세트 스코어 · 매치 포인트 · 맵별 결과(맵 이름·맵 점수·승리 팀) |
| 경기 결과 | Liquipedia에서 종료 확인 후 | 큰 점수판(이긴 팀 강조·WIN) + 다음 경기 목록 |
| OWWC · 국제전(MSC) | 30분 전 | 경기 시작 전 카드와 같은 모양 |

- 카드와 함께 휴대폰 미리보기용 한 줄이 붙고, 이미지를 못 만들면 글자로만 보낸다.
- 같은 알림은 한 번만 보낸다 (DB에 기록).
- 맵 종료 알림은 Liquipedia에 맵 결과가 올라온 뒤 최대 5분 안에 간다. 갱신 사이에 맵이 두 개 끝났으면 한 번에 묶어 보낸다.
  마지막 맵은 경기 결과 알림이 대신한다. 끄려면 `MAP_ALERTS=0`.

### 앞 경기가 길어질 때

같은 날·같은 대회(한 방송) 안에서:

1. 앞 경기가 **진행 중**이면 뒤 일정은 `대기` — 시작 전 알림을 보류한다.
2. 앞 경기가 **끝나면** (Liquipedia에서 종료를 확인한 시각) + 쉬는 시간 10분을 다음 일정 시작으로 계산한다.
3. 원래보다 늦어지면 시각을 미루고 `앞 경기 지연 +N분 (원래 HH:MM)` 으로 표시한다. 뒤 일정도 차례로 밀린다.
4. 결과가 4시간 넘게 안 올라오면 대기를 풀고 원래 시각대로 알린다.

동시에 시작하는 경기끼리는 서로 막지 않는다.

## 명령어

### OWCS 알림 (Liquipedia 자동)

| 명령 | 설명 |
|---|---|
| `/owcs캘린더알림설정` | 시작 전 알림·결과 알림을 받을 채널 지정 |
| `/owcs맵알림설정` | 맵 종료 스코어 알림만 다른 채널로 (설정 안 하면 위 채널로 감) |
| `/owcs맵알림해제` | 맵 알림 채널 설정을 지우고 위 채널로 되돌리기 |
| `/owcs캘린더일정` | 오늘 결과 · 진행 중(LIVE) · 예정 경기를 이미지 한 장으로 (대기·지연 표시) |
| `/owcs국제전대진표` | 진행 중인 국제전(World Finals, MSC 등) 포맷과 대진표 |
| `/owcs대진표` | 진행 중인 OWCS Korea(아시아 포함) 플레이오프 대진표 |
| `/owcs알림테스트` | 다음 경기 시작 전 카드 · 최근 결과 카드를 이 채널에 미리보기 |

대진표 구분은 Liquipedia 페이지 경로로 한다: 지역 이름이 없으면 국제전,
`Korea` 가 있거나 일본·퍼시픽이 아닌 `Asia` 대회면 한국.

### 기존 기능

| 명령 | 설명 |
|---|---|
| `/owcs일정`, `/owcs순위`, `/owcs주차알림설정` | OWCS Korea 일정 · 순위표 · 주차 종료 순위 알림 |
| `/owcs알림설정` | 예전 OWCS Korea 30분 전 알림 채널 (`LEGACY_OWCS_ALERTS=1` 일 때만 동작) |
| `/owwc일정`, `/owwc그룹스탠딩`, `/owwc알림설정` | OWWC 2026 |
| `/owcs국제전일정`, `/owcs국제전정보`, `/owcs국제전알림설정` | OWCS MSC 2026 |
| `/일정추가`, `/일정목록`, `/일정수정`, `/일정삭제`, `/캘린더` | 서버 일정 캘린더 |
| `/ping` | 응답 확인 |

## 설정 (`.env`)

| 값 | 기본 | 설명 |
|---|---|---|
| `DISCORD_TOKEN` | (필수) | 봇 토큰 |
| `LIQUIPEDIA_CONTACT` | 없음 | Liquipedia 요청 User-Agent에 넣을 연락처 (권장) |
| `LP_EXCLUDE` | `NA;North America;EMEA;China;Japan;Pacific;Japan Pacific` | 알림에서 뺄 지역. `none` 이면 전 지역 |
| `LP_SCHEDULE` | `1` | `0` 이면 Liquipedia 대신 구글 캘린더 사용 |
| `LP_PAGES` | 없음 | 자동 탐색 대신 이 페이지들만 읽기 (`;` 구분) |
| `LP_RESULTS_TTL` | `1800` | 평소 다시 읽는 간격(초). 경기 중엔 300초 |
| `DELAY_BREAK_MINUTES` | `10` | 앞 경기 종료 후 다음 일정까지 쉬는 시간(분) |
| `MAP_ALERTS` | `1` | `0` 이면 맵 종료 스코어 알림 끔 |
| `LEGACY_OWCS_ALERTS` | `0` | `1` 이면 예전 OWCS Korea 30분 전 알림 사용 |
| `LIQUIPEDIA_API_KEY` | 없음 | 기존 OWWC·MSC·순위 기능용 Liquipedia v3 API 키 |
| `GCAL_CLIENT_ID`, `GCAL_CLIENT_SECRET`, `GCAL_REFRESH_TOKEN` | 없음 | 구글 캘린더 예비 수단 (`gcal_auth.py` 로 발급). 없어도 됨 |
| `GCAL_CALENDAR_ID`, `GCAL_AUTO_DISCOVER` | 없음 / 켬 | 읽을 캘린더 지정 / URL 구독 캘린더 자동 탐색 |

`.env` 와 `client_secret*.json` 은 커밋하지 않는다 (`.gitignore`).

## special_events.json

경기 목록에 없는 일정과 시각 보정. **봇을 재시작하지 않아도 1분 안에 반영**된다. 시각은 KST(`+09:00`).

```json
{
  "match_time_overrides": {
    "lp_26WORLDFIN_R7M1": "2026-12-06T18:00:00+09:00"
  },
  "events": [
    {"id": "wf2026-esports-segment", "title": "E스포츠 발표", "emoji": "📢",
     "start": "2026-12-06T17:30:00+09:00", "end": "2026-12-06T18:00:00+09:00",
     "label": "Overwatch Champions Series 2026 World Finals"}
  ]
}
```

- `match_time_overrides`: Liquipedia 시각이 실제 방송과 다를 때 경기별로 바로잡는다.
  키는 경기 id — Liquipedia 경기는 `lp_<대진표 id>_<R?M?>` (예: 대진표 `id=26WORLDFIN` 의 `R7M1`).
- `events`: 신규 영웅 공개·발표 등. `label` 을 경기와 같은 대회명으로 두면 같은 방송으로 보고 지연 계산에 포함된다.
- `calendar_time_offset_minutes`: 모든 경기 시각을 일괄 보정(분). 보통 0.

## 파일 구성

| 파일 | 역할 |
|---|---|
| `bot.py` | 디스코드 봇 · 알림 루프 · 명령어 |
| `lp_owcs.py` | Liquipedia 대회 자동 탐색, 경기·대진표 파싱, 대진표 구조 생성 |
| `liquipedia.py` | Liquipedia 요청 공용 창구 (간격 제한, 429 대기, User-Agent) |
| `gcal_owcs.py` | 경기 공급(Liquipedia → 구글 캘린더 예비), 특별 일정, 지연 처리, 알림 대상 선별 |
| `alert_image.py` | 알림 카드 이미지 (시작 전 · 특별 일정 · 결과) |
| `gcal_image.py` | 결과 · LIVE · 예정 종합 이미지 |
| `bracket_image.py` | 대진표 이미지 |
| `gcal_auth.py` | 구글 캘린더 refresh token 발급 (예비 수단용, 1회) |
| `owcs.py`, `owwc.py`, `owcs_international_exhibition.py`, `owcs_image.py` | 기존 OWCS Korea · OWWC · MSC 기능 |
| `calendar_image.py`, `db.py` | 서버 일정 캘린더 · SQLite 저장 |
| `logos/` | 팀 로고 (`mapping.json`, 이름 대소문자 무시) |

## 알아둘 점

- Liquipedia는 편집자가 갱신하므로 결과가 몇 분 늦을 수 있다 (구글 캘린더는 2~4시간).
- Liquipedia 경기 시각이 실제 방송과 다를 때가 있다 → `special_events.json` 의 `match_time_overrides`.
- 지연 계산의 다음 시작 시각은 "앞 경기 종료 + 10분" 추정이라, 방송이 더 오래 쉬면 알림이 조금 일찍 갈 수 있다.
- 구글 캘린더 → Liquipedia 로 처음 바꿨을 때 이미 지난 경기는 다시 알리지 않는다 (1회).
