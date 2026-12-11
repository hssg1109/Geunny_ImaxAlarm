# 새 PC 세팅 가이드

CGV 용산 IMAX 알람·자동예매와 메가박스 돌비 알람을 다른 Windows PC에서 처음부터 돌리는 방법입니다.
위에서부터 순서대로 하면 됩니다.

> ⚠️ 이 저장소는 **공개(public)** 입니다. 키·토큰·고객번호·관람권 번호는 절대 커밋하지 말고 `.env` 등
> git에 안 올라가는 파일에만 넣으세요. (아래 "git에 없는 파일" 표 참고)

---

## 0. 무엇이 들어 있나

| 프로그램 | 하는 일 | 실행 |
|---|---|---|
| `alarm.py` | CGV 용산 IMAX — 고른 날짜·시간의 명당 2연석 취소표/신규회차 알림 + **관람권 자동예매** | `py alarm.py` |
| `movie_alarm.py` | CGV 용산 IMAX — 새 영화/새 회차 오픈 알림(14일 범위) | `py movie_alarm.py` |
| `megabox_alarm.py` | 메가박스 남양주스페이스원 돌비 — 명당 취소표/신규회차 알림 (예매는 안 함) | `py megabox_alarm.py` |
| `browser_booking.py` | 자동예매용 Edge 브라우저 (CGV 로그인 1회) | `py browser_booking.py login` |
| `push_notify.py` | 휴대폰 푸시 (카카오톡·Pushover·ntfy·디스코드) | `py push_notify.py test` |

알림은 모두 **PC 토스트 + 경고음**이 기본이고, 휴대폰 푸시는 `.env` 에 설정한 채널로 갑니다.

---

## 1. 설치 (10분)

준비물: Windows 10/11, **Python 3.10 이상**, Git, Microsoft Edge(기본 설치됨)

```powershell
git clone https://github.com/hssg1109/Geunny_ImaxAlarm.git
cd Geunny_ImaxAlarm
py -m pip install -r requirements.txt
copy .env.example .env
```

- 자동예매 브라우저는 PC에 깔린 **Edge** 를 씁니다(`channel="msedge"`). 그래서 `playwright install` 은 보통 필요 없습니다.
  (회사 PC는 보안 프로그램이 Playwright 기본 Chromium 을 깨뜨려서 Edge 로 바꿔둔 것)
- 이미 클론해둔 PC라면 시작 전에 항상 `git pull` 부터.

---

## 2. `.env` 채우기

`.env` 를 메모장으로 열어 아래 값을 채웁니다. **기존 PC의 `.env` 를 안전한 방법(USB, 본인 메신저 나에게 보내기 등)으로 복사해 오는 게 가장 빠릅니다.**
회사/집 차이는 4번 항목 참고.

### 알림만 쓸 때 (최소)

