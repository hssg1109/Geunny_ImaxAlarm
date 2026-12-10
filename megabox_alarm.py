"""
메가박스 돌비시네마 취소표/신규회차 알람 (조회 전용 — 예매·결제는 하지 않음)

  - 시작하면 IMAX 알람(alarm.py)처럼 날짜 → 영화 → 날짜별 시간을 고른다 (megabox_config.json에 저장)
  - 취소표  : 고른 날짜·시간 회차의 명당 구역에 '연속 2석'이 새로 생기면 알림
  - 신규회차: 고른 날짜에 새 회차가 열리면 알림
              · 시간을 '전체'로 둔 날짜 → 시간대(예: 17:00-22:00)를 정했으면 그 안의 새 회차만, 안 정했으면 전부
                (이 시간대는 그 날짜의 취소표 감시에도 똑같이 적용)
              · 시간을 골랐던 날짜 → "새로 열리는 회차도 감시"에서 정한 범위(17:00-22:00 / all)에 들 때만
              · 저장된 설정으로 시작할 때 't' 를 누르면 날짜별 시간대만 바꿀 수 있다
  - 알림 링크: 해당 회차의 메가박스 앱 좌석선택 화면 (Pushover 는 앱 스킴으로 바로, 카카오는 공식 앱 연결 주소로)
  - 신규회차로 알림 보낸 회차는 그 뒤로 취소표 감시 대상에도 들어간다

실행:  py megabox_alarm.py
알림:  윈도우 토스트+경고음(alarm.py notify) + 휴대폰 푸시(push_notify.py: 카카오톡/Pushover/ntfy/디스코드)
       명당 취소표·신규회차 오픈 모두 휴대폰으로 간다. 채널 설정은 .env (push_notify.py 맨 위 설명 참고)
"""

import asyncio
import html
import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from curl_cffi.requests import AsyncSession

from alarm import _IMPERSONATE, _input, notify
from push_notify import enabled_channels, send_push

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR    = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "megabox_config.json"
LOG_FILE    = BASE_DIR / "megabox_alarm.log"

SCHEDULE_URL = "https://www.megabox.co.kr/on/oh/ohc/Brch/schedulePage.do"
SEAT_URL     = "https://www.megabox.co.kr/on/oh/ohz/PcntSeatChoi/selectSeatList.do"
HEADERS = {
    "accept": "application/json, text/javascript, */*; q=0.01",
    "content-type": "application/json;charset=UTF-8",
    "x-requested-with": "XMLHttpRequest",
    "origin": "https://www.megabox.co.kr",
    "referer": "https://www.megabox.co.kr/booking/timetable",
}
SEAT_AVAILABLE = "GERN_SELL"           # 예매 가능 (SCT04 = 판매됨)
SEAT_EXCLUDE_CLASS = {"DISABLED_CLS"}  # 장애인석은 명당 판정에서 제외

DEFAULT_CONFIG = {
    "brch_no": "0019",            # 남양주현대아울렛스페이스원 (하남스타필드는 4651)
    "brch_name": "남양주스페이스원",
    "theater_keyword": "DOLBY",   # 상영관 이름(theabExpoNm)에 이 글자가 있으면 감시
    "movie_no": "",               # 대표 영화번호(rpstMovieNo) — 자막/더빙 등 버전을 묶은 번호. 비우면 전체 영화
    "movie_name": "",
    "watch_dates": [],            # 감시 날짜 YYYYMMDD
    "watch_times": {},            # {날짜: ["19:10", ...]} — 빈 목록이면 그 날짜 전체 시간
    "watch_new_sessions": {},     # {날짜: {"mode": "all"} | {"mode": "range", "start": "17:00", "end": "22:00"}}
    # 남양주 돌비관: A~M열, 1~24번, 통로가 6|7번·18|19번 사이 → 가운데 블록 7~18번
    "prime_rows": ["F", "G", "H", "I", "J"],
    "prime_seat_min": 8,
    "prime_seat_max": 17,
    "request_gap": 1.5,           # 요청 사이 최소 간격(초)
    "seat_recheck": 300,          # 잔여석 수가 그대로여도 이 시간(초)마다 좌석배치 다시 확인
}

