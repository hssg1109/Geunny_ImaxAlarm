"""
CGV IMAX 2연석 자동예매 공용 모듈 (browser_booking.py가 사용)

- 좌석 조회/2연석 찾기, 스케줄 상세 조회 (curl_cffi, 토큰 불필요)
- 결제 페이로드 빌더 (payment_template.json 기반)
- 엔드포인트/상수

좌석선점·결제 같은 쓰기 요청은 curl_cffi로 보내면 Cloudflare가 401로 막기 때문에,
실제 전송은 browser_booking.py가 로그인된 Playwright 브라우저 안에서 한다.

[페이로드 구조]
insertIssSalProcTempInfo/updateIssSalProcTempInfo/salCreateSal은 필드가 매우 많고(고객 프로필이
클라이언트 JS에서 AES로 암호화되어 들어감) 알고리즘을 모르므로, capture_booking_flow.py로 캡처한
*실제 성공한* 요청 바디를 payment_template.json(gitignore됨)에 저장해두고, 이번 구매에서 달라지는
필드(좌석/세션/영화/금액/관람권번호/paymNo 등)만 골라서 덮어쓰는 방식으로 만든다.
암호화된 고객정보(cust/cjOneUser)·카드 placeholder 등은 같은 계정이면 값이 그대로 재사용 가능하므로
템플릿 값을 그대로 둔다.

[2연석 관련 확인된 사실 — 2석 실결제 캡처로 검증]
- searchMovAtktSeatPrcList 응답의 data는 좌석별 가격 리스트: [{seatLocNo, salAmt, ...}, ...]
- seatTempPrmp는 seatPrmpDataList에 좌석 여러 개를 한 번에 넣을 수 있고, 응답 movAtktNo 하나를
  모든 좌석이 공유한다 (좌석별로 따로 나오지 않음).
- 관람권(giftc)은 좌석 1개당 1장 필요.
- updateIssSalProcTempInfo/salCreateSal의 mov.discountDatas / sellProductsList[].discountDatas는
  좌석 개수만큼 항목이 생기고, 각 항목이 서로 다른 giftcNo 하나씩을 참조한다.
- 현금영수증(cashrtList)은 좌석별이 아니라 구매 전체 합산 금액으로 딱 1건만 생성된다.

[중요한 안전장치]
- 관람권으로 결제금액이 "완전히" 커버되지 않으면 확정하지 않고 즉시 중단한다.
- DRY_RUN=true(기본값)면 좌석선점 직후 바로 취소하고 관람권/결제 단계는 건드리지 않는다.
- 지정된 2연석 중 하나라도 그 사이에 다른 사람이 채갔으면, 그 쌍은 포기하고
  같은 조건의 다른 2연석을 다시 찾는다 (낱개 좌석으로는 절대 진행하지 않음).
"""

import copy
import json
import os
from datetime import datetime
from pathlib import Path

from curl_cffi.requests import AsyncSession
from dotenv import load_dotenv

from alarm import API_HEADERS, CGV_API_BASE, SEAT_PATH, fetch_schedule, find_seat_pairs, rank_seat_pairs

load_dotenv()

CUST_NO      = os.getenv("CUST_NO", "")
# 사용할 영화관람권(기프트카드) 번호들, 쉼표 구분. 2연석이면 정확히 2개 필요.
GIFTC_NOS    = [x.strip() for x in os.getenv("GIFTC_NOS", "").split(",") if x.strip()]
DRY_RUN      = os.getenv("DRY_RUN", "true").lower() != "false"

_IMPERSONATE = "chrome146"

SITE_BASE  = "https://cgv.co.kr"

PRMP_PATH            = "/api/v1/content/seatTemp/seatTempPrmp"
PRMP_CNCL_PATH       = "/api/v1/content/seatTemp/seatTempPrmpCncl"
PRC_LIST_PATH        = "/api/v1/booking/searchMovAtktSeatPrcList"
GET_PAY_ID_PATH      = "/api/v1/payment/pay/commonGetPayId"
INSERT_TEMP_PATH     = "/api/v1/payment/mpy/proc/insertIssSalProcTempInfo"
UPDATE_TEMP_PATH     = "/api/v1/payment/mpy/proc/updateIssSalProcTempInfo"
GIFTC_FILTER_LIST_PATH = "/api/v1/payment/cif/searchUsepbGiftcFilterList"
GIFTC_RETRN_BSS_PATH   = "/api/v1/store/prd/searchPrdGiftcRetrnBss"
VALIDATE_GIFTC_PATH  = "/api/v1/payment/cif/validateGiftcRetrn"
CREATE_SAL_PATH      = "/api/v1/payment/iss/salCreateSal"

