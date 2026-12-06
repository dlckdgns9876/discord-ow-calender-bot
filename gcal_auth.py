"""구글 캘린더 읽기 권한 refresh token 발급 (최초 1회, 브라우저가 있는 PC에서 실행).

준비:
  1. Google Cloud Console → 새 프로젝트 → "Google Calendar API" 사용 설정
  2. OAuth 동의 화면: 외부, 테스트 사용자에 본인 계정 추가
     → 발급 후 "앱 게시(프로덕션)"로 바꿔야 refresh token이 7일 뒤 만료되지 않음
  3. 사용자 인증 정보 → OAuth 클라이언트 ID → 유형 "데스크톱 앱" → JSON 다운로드
     → 이 폴더에 client_secret.json 으로 저장

실행:
  pip install google-auth-oauthlib
  python gcal_auth.py
  → 출력되는 4줄을 .env 에 붙여넣기 (client_secret.json 은 커밋하지 말 것)
"""

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]

flow  = InstalledAppFlow.from_client_secrets_file("client_secret.json", SCOPES)
creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

print("\n# ── .env 에 추가 ──")
print(f"GCAL_CLIENT_ID={creds.client_id}")
print(f"GCAL_CLIENT_SECRET={creds.client_secret}")
print(f"GCAL_REFRESH_TOKEN={creds.refresh_token}")
print("# GCAL_CALENDAR_ID 는 넣지 않아도 됨 — URL로 구독한 OWTICS 캘린더를 봇이 자동으로 찾음")