RATE_LIMIT_BACKOFF = [60, 180, 300, 600, 1200]
# /re/WebApp/<경로> = 메가박스 공식 앱 연결 주소: 앱이 깔려 있으면 앱(megaboxapp:///<경로>)으로, 없으면 모바일웹으로 연다.
# https 라서 카카오 버튼(등록 도메인 m.megabox.co.kr)·Pushover 어디서든 쓸 수 있다.
APP_REDIRECT = "https://m.megabox.co.kr/re/WebApp"
BOOKING_LINK = APP_REDIRECT + "/booking/theater?brchNo1={brch}&brchDirectAt=Y"
# 회차 좌석선택 화면으로 바로 가는 링크 (모바일웹 AppDomain.Booking.seat 과 같은 GET 주소, 로그인 없이 열림)
SEAT_LINK = APP_REDIRECT + "/booking/seat?playSchdlNo={schdl}&brchNo1={brch}&playDe={date}&startPoint=/main"


def seat_link(s: dict, cfg: dict) -> str:
    return SEAT_LINK.format(schdl=s["id"], brch=cfg["brch_no"], date=s["date"])
DOW = "월화수목금토일"


class RateLimitError(Exception):
    pass


# ── 설정/로그 ────────────────────────────────────────────────────────────────

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def log_event(event: str, text: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} | {event} | {text}"
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as e:
        print(f"[로그] 기록 실패: {e}", flush=True)


# ── 요청 간격 ────────────────────────────────────────────────────────────────

_last_request = 0.0
_request_gap = DEFAULT_CONFIG["request_gap"]


async def pace() -> None:
    global _last_request
    wait = _last_request + _request_gap - time.monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    _last_request = time.monotonic()


async def post_json(client: AsyncSession, url: str, body: dict) -> dict:
    await pace()
    r = await client.post(url, json=body, headers=HEADERS, timeout=15)
    if r.status_code in (403, 429):
        raise RateLimitError(f"HTTP {r.status_code}")
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    try:
        return r.json()
    except Exception:
        # 차단 시 HTML 안내 페이지가 오는 경우
        raise RateLimitError("JSON 아님(차단 페이지 추정)")


# ── 조회 ─────────────────────────────────────────────────────────────────────

async def fetch_day(client: AsyncSession, cfg: dict, date: str) -> tuple[list[dict], list[str]]:
    """해당 날짜 지점 상영표 중 대상 상영관(돌비) 회차 전부(영화 무관) + 예매 열린 날짜 목록"""
    brch = cfg["brch_no"]
    # firstAt=Y 여야 예매 열린 날짜 목록(movieFormDeList)이 같이 내려온다
    body = {"masterType": "brch", "detailType": "area", "brchNo": brch, "firstAt": "Y",
            "brchNo1": brch, "crtDe": date, "playDe": date}
    mm = (await post_json(client, SCHEDULE_URL, body)).get("megaMap") or {}
    open_dates = [d["playDe"] for d in mm.get("movieFormDeList") or [] if d.get("formAt") == "Y"]
    kw_theater = cfg["theater_keyword"].upper()
    sessions = []
    for x in mm.get("movieFormList") or []:
        theater = html.unescape(x.get("theabExpoNm") or "")
        if kw_theater not in theater.upper():
            continue
        if (x.get("playDe") or date) != date:
            continue
        sessions.append({
            "id": x["playSchdlNo"],
            "date": date,
            "start": x.get("playStartTime") or "",
            "end": x.get("playEndTime") or "",
            "movie": html.unescape(x.get("movieNm") or ""),
            "movie_no": x.get("rpstMovieNo") or x.get("movieNo") or "",
            "kind": html.unescape(x.get("playKindNm") or ""),
            "theater": theater,
            "rest": int(x.get("restSeatCnt") or 0),
            "total": int(x.get("totSeatCnt") or 0),
        })
    sessions.sort(key=lambda s: s["start"])
    return sessions, open_dates