CO_CD         = "A420"
SITE_NO       = "0013"
BZPLC_NO      = "0013001"
RTCTL_SCOP_CD = "08"
SITE_NM_SHORT = "용산아이파크몰"

TEMPLATE_FILE = Path(__file__).parent / "payment_template.json"

# referer는 호출 단계별로 다르게 검증되는 것으로 확인됨(2연석 캡처에서 401로 실측):
# 좌석선택 단계(좌석조회/가격조회/좌석선점/선점취소)는 REFERER_SEAT_SELECT 페이지에서 보내야 하고,
# REFERER_PAYMENT("/mpy/main")에서 보내면 seatTempPrmp가 401을 반환한다.
REFERER_SEAT_SELECT = "https://cgv.co.kr/cnm/selectVisitorCnt"
REFERER_PAYMENT     = "https://cgv.co.kr/mpy/main"

_template_cache: dict | None = None


class BookingError(Exception):
    pass


def _load_template() -> dict:
    global _template_cache
    if _template_cache is None:
        if not TEMPLATE_FILE.exists():
            raise BookingError(
                f"{TEMPLATE_FILE.name} 없음 — capture_booking_flow.py로 실제 결제 흐름을 "
                f"먼저 캡처한 뒤, 캡처 로그에서 요청 바디를 추출해 저장해두세요."
            )
        _template_cache = json.loads(TEMPLATE_FILE.read_text(encoding="utf-8"))
    return _template_cache


def _check_ok(resp, label: str) -> dict:
    if resp.status_code != 200:
        raise BookingError(f"{label} HTTP {resp.status_code}: {resp.text[:500]}")
    try:
        body = resp.json()
    except Exception as e:
        raise BookingError(f"{label} 응답 JSON 파싱 실패: {e} / {resp.text[:500]}")
    if isinstance(body, dict) and body.get("statusCode") not in (0, None):
        raise BookingError(f"{label} API 오류: {body.get('statusMessage')}")
    return body


# ── 좌석 조회 ────────────────────────────────────────────────────────────────

async def find_seat_pair(
    client: AsyncSession, date: str, scns_no: str, scn_sseq: str, cfg: dict,
    target_pair: tuple[str, int, int] | None = None,
    row_priority: list[str] | None = None,
    center_seats: list[int] | None = None,
) -> list[dict] | None:
    """
    searchIfSeatData에서 명당 조건에 맞는 2연석(같은 열, 연속 좌석번호)을 찾는다.
    target_pair=(row, a, b)가 주어지면 그 쌍이 아직 살아있는지 먼저 확인하고,
    없어졌으면(다른 사람이 채감) 같은 조건의 다른 2연석을 새로 찾는다.
    row_priority가 주어지면(신규 회차 케이스) 대체 탐색도 이 우선순위 순서를 따른다 —
    없으면 기존처럼 find_seat_pairs()의 기본 순서(열 알파벳순 → 번호순)를 그대로 쓴다.
    """
    params = {
        "coCd": CO_CD, "siteNo": SITE_NO, "scnYmd": date,
        "scnsNo": scns_no, "scnSseq": scn_sseq,
        "seatAreaNo": "001", "cusgdCd": "01",
    }
    if CUST_NO:
        params["custNo"] = CUST_NO

    resp = await client.get(CGV_API_BASE + SEAT_PATH, params=params, headers=API_HEADERS, timeout=15)
    body = _check_ok(resp, "좌석조회")
    items = (body.get("data") or {}).get("items") or []
    if not items:
        return None

    prime_rows = set(cfg.get("prime_rows") or [])
    seat_min   = cfg.get("prime_seat_min", 17)
    seat_max   = cfg.get("prime_seat_max", 28)

    seats_by_key: dict[tuple[str, int], dict] = {}
    for s in items[0].get("seats", []):
        if s.get("seatSaleYn") != "Y":
            continue
        row = s.get("seatRowNm", "")
        try:
            no = int(s.get("seatNo", ""))
        except (TypeError, ValueError):
            continue
        if row in prime_rows and seat_min <= no <= seat_max:
            seats_by_key[(row, no)] = s

    def pair_from(row: str, a: int, b: int) -> list[dict] | None:
        s1, s2 = seats_by_key.get((row, a)), seats_by_key.get((row, b))
        return [s1, s2] if s1 and s2 else None

    if target_pair:
        found = pair_from(*target_pair)
        if found:
            return found
        print(f"[자동예매] 지정된 2연석 {target_pair}이 이미 사라짐 — 다른 2연석 재탐색", flush=True)

    candidates = find_seat_pairs(set(seats_by_key.keys()))
    if row_priority:
        candidates = rank_seat_pairs(candidates, row_priority, center_seats or [])
    for row, a, b in candidates:
        found = pair_from(row, a, b)
        if found:
            return found
    return None


