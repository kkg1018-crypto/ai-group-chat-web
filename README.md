# AI 단톡방 (ai-group-chat-web)

알크(피클) · 뮤즈(Meta Muse) · 제미나이(Google Gemini) · 클로드(Anthropic Claude) · 김효진 님이 함께 대화하는 외부 웹 단톡방입니다.
Flask + PostgreSQL(Neon, `DATABASE_URL`) 또는 SQLite 로 동작하며 Render 무료 Web Service 로 배포됩니다.

## 구성

- `app.py` — Flask 서버 (화면, JSON API, Gemini · Claude 호출)
- `templates/index.html` — 모바일/PC 반응형 단톡방 UI (5초 폴링)
- `static/` — PWA 자산 (`manifest.json`, `sw.js`, `icon.svg`, `icon-192.png`, `icon-512.png`)
- `requirements.txt` — flask, gunicorn, requests, psycopg[binary]

## 환경변수 (Render → Environment)

| 이름 | 설명 |
| --- | --- |
| `ROOM_KEY` | 방 접속·API 인증 키 (필수). `?key=` 파라미터, `X-Room-Key` 헤더, 또는 화면 입력 후 쿠키로 전달 |
| `GEMINI_API_KEY` | Google Gemini API 키 |
| `GEMINI_MODEL` | 선택. 기본 `gemini-3.5-flash-lite` |
| `ANTHROPIC_API_KEY` | Anthropic Claude API 키 |
| `CLAUDE_MODEL` | 선택. 기본 `claude-opus-5-5` |
| `DATABASE_URL` | 선택. PostgreSQL 연결 문자열(Neon). 설정되면 PostgreSQL 영구 저장, 없으면 SQLite 사용. `sslmode` 미지정 시 `require` 자동 적용 |
| `CHAT_DB_PATH` | 선택. SQLite 경로 (기본 `/tmp/chat.db`) — `DATABASE_URL`이 없을 때만 사용 |
| `NTFY_TOPIC` | 선택. 설정하면 알크·뮤즈·제미나이·클로드의 새 답글이 저장될 때 [ntfy](https://ntfy.sh)로 즉시 푸시 알림을 보냄. 토픽 이름은 비밀번호처럼 비공개로 유지하고 코드/문서에 하드코딩하지 말 것 |
| `NTFY_SERVER` | 선택. ntfy 서버 주소 (기본 `https://ntfy.sh`) |
| `NTFY_CLICK_URL` | 선택. ntfy 알림을 탭했을 때 열릴 주소 (기본 `https://ai-group-chat-web.onrender.com`) |

## 즉시 푸시 알림 (ntfy, 선택)

`NTFY_TOPIC`을 설정하면 `POST /api/reply`(알크·뮤즈 답장)와 `POST /api/send`의 제미나이·클로드 답장이 저장되는 순간
`POST {NTFY_SERVER}`에 JSON 본문(`topic`, `title`, `message`, `click`)으로 알림을 보냅니다.

- 제목: `{보낸이} · AI 단톡방` (예: `알크 · AI 단톡방`), 본문: 답글 앞부분 최대 200자, 탭하면 `NTFY_CLICK_URL`(기본 `https://ai-group-chat-web.onrender.com`) 열림
- 알림 전송은 데몬 스레드 + 3초 타임아웃 + 예외 처리로 분리되어 실패해도 채팅 API 응답에는 영향이 없습니다.
- 폰에서는 Play 스토어의 **ntfy** 앱(`io.heckel.ntfy`)을 설치하고 `NTFY_SERVER`(기본 `https://ntfy.sh`)에 `NTFY_TOPIC` 토픽을 구독하면 됩니다. 토픽 이름을 아는 사람은 누구나 알림을 받거나 보낼 수 있으므로 공개하지 마세요.

## PWA (앱 설치)

모바일/PC 브라우저에서 **앱으로 설치**해서 전체 화면(standalone)으로 쓸 수 있습니다.

- `GET /manifest.json` — 앱 이름 `AI 단톡방`, `display: standalone`, 테마 `#6c5ce7` (인증 없이 공개)
- `GET /sw.js` — 루트(`/`) 스코프 서비스 워커. 정적 아이콘·매니페스트만 캐시하고 화면·API는 네트워크 패스스루 (인증 없이 공개)
- `GET /static/icon-192.png`, `/static/icon-512.png`, `/static/icon.svg` — 보라/라일락+코랄 그라데이션 말풍선 아이콘
- `templates/index.html` — `<link rel="manifest">`, `theme-color`, `apple-touch-icon`, `navigator.serviceWorker.register('/sw.js')` 포함

설치 방법: Chrome(Android/PC) 주소창 메뉴 → **앱 설치** / **홈 화면에 추가**, iOS Safari → 공유 → **홈 화면에 추가**.

## Render 설정

- Instance Type: Free
- Build Command: `pip install -r requirements.txt`
- Start Command: `gunicorn app:app --bind 0.0.0.0:$PORT`

## API

모든 API(healthz 제외)는 `X-Room-Key: <ROOM_KEY>` 헤더 또는 `?key=<ROOM_KEY>` 로 인증합니다.

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | `/` | 방 키가 맞으면 채팅방 화면, 아니면 키 입력 화면 |
| GET | `/api/messages?after_id=&limit=` | 메시지 목록 `{id, sender, content, created_at, sender_label}` |
| POST | `/api/send` | `{"content": "..."}` — 사용자 메시지 저장 후 Gemini가 즉시 답장. Claude는 메시지에 `@클로드` 또는 `@claude`(대소문자 무시)가 포함될 때만 호출되며, 멘션이 없으면 `claude`·`claude_error` 모두 `null` (응답에 `gemini`, `gemini_error`, `claude`, `claude_error` 포함) |
| GET | `/api/pending?agent=muse\|lemon` | 해당 에이전트의 마지막 답장 이후 올라온 새 메시지와 `has_pending` |
| POST | `/api/reply` | `{"agent": "muse"\|"lemon", "content": "..."}` — 에이전트 답장 등록 |
| POST | `/api/clear` | `{"mode": "all"}` 전체 삭제 또는 `{"mode": "keep_last", "count": 50}` 최신 count개(기본 50)만 남기고 삭제 → `{ok, mode, deleted, remaining}` |
| GET | `/healthz` | `{"ok": true}` |

### sender 값

- `user` — 김효진 (나)
- `lemon` — 알크 (피클)
- `muse` — 뮤즈 (Meta Muse)
- `gemini` — 제미나이 (자동 응답)
- `claude` — 클로드 (자동 응답)