async def fetch_prime_pairs(client: AsyncSession, cfg: dict, schdl_no: str) -> list[str]:
    """좌석배치에서 명당 구역의 '붙어 있는 빈 2석' 목록, 예) ['H12-H13', ...]"""
    d = await post_json(client, SEAT_URL, {"playSchdlNo": schdl_no, "brchNo": cfg["brch_no"]})
    rows = set(cfg["prime_rows"])
    lo, hi = int(cfg["prime_seat_min"]), int(cfg["prime_seat_max"])
    free: dict[tuple[str, int], int] = {}   # (열, 번호) -> colNo
    for s in d.get("seatListSD01") or []:
        row, no = s.get("rowNm"), s.get("seatNo")
        if row not in rows or no is None:
            continue
        no = int(no)
        if not (lo <= no <= hi):
            continue
        if s.get("seatStatCd") != SEAT_AVAILABLE or s.get("seatClassCd") in SEAT_EXCLUDE_CLASS:
            continue
        free[(row, no)] = int(s.get("colNo") or 0)
    pairs = []
    for (row, no), col in sorted(free.items()):
        nxt = free.get((row, no + 1))
        if nxt is not None and nxt == col + 1:   # colNo가 1 넘게 벌어지면 사이에 통로
            pairs.append(f"{row}{no}-{row}{no + 1}")
    return pairs


# ── 감시 대상 판정 ───────────────────────────────────────────────────────────

def is_movie(s: dict, cfg: dict) -> bool:
    return not cfg.get("movie_no") or s["movie_no"] == cfg["movie_no"]


def _in_rule(s: dict, rule: dict | None) -> bool:
    """신규회차 시간대 규칙: 없음/all → 전부, range → start~end (25:30 같은 심야 표기도 문자열 비교로 맞음)"""
    if not rule or rule.get("mode") == "all":
        return True
    return rule.get("start", "00:00") <= s["start"] <= rule.get("end", "99:99")


def is_watched_time(s: dict, cfg: dict) -> bool:
    """취소표 감시 대상: 고른 날짜 + 고른 시간. 시간 '전체' 날짜는 시간대를 정했으면 그 안만."""
    if s["date"] not in cfg["watch_dates"] or not is_movie(s, cfg):
        return False
    times = (cfg.get("watch_times") or {}).get(s["date"]) or []
    if times:
        return s["start"] in times
    return _in_rule(s, (cfg.get("watch_new_sessions") or {}).get(s["date"]))


def is_wanted_new(s: dict, cfg: dict) -> bool:
    """신규회차 알림 대상
    · 시간 '전체' 날짜 → 시간대를 정했으면 그 안, 안 정했으면 전부
    · 시간을 골랐던 날짜 → '새 회차도 감시'에서 정한 시간대에 들 때만 (안 정했으면 알림 없음)"""
    if s["date"] not in cfg["watch_dates"] or not is_movie(s, cfg):
        return False
    times = (cfg.get("watch_times") or {}).get(s["date"]) or []
    rule = (cfg.get("watch_new_sessions") or {}).get(s["date"])
    if times and not rule:
        return False
    return _in_rule(s, rule)


# ── 알림 ─────────────────────────────────────────────────────────────────────

_alert_tasks: set = set()


async def _deliver(title: str, body: str, link: str, urgent: bool) -> None:
    await asyncio.gather(
        notify(f"{title}\n{body}\n{link}", toast_title=title, toast_body=body),
        send_push(title, body, link, urgent),
        return_exceptions=True,
    )