| 변수 | 필요 | 값 |
|---|---|---|
| `PUSHOVER_TOKEN` / `PUSHOVER_USER` | 휴대폰 소리 알림 (권장) | pushover.net 로그인 → 대시보드의 **User Key**, 앱 "영화알람"의 **API Token**. 기존 PC 값 그대로 써도 됨 |
| `KAKAO_REST_API_KEY` / `KAKAO_CLIENT_SECRET` | 카카오톡 나에게 보내기 (무음 기록용) | developers.kakao.com → 앱 "영화알람" → 앱 키 / 보안. 기존 PC 값 그대로 |
| `PUSH_DISABLE` | 막힌 채널 끄기 | 회사 PC: `discord,ntfy` / 집 PC: 비움 |
| `NTFY_TOPIC` | (선택) ntfy 푸시 | 집 PC에서만. 길고 랜덤한 문자열 |
| `DISCORD_WEBHOOK_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | (선택) CGV 알람 메시지 | 회사망에서는 막혀 있음 → 비워둠 |

나머지 `MOV_NO`, `SITE_NO`, `CO_CD`, `RTCTL_SCOP_CD`, `WATCH_DATES` 는 예시 값 그대로 두면 됩니다(실행 시 화면에서 고름).

### CGV 자동예매까지 쓸 때 (추가)

| 변수 | 값 |
|---|---|
| `CUST_NO` | CGV 고객번호. 기존 PC `.env` 에서 복사 (CGV 웹 DevTools 요청 URL의 `custNo=` 값) |
| `GIFTC_NOS` | 쓸 관람권 번호 **정확히 2개**, 쉼표 구분. CGV 앱 "마이 관람권함". IMAX 영화 전용 관람권이라 일반 IMAX 영화에만 적용됨 |
| `DRY_RUN` | `true` = 좌석만 잡았다가 바로 취소(테스트). **실제 예매는 `false`** |

설정 확인:

```powershell
py push_notify.py test
```

`[푸시] 전송 완료: kakao, pushover` 가 나오고 휴대폰에 알림이 오면 OK.

---

## 3. git에 없는 파일 (PC마다 따로)

| 파일/폴더 | 언제 필요 | 새 PC에서 만드는 법 |
|---|---|---|
| `.env` | 항상 | 2번 |
| `kakao_token.json` | 카카오톡 푸시 | `py push_notify.py kakao-login` → 뜨는 브라우저에서 카카오 로그인·동의 (**"카카오톡 메시지 전송" 체크 필수**). 약 2달마다 다시. 기존 PC 파일을 복사해도 됨 |
| `cgv_browser_profile/` | CGV 자동예매 | `py browser_booking.py login` → 뜨는 Edge 창에서 CGV 로그인 (한 번이면 유지) |
| `payment_template.json` | CGV **실제** 예매(DRY_RUN=false) | **기존 PC에서 복사** (개인 결제정보가 암호화돼 들어 있으니 안전하게 옮길 것). 없으면 `py capture_booking_flow.py` 로 실제 결제 1회를 직접 진행하며 다시 캡처해야 함 |
| `config.json` | CGV 알람 설정 | `py alarm.py` 첫 실행 때 자동 생성 |
| `megabox_config.json` | 메가박스 알람 설정 | `py megabox_alarm.py` 첫 실행 때 자동 생성 |
| `auto_book.log`, `megabox_alarm.log` | 기록 | 자동 생성 |

---

## 4. 회사 PC vs 집 PC

| | 회사 PC | 집 PC |
|---|---|---|
| 휴대폰 푸시 | 카카오·Pushover만 됨 → `PUSH_DISABLE=discord,ntfy` | 전부 됨 |
| Telegram/디스코드 (CGV 알람 메시지) | 막힘 → 비워둠 | 사용 가능 |
| 자동예매 브라우저 | Edge | Edge |

**같은 알람을 두 PC에서 동시에 돌리지 마세요.**
- 알림이 두 번씩 오고, 요청이 2배라 사이트에서 차단될 수 있습니다.
- 특히 CGV 자동예매(`auto_book: true`)를 두 PC에서 켜면 **이중 예매** 위험이 있습니다. 한 PC에서만 켜세요.

---

## 5. 실행

알람은 **별도 PowerShell 창**에서 띄우세요. (Claude 앱 같은 프로그램 안의 터미널에서 띄우면 그 앱이 재시작될 때 알람도 같이 꺼집니다.)

```powershell
cd C:\경로\Geunny_ImaxAlarm
py megabox_alarm.py
```

```powershell
cd C:\경로\Geunny_ImaxAlarm
py alarm.py
```

- 처음엔 날짜 → 영화 → 날짜별 시간 → 명당 조건 순서로 고릅니다. 다음부터는 **Enter** 한 번이면 저장된 설정으로 시작.
- 메가박스: 저장된 설정 질문에서 **`t`** → 날짜별 신규회차 시간대만 변경 (예: `17-22`, `all`, 심야는 `25:30` 처럼)
- 메가박스는 1분마다 `감시 중 — 라운드 …` 한 줄이 찍히면 정상. 변화가 있을 때만 즉시 출력.
- 종료: `Ctrl+C`

### 알림 링크
- **메가박스**: 해당 회차 좌석선택 화면이 메가박스 앱으로 바로 열림 (Pushover 는 앱 스킴, 카카오는 브라우저 거쳐 앱)
- **CGV**: GitHub Pages(`docs/cgv/index.html`)를 거쳐 CGV 앱으로 이동

---

## 6. CGV 자동예매 켜기 (실제 결제)

1. `.env`: `CUST_NO`, `GIFTC_NOS`(2장), `DRY_RUN=false`
2. `payment_template.json` 복사, `py browser_booking.py login` 으로 CGV 로그인
3. `config.json`: `"auto_book": true`, `"auto_book_armed": true`
4. `py alarm.py` 시작 화면의 **자동예매 상태** 줄이 `✅ 켜짐` 인지 확인

- 1회 성공하면 `auto_book_armed` 가 `false` 로 바뀌어 더 예매하지 않음 (다시 쓰려면 `true` 로)
- 관람권으로 전액 커버되지 않으면(카드결제 필요) 확정하지 않고 중단
- 신규회차 직후 CGV가 "예매 서비스 준비 중(10091)"을 주면 최대 3분간 2초마다 재시도하고, 대기 시작을 바로 알림
- 처음엔 `DRY_RUN=true` 로 한 번 돌려서 좌석 선점→취소가 되는지 확인 권장

---

## 7. 기록(로그)

| 파일 | 내용 |
|---|---|
| `auto_book.log` | CGV `명당감지` / `예매대기` / `예매성공` / `예매실패` / `예매포기` / `DRY_RUN` |
| `megabox_alarm.log` | 메가박스 `명당오픈` / `신규회차` / `요청제한` |

---

## 8. 문제 해결

| 증상 | 해결 |
|---|---|
| `[푸시] kakao 실패 … insufficient scopes` | `py push_notify.py kakao-login` 다시, 동의 화면에서 **카카오톡 메시지 전송** 체크 |
| 카카오 "리프레시 토큰 N일 남음" | 만료 전에 `py push_notify.py kakao-login` |
| 카카오 메시지가 와도 폰이 안 울림 | 정상 (나에게 보내기는 무음). 소리 알림은 Pushover |
| Pushover 알림이 안 옴 | 휴대폰 Pushover 앱 로그인(기기 등록) 확인. 30일 체험 후 앱 내 1회 결제($5) 필요 |
| `CGV 로그인 필요/만료` | 알람 끄고 `py browser_booking.py login` |
| `payment_template.json 없음` | 3번 표 — 기존 PC에서 복사 |
| `요청 제한 감지` | 자동으로 1~20분 쉬었다 재개. 같은 알람을 여러 개 띄우지 않았는지 확인 |
| 터미널에 아무것도 안 나옴 | 메가박스는 1분마다 상태 한 줄, CGV 는 매 라운드 `[시각] 라운드 N` 출력. 둘 다 안 나오면 꺼진 것 |
