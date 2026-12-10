"""
휴대폰 푸시 알림 — .env 에 설정된 채널로 모두 보낸다 (설정 안 된 채널은 건너뜀)

  채널          .env 설정                                사내망(회사 PC)
  ─────────────────────────────────────────────────────────────────────
  카카오톡       KAKAO_REST_API_KEY (+ 최초 1회 kakao-login)   ⭕ 됨
  Pushover      PUSHOVER_TOKEN, PUSHOVER_USER                 ⭕ 됨
  ntfy          NTFY_TOPIC (NTFY_SERVER, 기본 https://ntfy.sh)  ❌ 차단 (집 PC용)
  디스코드       DISCORD_WEBHOOK_URL                           ❌ 차단 (집 PC용)
  PUSH_DISABLE=discord,ntfy 처럼 쓰면 해당 채널을 끈다 (회사 PC에서 매번 실패 로그 안 보이게).

명령:
  py push_notify.py kakao-login   카카오 토큰 최초 발급 (브라우저에서 본인이 직접 로그인)
  py push_notify.py test          설정된 모든 채널로 테스트 알림 전송
"""

import asyncio
import html
import json
import os
import re
import sys
import time
from pathlib import Path

from curl_cffi.requests import AsyncSession
from dotenv import load_dotenv

BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

KAKAO_REST_API_KEY   = os.getenv("KAKAO_REST_API_KEY", "")
KAKAO_CLIENT_SECRET  = os.getenv("KAKAO_CLIENT_SECRET", "")   # 앱에서 Client Secret을 켠 경우만
KAKAO_REDIRECT_URI   = os.getenv("KAKAO_REDIRECT_URI", "http://localhost:5009/kakao")
KAKAO_TOKEN_FILE     = BASE_DIR / "kakao_token.json"
PUSHOVER_TOKEN       = os.getenv("PUSHOVER_TOKEN", "")
PUSHOVER_USER        = os.getenv("PUSHOVER_USER", "")
NTFY_SERVER          = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC           = os.getenv("NTFY_TOPIC", "")
DISCORD_WEBHOOK_URL  = os.getenv("DISCORD_WEBHOOK_URL", "")
PUSH_DISABLE         = {c.strip().lower() for c in os.getenv("PUSH_DISABLE", "").split(",") if c.strip()}

_failed_once: set[str] = set()   # 같은 채널 실패 로그는 처음 한 번만 자세히


def _log_fail(channel: str, why: str) -> None:
    if channel not in _failed_once:
        _failed_once.add(channel)
        print(f"[{channel}] 전송 실패: {why} (이후 같은 실패는 생략)", flush=True)


def enabled_channels() -> list[str]:
    ch = []
    if KAKAO_REST_API_KEY:
        ch.append("kakao")
    if PUSHOVER_TOKEN and PUSHOVER_USER:
        ch.append("pushover")
    if NTFY_TOPIC:
        ch.append("ntfy")
    if DISCORD_WEBHOOK_URL:
        ch.append("discord")
    return [c for c in ch if c not in PUSH_DISABLE]


def _link_title(url: str) -> str:
    return "좌석 선택하기" if "/booking/seat" in url else "예매 페이지"


# 메가박스 공식 앱 연결 주소(https://m.megabox.co.kr/re/WebApp/<경로>)는 브라우저를 한 번 거쳐 앱을 연다.
# 앱 스킴(megaboxapp:///<경로>)을 바로 받을 수 있는 채널(Pushover)은 스킴으로 보내 앱이 곧장 열리게 한다.
_MEGABOX_REDIRECT = re.compile(r"^https://m\.megabox\.co\.kr/re/(?:WebApp|AppOnly)(/.*)$")


def app_scheme_url(url: str) -> str:
    m = _MEGABOX_REDIRECT.match(url or "")
    return f"megaboxapp://{m.group(1)}" if m else url


# ── 카카오톡 나에게 보내기 ────────────────────────────────────────────────────

def _kakao_load() -> dict:
    if KAKAO_TOKEN_FILE.exists():
        return json.loads(KAKAO_TOKEN_FILE.read_text(encoding="utf-8"))
    return {}