def alert(title: str, body: str, link: str, urgent: bool = False) -> None:
    """토스트(경고음 포함, 수십 초 걸림)와 휴대폰 푸시를 백그라운드로 보낸다 — 감시 루프는 멈추지 않음."""
    task = asyncio.create_task(_deliver(title, body, link, urgent))
    _alert_tasks.add(task)
    task.add_done_callback(_alert_tasks.discard)


# ── 표시 ─────────────────────────────────────────────────────────────────────

def start_dt(s: dict) -> datetime:
    h, m = map(int, (s["start"] or "00:00").split(":"))
    return datetime.strptime(s["date"], "%Y%m%d") + timedelta(hours=h, minutes=m)  # 25:30 → 다음날 01:30


def day_label(date: str) -> str:
    d = datetime.strptime(date, "%Y%m%d")
    return f"{d.month}/{d.day}({DOW[d.weekday()]})"


def label(s: dict) -> str:
    return f"{day_label(s['date'])} {s['start']}"


def fmt_pairs(pairs: list[str], limit: int = 8) -> str:
    more = f" 외 {len(pairs) - limit}쌍" if len(pairs) > limit else ""
    return ", ".join(pairs[:limit]) + more


def describe_watch(cfg: dict) -> list[str]:
    lines = []
    for d in cfg["watch_dates"]:
        times = (cfg.get("watch_times") or {}).get(d) or []
        rule = (cfg.get("watch_new_sessions") or {}).get(d)
        rng = None if not rule else ("전체" if rule.get("mode") == "all" else f"{rule['start']}~{rule['end']}")
        if times:
            line = f"{d} {day_label(d)}: {', '.join(times)}" + (f"  (+신규회차: {rng})" if rng else "")
        else:
            line = f"{d} {day_label(d)}: " + (f"{rng} 시간대 (신규회차·취소표)" if rng and rng != "전체" else "전체")
        lines.append(line)
    return lines


# ── 대화형 설정 (alarm.py interactive_setup 과 같은 흐름) ─────────────────────

def parse_time_range(raw: str) -> dict | None:
    """'17:00-22:00', '17-22', '9:30~23' → {"mode":"range","start":"17:00","end":"22:00"}, 'all' → {"mode":"all"}"""
    raw = raw.strip().lower().replace(" ", "").replace("~", "-")
    if raw in ("all", "전체"):
        return {"mode": "all"}
    mt = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?-(\d{1,2})(?::(\d{2}))?", raw)
    if not mt:
        return None
    start = f"{int(mt.group(1)):02d}:{mt.group(2) or '00'}"
    end = f"{int(mt.group(3)):02d}:{mt.group(4) or '00'}"
    if start > end:
        return None
    return {"mode": "range", "start": start, "end": end}


def ask_time_range(date: str, prompt: str, allow_none: bool = False) -> dict | None:
    """시간대 입력. Enter → allow_none 이면 None(안 함), 아니면 전체."""
    while True:
        raw = input(f"  [{date}] {prompt}: ").strip()
        if not raw:
            return None if allow_none else {"mode": "all"}
        rule = parse_time_range(raw)
        if rule:
            return rule
        print("  형식 예: 17:00-22:00, 17-22, all (심야는 25:30 처럼 24 넘는 시각으로)")


def edit_time_ranges(cfg: dict) -> dict:
    """저장된 설정은 그대로 두고 날짜별 신규회차 시간대만 다시 정한다."""
    watch_new = dict(cfg.get("watch_new_sessions") or {})
    print("\n  날짜별 신규회차 알림 시간대 (Enter = 지금 값 유지, '-' = 지우기)")
    for d in cfg["watch_dates"]:
        times = (cfg.get("watch_times") or {}).get(d) or []
        cur = watch_new.get(d)
        cur_txt = ("없음" if times else "전체") if not cur else ("전체" if cur.get("mode") == "all" else f"{cur['start']}-{cur['end']}")
        what = f"고른 시간 {', '.join(times)} 외 새 회차" if times else "새 회차·취소표 감시 시간대"
        while True:
            raw = input(f"  [{d} {day_label(d)}] {what} (현재: {cur_txt}): ").strip()
            if not raw:
                break
            if raw == "-":
                watch_new.pop(d, None)
                break
            rule = parse_time_range(raw)
            if rule:
                watch_new[d] = rule
                break
            print("  형식 예: 17:00-22:00, 17-22, all, - (지우기)")
    cfg["watch_new_sessions"] = watch_new
    save_config(cfg)
    print("\n  변경 후 설정:")
    for line in describe_watch(cfg):
        print("    " + line)
    return cfg