# ── 스케줄 상세 조회 (prodNo/movfNo 등 결제 페이로드에 필요한 필드) ────────────

async def fetch_schedule_detail(client: AsyncSession, date: str, scns_no: str, scn_sseq: str, cfg: dict) -> dict:
    resp = await fetch_schedule(client, date, cfg)
    body = _check_ok(resp, "스케줄상세")
    data = body.get("data") or []
    for d in data:
        if d.get("scnsNo") == scns_no and str(d.get("scnSseq")) == str(scn_sseq):
            return d
    raise BookingError(f"스케줄 상세 정보를 찾지 못함 (scnsNo={scns_no}, scnSseq={scn_sseq})")


# ── 결제 페이로드 빌더 ───────────────────────────────────────────────────────

def _build_ticket_products(sched: dict, seat: dict, mov_atkt_no: str, sal_amt: int) -> dict:
    return {
        "scnYmd": sched["scnYmd"], "scnTm": sched["scnsrtTm"], "siteNo": SITE_NO,
        "scnsNo": sched["scnsNo"], "scnsNm": sched.get("scnsNm") or sched.get("expoScnsNm") or "",
        "scnSseq": sched["scnSseq"], "seatLocNo": seat.get("seatLocNo", ""),
        "szoneCd": seat.get("szoneNo", ""), "szoneNm": seat.get("szoneNm", ""),
        "szoneNo": seat.get("szoneNo", ""), "stkndCd": seat.get("stkndCd", "01"),
        "stkndNm": seat.get("stkndNm", ""), "seatAreaNo": seat.get("seatAreaNo", "001"),
        "szoneKindCd": seat.get("szoneKindCd", "01"), "szoneKindNm": seat.get("szoneKindNm", ""),
        "seatSalfrmCd": seat.get("seatSalfrmCd", "01"), "siteGradCd": sched.get("siteGradCd", "01"),
        "tcscnsGradCd": sched.get("tcscnsGradCd", ""), "videoAddexpCd": sched.get("videoAddexpCd"),
        "prodBnduCd": "01", "prodBnduNm": "일반", "scnsrtTm": sched["scnsrtTm"],
        "scnendTm": sched.get("scnendTm", ""), "movNo": sched["movNo"],
        "movNm": sched.get("prodNm") or sched.get("expoProdNm") or sched.get("movNm", ""),
        "movTirCd": sched.get("movTirCd", "01"), "movfNo": sched.get("movfNo", ""),
        "movkndCd": sched.get("movkndCd", ""), "rlsYmd": sched.get("rlsYmd") or sched.get("scnYmd", ""),
        "rtctlScopCd": sched.get("rtctlScopCd", RTCTL_SCOP_CD), "salsTznCd": sched.get("salsTznCd", ""),
        "sascnsGradCd": sched.get("sascnsGradCd", "01"), "rtktAmt": sal_amt,
        "sbordNo": seat.get("sbordNo", "001"), "seatNo": seat["seatNo"], "seatRowNm": seat["seatRowNm"],
        "movAtktNo": mov_atkt_no, "salAmt": sal_amt, "scnAmt": sal_amt, "tcsvcAmt": 0, "sasvcAmt": 0,
        "smtScnRepYn": None, "smtScnNo": None, "smtScnYn": None, "hrzoneCd": sched.get("salsTznCd", ""),
        "speclIndctTypCd": sched.get("speclIndctTypCd", "01"), "vatincYn": "Y",
        "prcrulDivCd": sched.get("prcrulDivCd", "01"), "itgrScnsGradCd": sched.get("scnsGradCd", ""),
        "movEtcAttrCd": sched.get("movEtcAttrCd"),
    }