def _kakao_save(tok: dict) -> None:
    KAKAO_TOKEN_FILE.write_text(json.dumps(tok, indent=2), encoding="utf-8")


async def _kakao_token_request(s: AsyncSession, data: dict) -> dict:
    data = {"client_id": KAKAO_REST_API_KEY, **data}
    if KAKAO_CLIENT_SECRET:
        data["client_secret"] = KAKAO_CLIENT_SECRET
    r = await s.post("https://kauth.kakao.com/oauth/token", data=data, timeout=10)
    body = r.json()
    if r.status_code != 200:
        raise RuntimeError(f"토큰 발급 실패 HTTP {r.status_code}: {body.get('error_description') or body}")
    return body


def _kakao_merge(old: dict, new: dict) -> dict:
    now = time.time()
    tok = dict(old)
    tok["access_token"] = new["access_token"]
    tok["access_expires_at"] = now + int(new.get("expires_in", 21599))
    if new.get("refresh_token"):   # 리프레시 토큰은 만료 1달 이내일 때만 새로 내려온다
        tok["refresh_token"] = new["refresh_token"]
        tok["refresh_expires_at"] = now + int(new.get("refresh_token_expires_in", 5184000))
    return tok


async def _kakao_access_token(s: AsyncSession) -> str:
    tok = _kakao_load()
    if not tok.get("refresh_token"):
        raise RuntimeError("토큰 없음 — 'py push_notify.py kakao-login' 먼저 실행")
    if time.time() < tok.get("access_expires_at", 0) - 300:
        return tok["access_token"]
    new = await _kakao_token_request(s, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
    tok = _kakao_merge(tok, new)
    _kakao_save(tok)
    days = (tok.get("refresh_expires_at", 0) - time.time()) / 86400
    if days < 14:
        print(f"[kakao] 리프레시 토큰 {days:.0f}일 남음 — 만료 전 'py push_notify.py kakao-login' 다시 실행 필요", flush=True)
    return tok["access_token"]


async def send_kakao(s: AsyncSession, title: str, body: str, url: str) -> None:
    access = await _kakao_access_token(s)
    text = f"{title}\n{body}"
    if len(text) > 200:                       # 텍스트 템플릿 최대 200자
        text = text[:197] + "…"
    template = {"object_type": "text", "text": text, "button_title": _link_title(url),
                "link": {"web_url": url, "mobile_web_url": url}}
    r = await s.post("https://kapi.kakao.com/v2/api/talk/memo/default/send",
                     headers={"Authorization": f"Bearer {access}"},
                     data={"template_object": json.dumps(template, ensure_ascii=False)}, timeout=10)
    if r.status_code != 200 or r.json().get("result_code") != 0:
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:150]}")


# ── Pushover / ntfy / Discord ───────────────────────────────────────────────

async def send_pushover(s: AsyncSession, title: str, body: str, url: str, urgent: bool) -> None:
    # 링크 버튼 = 앱 스킴(앱 바로 열림), 본문 끝 '웹으로 열기' = https 주소(앱이 안 열릴 때 대비)
    app_url = app_scheme_url(url)
    message = html.escape(body[:900])
    if url and app_url != url:
        message += f'\n<a href="{html.escape(url)}">웹으로 열기</a>'
    r = await s.post("https://api.pushover.net/1/messages.json", data={
        "token": PUSHOVER_TOKEN, "user": PUSHOVER_USER, "title": title[:250], "message": message,
        "html": "1", "url": app_url, "url_title": _link_title(url) + (" (앱)" if app_url != url else ""),
        "priority": "1" if urgent else "0",
    }, timeout=10)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:150]}")


async def send_ntfy(s: AsyncSession, title: str, body: str, url: str, urgent: bool) -> None:
    # JSON으로 보내야 제목에 한글을 쓸 수 있다 (헤더 방식은 ASCII만)
    r = await s.post(NTFY_SERVER, json={
        "topic": NTFY_TOPIC, "title": title, "message": body, "click": url,
        "priority": 5 if urgent else 3, "tags": ["movie_camera"],
    }, timeout=10)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:150]}")