async def interactive_setup(client: AsyncSession, cfg: dict) -> dict:
    brch = cfg["brch_name"]
    print("\n" + "=" * 60)
    print(f"  메가박스 {brch} 돌비 취소표/신규회차 알리미")
    print("=" * 60)

    if CONFIG_FILE.exists() and cfg.get("watch_dates"):
        print(f"\n  저장된 설정: {cfg.get('movie_name') or '전체 영화'}")
        for line in describe_watch(cfg):
            print("    " + line)
        ans = input("\n  이 설정 그대로 시작할까요? (Y / n: 처음부터 / t: 신규회차 시간대만 변경): ").strip().lower()
        if ans in ("", "y", "yes"):
            return cfg
        if ans == "t":
            return edit_time_ranges(cfg)

    # ── [1] 날짜 ──
    today = datetime.now().strftime("%Y%m%d")
    print(f"\n  예매 열린 날짜 조회 중...", flush=True)
    today_sessions, open_dates = await fetch_day(client, cfg, today)
    print("\n[ 1 ] 날짜 선택")
    for i, d in enumerate(open_dates, 1):
        print(f"  [{i}] {d} {day_label(d)}")
    print("  번호 또는 YYYYMMDD(아직 안 열린 날짜도 가능), 쉼표로 구분")
    saved = ",".join(cfg.get("watch_dates") or [])
    while True:
        raw = _input("  날짜", saved)
        dates: list[str] = []
        for tok in (t.strip() for t in raw.split(",")):
            if re.fullmatch(r"\d{8}", tok):
                d = tok
            elif tok.isdigit() and 1 <= int(tok) <= len(open_dates):
                d = open_dates[int(tok) - 1]
            else:
                continue
            if d not in dates:
                dates.append(d)
        if dates:
            break
        print("  날짜 번호나 YYYYMMDD 형식으로 입력해주세요.")
    dates.sort()

    # 고른 날짜들의 돌비 회차 (영화 고르기·시간 고르기에 같이 쓴다)
    by_date: dict[str, list[dict]] = {}
    for d in dates:
        if d == today:
            by_date[d] = today_sessions
        elif d in open_dates:
            print(f"  [{d}] 상영 목록 조회 중...", flush=True)
            by_date[d] = (await fetch_day(client, cfg, d))[0]
        else:
            by_date[d] = []

    # ── [2] 영화 ──
    movies: dict[str, dict] = {}
    for d in dates:
        for s in by_date[d]:
            m = movies.setdefault(s["movie_no"], {"no": s["movie_no"], "name": s["movie"], "count": 0})
            m["count"] += 1
    movie_list = sorted(movies.values(), key=lambda m: -m["count"])
    print(f"\n[ 2 ] 돌비 영화 목록 (고른 날짜 기준)")
    if movie_list:
        for i, m in enumerate(movie_list, 1):
            print(f"  [{i}] {m['name']}  — {m['count']}회차")
    else:
        print("  고른 날짜에 아직 돌비 회차가 없습니다 (신규 오픈만 감시)")
    print("  [0] 전체 영화")
    saved_idx = next((str(i) for i, m in enumerate(movie_list, 1) if m["no"] == cfg.get("movie_no")), "")
    while True:
        raw = _input("  영화 번호 선택", saved_idx or ("0" if not movie_list else ""))
        if raw.isdigit() and 0 <= int(raw) <= len(movie_list):
            break
        print("  올바른 번호를 입력하세요.")
    if raw == "0":
        cfg["movie_no"], cfg["movie_name"] = "", ""
    else:
        m = movie_list[int(raw) - 1]
        cfg["movie_no"], cfg["movie_name"] = m["no"], m["name"]

    # ── [3] 날짜별 시간 ──
    watch_times: dict[str, list] = {}
    watch_new: dict[str, dict] = {}

    def ask_new_rule(date: str, prompt: str) -> None:
        rule = ask_time_range(date, prompt + " (범위: 17:00-22:00 / 전체: all / 안 함: Enter)", allow_none=True)
        if rule:
            watch_new[date] = rule

    print(f"\n[ 3 ] {cfg['movie_name'] or '전체 영화'} — 날짜별 상영 시간 선택")
    for d in dates:
        sess = [s for s in by_date[d] if is_movie(s, cfg)]
        if not sess:
            print(f"\n  [{d} {day_label(d)}] 아직 회차 없음 → 새로 열리는 회차 알림")
            watch_times[d] = []
            rule = ask_time_range(d, "알림 받을 시간대 (범위: 17:00-22:00 / 전체: Enter)")
            if rule and rule.get("mode") == "range":
                watch_new[d] = rule
            continue
        print(f"\n  [{d} {day_label(d)}] 상영 시간:")
        for i, s in enumerate(sess, 1):
            movie = "" if cfg["movie_no"] else f"  {s['movie']}"
            print(f"    [{i}] {s['start']}~{s['end']}{movie}  (잔여 {s['rest']}석 / 총 {s['total']}석)")
        print("    [전체] 모든 시간 감시")
        raw_t = input(f"\n  [{d}] 시간 선택 (번호, 쉼표로 구분 / 전체면 Enter): ").strip()
        picked: list[str] = []
        for t in raw_t.split(","):
            t = t.strip()
            if t.isdigit() and 1 <= int(t) <= len(sess) and sess[int(t) - 1]["start"] not in picked:
                picked.append(sess[int(t) - 1]["start"])
        watch_times[d] = picked
        if picked:
            ask_new_rule(d, "위 시간 외에 새로 열리는 회차도 감시할까요?")
        else:
            rule = ask_time_range(d, "전체 중 감시할 시간대 (범위: 17:00-22:00 / 전체: Enter)")
            if rule and rule.get("mode") == "range":
                watch_new[d] = rule

    cfg["watch_dates"] = dates
    cfg["watch_times"] = watch_times
    cfg["watch_new_sessions"] = watch_new

    # ── [4] 명당 ──
    rows_disp = ",".join(cfg["prime_rows"])
    print("\n[ 4 ] 명당 좌석 조건 (연속 2석)")
    print(f"  현재: {rows_disp}열  {cfg['prime_seat_min']}~{cfg['prime_seat_max']}번")
    if input("  변경하려면 [c], 그대로면 Enter: ").strip().lower() == "c":
        rows_str = _input("  감시할 열 (예: F,G,H,I,J)", rows_disp)
        cfg["prime_rows"] = [r.strip().upper() for r in rows_str.split(",") if r.strip()]
        cfg["prime_seat_min"] = int(_input("  시작 번호", str(cfg["prime_seat_min"])))
        cfg["prime_seat_max"] = int(_input("  끝 번호", str(cfg["prime_seat_max"])))

    save_config(cfg)
    print(f"\n  설정 저장 완료 ({CONFIG_FILE.name})")
    return cfg