def _build_sell_product(sched: dict, seat: dict, mov_atkt_no: str, sal_amt: int) -> dict:
    return {
        "bzplcTypCd": "01", "dblfrNo": None, "dblfrYn": None, "cxprdYn": "N",
        "prodImg": sched.get("prodImg"), "dblfrProducts": None, "dcAmt": 0, "giftYn": "N",
        "movAtktNo": mov_atkt_no, "parntGrpProdNo": None, "prcrulDivCd": sched.get("prcrulDivCd", "01"),
        "prdcmpTypCd": sched.get("prdcmpTypCd", "01"), "prddtlTypCd": sched.get("prddtlTypCd", "0101"),
        "prdtypCd": sched.get("prdtypCd", "01"),
        "prodNm": sched.get("prodNm") or sched.get("expoProdNm") or "",
        "prodNo": sched["prodNo"], "prodPrc": sal_amt, "salAmt": sal_amt, "salQty": 1,
        "selBzplcNo": BZPLC_NO, "selSiteNo": SITE_NO, "selStoNo": f"{SITE_NO}021",
        "ticketProducts": _build_ticket_products(sched, seat, mov_atkt_no, sal_amt),
        "generalProducts": None, "cmpProductsList": None,
        "speclIndctTypCd": sched.get("speclIndctTypCd", "01"), "vatincYn": "Y",
        "hotdlNo": None, "hotdlTypCd": sched.get("hotdlTypCd", "02"),
    }


def _build_giftc_discount(giftc_no: str, cust_no: str, cust_orgnl_no: str, amt: int, cash_receipt_cos_amt: int) -> dict:
    return {
        "dcTyp": "0", "dcDtlTyp": "cgvGft", "dcPrty": 4, "dcPaymdCd": "movieMoney", "paykndCd": "1058",
        "dcNo": None, "giftcNo": giftc_no, "dctgtNo": giftc_no, "dcCustNo": cust_no, "useCustNo": cust_no,
        "dcAmt": amt, "giftcUseAmt": amt, "custOrgnlNo": cust_orgnl_no, "fardivCd": "03",
        "dcRate": None, "dcVal": None, "cpnCrtfNo": None, "cashrtIssdYn": None,
        "cashReceiptCosAmt": cash_receipt_cos_amt,
    }


def _cash_receipt_cos_amt(sal_amt: int) -> int:
    """추정치(좌석 1매당 예매수수료 2000원 제외) — 2건의 실캡처로 확인된 값(21000→19000)."""
    return max(sal_amt - 2000, 0)


def _fill_mov_common(cont: dict, sched: dict, sum_sal_amt: int, first_seat: dict) -> None:
    cont["mov"]["prodNo"] = sched["prodNo"]
    cont["mov"]["movNo"] = sched["movNo"]
    cont["mov"]["movNm"] = sched.get("prodNm") or sched.get("expoProdNm") or sched.get("movNm", "")
    cont["mov"]["orgMovNm"] = sched.get("movNm", "")
    cont["mov"]["scnYmd"] = sched["scnYmd"]
    cont["mov"]["scnTm"] = f"{sched['scnsrtTm']}~{sched.get('scnendTm', '')}"
    cont["mov"]["scnsNo"] = sched["scnsNo"]
    cont["mov"]["scnSseq"] = sched["scnSseq"]
    cont["mov"]["szoneKindCd"] = first_seat.get("szoneKindCd", "01")
    cont["mov"]["stkndCd"] = first_seat.get("stkndCd", "01")
    cont["mov"]["custNo"] = CUST_NO
    cont["mov"]["sumSalAmt"] = sum_sal_amt
    cont["mov"]["siteNo"] = SITE_NO