async def send_discord(s: AsyncSession, title: str, body: str, url: str) -> None:
    r = await s.post(DISCORD_WEBHOOK_URL, json={"content": f"**{title}**\n{body}\n{url}"[:2000]}, timeout=10)
    if r.status_code not in (200, 204):
        raise RuntimeError(f"HTTP {r.status_code}")


# ── 공용 진입점 ──────────────────────────────────────────────────────────────

async def send_push(title: str, body: str, url: str = "", urgent: bool = False) -> None:
    """설정된 모든 채널로 동시에 전송. 실패해도 예외를 올리지 않는다 (감시 루프가 멈추면 안 되므로)."""
    channels = enabled_channels()
    if not channels:
        return
    async with AsyncSession(impersonate="chrome") as s:
        jobs = {
            "kakao":    lambda: send_kakao(s, title, body, url),
            "pushover": lambda: send_pushover(s, title, body, url, urgent),
            "ntfy":     lambda: send_ntfy(s, title, body, url, urgent),
            "discord":  lambda: send_discord(s, title, body, url),
        }
        results = await asyncio.gather(*(jobs[c]() for c in channels), return_exceptions=True)
    ok = []
    for c, res in zip(channels, results):
        if isinstance(res, Exception):
            _log_fail(c, f"{type(res).__name__}: {str(res)[:120]}")
        else:
            ok.append(c)
            _failed_once.discard(c)
    if ok:
        print(f"[푸시] 전송 완료: {', '.join(ok)}", flush=True)


# ── 카카오 최초 로그인 ───────────────────────────────────────────────────────

def kakao_login() -> None:
    """브라우저에서 카카오 로그인·동의 → localhost로 돌아온 code를 받아 토큰 저장."""
    import webbrowser
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlencode, urlparse

    if not KAKAO_REST_API_KEY:
        sys.exit(".env 에 KAKAO_REST_API_KEY 를 먼저 넣어주세요.")
    redirect = urlparse(KAKAO_REDIRECT_URI)
    auth_url = "https://kauth.kakao.com/oauth/authorize?" + urlencode({
        "client_id": KAKAO_REST_API_KEY, "redirect_uri": KAKAO_REDIRECT_URI,
        "response_type": "code", "scope": "talk_message",
    })
    got: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            got["code"] = (q.get("code") or [""])[0]
            got["error"] = (q.get("error_description") or q.get("error") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "카카오 연결 완료 — 이 창은 닫아도 됩니다." if got["code"] else f"실패: {got['error']}"
            self.wfile.write(msg.encode("utf-8"))

        def log_message(self, *args):
            pass

    server = HTTPServer((redirect.hostname or "localhost", redirect.port or 80), Handler)
    print("브라우저에서 카카오 로그인 후 '카카오톡 메시지 전송'에 동의해주세요.")
    print(f"(브라우저가 안 뜨면 이 주소를 직접 여세요)\n{auth_url}\n")
    webbrowser.open(auth_url)
    while "code" not in got:
        server.handle_request()
    server.server_close()
    if not got["code"]:
        sys.exit(f"로그인 실패: {got['error']}")

    async def exchange():
        async with AsyncSession(impersonate="chrome") as s:
            new = await _kakao_token_request(s, {"grant_type": "authorization_code",
                                                 "redirect_uri": KAKAO_REDIRECT_URI, "code": got["code"]})
        _kakao_save(_kakao_merge({}, new))
        days = (_kakao_load()["refresh_expires_at"] - time.time()) / 86400
        print(f"카카오 토큰 저장 완료 ({KAKAO_TOKEN_FILE.name}) — 약 {days:.0f}일 동안 자동 갱신, 그 뒤 다시 로그인 필요")

    asyncio.run(exchange())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "test"
    if cmd == "kakao-login":
        kakao_login()
    elif cmd == "test":
        print("설정된 채널:", ", ".join(enabled_channels()) or "(없음 — .env 설정 필요)")
        asyncio.run(send_push("🎬 알람 테스트", "휴대폰 알림이 잘 오는지 확인용 메시지입니다.",
                              "https://m.megabox.co.kr/booking", urgent=False))
    else:
        print(__doc__)