# ── 메인 ─────────────────────────────────────────────────────────────────────

async def main() -> None:
    global _request_gap
    cfg = load_config()
    _request_gap = float(cfg["request_gap"])
    link = BOOKING_LINK.format(brch=cfg["brch_no"])
    brch = cfg["brch_name"]

    known: dict[str, dict] = {}          # 회차id -> 마지막 상태 (고른 날짜의 돌비 회차 전부 = 신규 판정 기준선)
    watched: set[str] = set()            # 취소표 감시 회차id
    pairs_state: dict[str, set] = {}     # 회차id -> 지금 비어있는 명당 쌍
    seat_checked: dict[str, float] = {}  # 회차id -> 마지막 좌석배치 조회 시각

    async with AsyncSession(impersonate=_IMPERSONATE) as client:
        cfg = await interactive_setup(client, cfg)

        print("\n" + "=" * 60)
        print(f"  메가박스 {brch} ({cfg['brch_no']}) — '{cfg['theater_keyword']}' 상영관")
        print(f"  영화    : {cfg['movie_name'] or '전체'}")
        for line in describe_watch(cfg):
            print(f"  날짜    : {line}")
        print(f"  명당    : {','.join(cfg['prime_rows'])}열 {cfg['prime_seat_min']}~{cfg['prime_seat_max']}번 연속 2석")
        print(f"  요청 간격: {_request_gap}초 이상 / 예매·결제는 하지 않음(알림만)")
        print("=" * 60)

        # ── 시작: 기준선 + 현황 알림 ──
        print("\n  [초기화] 회차 기준선 기록 + 명당 현황 확인 중...", flush=True)
        summary = []
        now = datetime.now()
        for date in cfg["watch_dates"]:
            sessions = (await fetch_day(client, cfg, date))[0]
            for s in sessions:
                known[s["id"]] = s
                if start_dt(s) <= now or not is_watched_time(s, cfg):
                    continue
                watched.add(s["id"])
                pairs = await fetch_prime_pairs(client, cfg, s["id"])
                pairs_state[s["id"]] = set(pairs)
                seat_checked[s["id"]] = time.monotonic()
                movie = "" if cfg["movie_no"] else f" {s['movie']}"
                line = f"{label(s)}{movie} 잔여 {s['rest']}/{s['total']} · 명당 {len(pairs)}쌍"
                print("  " + line + (f"  ({fmt_pairs(pairs, 4)})" if pairs else ""))
                summary.append(line)
        if not summary:
            summary.append("취소표 감시 회차 없음 — 신규 오픈만 감시")
        body = "\n".join(summary[:8]) + (f"\n… 외 {len(summary) - 8}회차" if len(summary) > 8 else "")
        print(f"  휴대폰 푸시: {', '.join(enabled_channels()) or '설정 없음 (.env — push_notify.py 설명 참고)'}")
        alert(f"🎬 {brch} 돌비 감시 시작 — {cfg['movie_name'] or '전체 영화'}", body, link)

        # ── 감시 루프 ──
        rnd = 0
        streak = 0
        blocked_since = None
        last_beat = time.monotonic()
        print(f"\n  감시 시작 — 1분마다 상태 한 줄, 잔여석 변화·명당·신규회차는 즉시 출력 (종료: Ctrl+C)\n", flush=True)
        while True:
            rnd += 1
            try:
                now = datetime.now()
                dates = [d for d in cfg["watch_dates"] if d >= (now - timedelta(hours=6)).strftime("%Y%m%d")]
                if not dates:
                    print("감시 날짜가 모두 지났습니다. 종료합니다.")
                    return
                for date in dates:
                    sessions = (await fetch_day(client, cfg, date))[0]
                    for s in sessions:
                        if start_dt(s) <= now:
                            continue
                        prev = known.get(s["id"])
                        known[s["id"]] = s

                        if prev is None:
                            if not is_wanted_new(s, cfg):
                                continue
                            watched.add(s["id"])
                            pairs = await fetch_prime_pairs(client, cfg, s["id"])
                            pairs_state[s["id"]] = set(pairs)
                            seat_checked[s["id"]] = time.monotonic()
                            title = f"🆕 {brch} 돌비 회차 오픈"
                            body = (f"{label(s)}~{s['end']} {s['movie']}\n잔여 {s['rest']}/{s['total']}석"
                                    + (f"\n명당: {fmt_pairs(pairs, 6)}" if pairs else "\n명당 연속 2석 없음"))
                            print(f"[{now:%H:%M:%S}] {title} | " + body.replace("\n", " | "), flush=True)
                            log_event("신규회차", f"{label(s)} {s['movie']} 잔여 {s['rest']}/{s['total']} 명당 {len(pairs)}쌍")
                            alert(title, body, seat_link(s, cfg), urgent=True)
                            continue

                        if s["id"] not in watched:
                            continue
                        # 잔여석이 늘었거나(취소 발생) 일정 시간이 지났을 때만 좌석배치 조회
                        stale = time.monotonic() - seat_checked.get(s["id"], 0) >= cfg["seat_recheck"]
                        if s["rest"] <= prev["rest"] and not stale:
                            continue
                        pairs = await fetch_prime_pairs(client, cfg, s["id"])
                        seat_checked[s["id"]] = time.monotonic()
                        old = pairs_state.get(s["id"], set())
                        new = [p for p in pairs if p not in old]
                        pairs_state[s["id"]] = set(pairs)
                        if s["rest"] != prev["rest"]:
                            print(f"[{now:%H:%M:%S}] {label(s)} 잔여 {prev['rest']}→{s['rest']} 명당 {len(pairs)}쌍", flush=True)
                        if new:
                            title = f"🚨 명당 연속 2석 오픈! — {brch}"
                            body = f"{label(s)} {s['movie']}\n좌석: {fmt_pairs(pairs, 6)}"
                            print(f"[{now:%H:%M:%S}] {title} | " + body.replace("\n", " | "), flush=True)
                            log_event("명당오픈", f"{label(s)} {s['movie']} 새로 빈 쌍 {', '.join(new)} / 현재 {len(pairs)}쌍")
                            alert(title, body, seat_link(s, cfg), urgent=True)
                if blocked_since is not None:
                    mins = (time.monotonic() - blocked_since) / 60
                    alert("✅ 메가박스 감시 재개",
                          f"요청 제한이 풀렸습니다 ({mins:.0f}분 만). 요청 간격 {_request_gap:.1f}초", link)
                    blocked_since = None
                streak = 0
                # 변화가 없어도 살아있는지 보이도록 1분마다 상태 한 줄
                if time.monotonic() - last_beat >= 60:
                    last_beat = time.monotonic()
                    alive = sum(1 for i in watched if i in known and start_dt(known[i]) > datetime.now())
                    print(f"[{datetime.now():%H:%M:%S}] 감시 중 — 라운드 {rnd}, 날짜 {len(dates)}개 확인, "
                          f"취소표 감시 {alive}회차, 변화 없음이면 조용함", flush=True)
            except RateLimitError as e:
                wait = RATE_LIMIT_BACKOFF[min(streak, len(RATE_LIMIT_BACKOFF) - 1)]
                streak += 1
                _request_gap = min(_request_gap * 1.5, 6.0)
                print(f"[{datetime.now():%H:%M:%S}] 요청 제한 감지({e}) → {wait // 60}분 대기, 요청 간격 {_request_gap:.1f}초", flush=True)
                log_event("요청제한", f"{e} → {wait}초 대기")
                if blocked_since is None:
                    blocked_since = time.monotonic()
                    alert("⚠️ 메가박스 요청 제한",
                          f"감시를 {wait // 60}분 멈췄다가 다시 시작합니다. 그동안 알림이 오지 않습니다.", link)
                await asyncio.sleep(wait)
            except Exception as e:
                print(f"[{datetime.now():%H:%M:%S}] 조회 오류: {type(e).__name__}: {e} → 10초 후 재시도", flush=True)
                await asyncio.sleep(10)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n종료")
