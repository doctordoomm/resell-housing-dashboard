#!/usr/bin/env python3
"""청약홈(한국부동산원)에서 청약 공고를 수집해 data.json의 housing 항목을 갱신한다.

접수 자격 필터 (2026-11-30 추가)
- 대시보드는 "경기도(하남시) 거주 무주택자"가 실제로 접수할 수 있는 공고만 보여준다.
- 거주 요건은 공고문 PDF의 청약자격 문구를 읽어 판정한다.
    전국 거주 / 수도권(서울·경기·인천) 거주 / 경기도 거주  → 접수 가능
    서울특별시 거주자 한정, 특정 시(예: 화성시) 거주자 한정  → 제외
    판정 불가(공고문 첨부 없음 등) → 넣지 않고 로그만 남긴다.
- 판정이 불가능한 공고는 ELIGIBILITY_OVERRIDES 에 직접 적어 넣는다.

그 밖의 동작
- 표준 라이브러리만으로 동작한다. PDF 텍스트 추출은 pypdf 가 있으면 사용하고,
  없으면 pdftotext, 둘 다 없으면 그 공고는 판정 불가로 건너뛴다.
- 접수 마감일이 지난 공고(마감일 < 오늘, 또는 오늘 마감인데 17:30 경과)는 넣지 않는다.
- 수집 실패(차단·구조 변경) 시 data.json을 건드리지 않고 종료코드 0으로 끝난다.
- resell / realEstate 항목은 그대로 보존하고, housing만 다시 쓴다.
"""

import json
import os
import re
import sys
import html
import time
import shutil
import tempfile
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime, time as dtime, timedelta, timezone

BASE = "https://www.applyhome.co.kr"
LIST_REMNDR = BASE + "/ai/aia/selectAPTRemndrLttotPblancListView.do"  # 무순위·임의공급·불법행위 재공급
LIST_SALE = BASE + "/ai/aia/selectAPTLttotPblancListView.do"          # 분양주택(민영/국민)
DETAIL_REMNDR = BASE + "/ai/aia/selectAPTRemndrLttotPblancDetailView.do"
DETAIL_SALE = BASE + "/ai/aia/selectAPTLttotPblancDetail.do"

SIDOS = ["서울", "경기"]
WINDOW_DAYS = 10          # 접수 시작이 오늘부터 10일 안에 걸치는 공고만
MAX_ITEMS = 14
MAX_PDF_BYTES = 20 * 1024 * 1024

TARGET_LABEL = "경기도(하남) 무주택자 접수 가능"
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stock_meta  # noqa: E402  (data.json 쓰기: charts 압축 유지)

# 청약통장을 쓰지 않는 공급 유형
NO_ACCOUNT_KINDS = {"무순위 사후접수", "임의공급", "불법행위 재공급"}

# 공고문 첨부가 없거나 자동 판정이 어려운 건은 여기서 직접 지정한다.
#   eligible: True(경기도 하남 무주택자 접수 가능) / False(불가)
ELIGIBILITY_OVERRIDES = {
    # LH 청약플러스 공고(공고문 첨부 없음). 공고일 현재 수도권 거주 무주택세대구성원 대상.
    "2026000611": {"eligible": True, "note": "수도권 거주 무주택세대구성원 · 화성시 거주자 우선"},
}

# 시세차익 판단이 끝난 건은 별표와 문구를 여기서 고정한다. (pbno -> {star, margin})
STAR_ITEMS = {
    "2026000575": {"star": True, "margin": "★ 안전마진 약 1억 원 내외 (분양가상한제 · 주변 시세 대비)"},
    "2026940266": {"star": False, "margin": "계산상 +2.3~4.0억 (단, 실거래 6.5억 · 모텔블록 주의)"},
    "2026910312": {"star": False, "margin": "시세차익 없음 (주변 8.5~9.1억 대비 약 -7.4~8.6억)"},
    "2026910313": {"star": False, "margin": "시세차익 없음 (주변 8.5~9.1억 대비 약 -7.4~8.6억)"},
    "2026910308": {"star": False, "margin": "시세차익 없음 (주변 4.4~4.9억 대비 시세 수준~-0.4억)"},
    "2026000612": {"star": False, "margin": "시세차익 미미 (처인구 신축 실거래 5.0~5.6억과 비슷)"},
    "2026000611": {"star": False, "margin": "소폭 차익 약 +4,500~5,100만 (72㎡ 기준 · 84㎡ 시세 수준)"},
    "2026000619": {"star": False, "margin": "시세차익 없음 (확장비 포함 시 주변 대비 -3,000만~-7,600만)"},
    "2026000547": {"star": False, "margin": "시세차익 없음 (적정가 9.8억 대비 약 -1,380만 · 실거주용)"},
    "2026000595": {"star": False, "margin": "시세차익 미미 (처인구 신축 실거래 5.0~5.7억과 비슷)"},
    "2026000618": {"star": False, "margin": "시세차익 없음 (주변 시세 대비 약 -1.4억~-2.8억)"},
}

# 카드에 덧붙일 접수 조건 메모 (pbno -> 문구)
NOTE_OVERRIDES = {
    "2026000575": "1순위는 경기도 6개월 이상 거주 필요(기타경기)",
    "2026000585": "경쟁 시 고양시 거주자 우선",
    "2026000591": "경쟁 시 부천시 거주자 우선",
    "2026000612": "용인시 거주자 우선 · 무주택 75% 추첨",
    "2026910301": "무순위라 재당첨 제한 없음",
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

KST = timezone(timedelta(hours=9))


def log(msg):
    print(msg, flush=True)


def fetch(url, data=None, referer=None):
    body = urllib.parse.urlencode(data, encoding="utf-8").encode("utf-8") if data else None
    req = urllib.request.Request(url, data=body, method="POST" if body else "GET")
    req.add_header("User-Agent", UA)
    req.add_header("Accept-Language", "ko-KR,ko;q=0.9")
    if referer:
        req.add_header("Referer", referer)
    if body:
        req.add_header("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
    for enc in ("utf-8", "cp949", "euc-kr"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


TAG_RE = re.compile(r"<[^>]+>")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
RANGE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})")


def text_of(cell):
    return html.unescape(TAG_RE.sub("", cell)).replace("\u00a0", " ").strip()


def parse_rows(page):
    """목록 HTML에서 공고 행을 뽑는다."""
    rows = []
    for m in re.finditer(r"<tr([^>]*data-pbno=\"\d+\"[^>]*)>(.*?)</tr>", page, re.S):
        attrs, body = m.group(1), m.group(2)
        pbno = re.search(r'data-pbno="(\d+)"', attrs)
        hmno = re.search(r'data-hmno="(\d+)"', attrs)
        honm = re.search(r'data-honm="([^"]*)"', attrs)
        if not (pbno and honm):
            continue
        cells = [text_of(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", body, re.S)]
        rows.append({
            "pbno": pbno.group(1),
            "hmno": hmno.group(1) if hmno else pbno.group(1),
            "name": html.unescape(honm.group(1)).strip(),
            "cells": cells,
        })
    return rows


TYPE_MAP = [
    ("불법행위", "불법행위 재공급"),
    ("무순위", "무순위 사후접수"),
    ("임의공급", "임의공급"),
    ("국민", "공공분양"),
    ("민영", "민영분양"),
]


def classify(cells):
    """지역·공급유형·공고일·접수기간을 셀에서 찾아낸다."""
    region, kind = "", ""
    dates = []
    period = None
    for c in cells[:5]:
        for key, label in TYPE_MAP:
            if not kind and key in c:
                kind = label
    if cells:
        region = cells[0]
    for c in cells:
        m = RANGE_RE.search(c)
        if m and not period:
            period = (m.group(1), m.group(2))
            continue
        m2 = DATE_RE.match(c)
        if m2:
            dates.append(c)
    notice = next((d for d in dates if not period or d < period[0]), dates[0] if dates else "")
    return region, kind, notice, period


def parse_detail(page):
    """상세 페이지에서 공급위치·세대수·공급금액·특이사항을 뽑는다."""
    t = re.sub(r"<script.*?</script>", "", page, flags=re.S)
    t = re.sub(r"<style.*?</style>", "", t, flags=re.S)
    t = html.unescape(TAG_RE.sub("\n", t))
    lines = [l.strip() for l in t.split("\n") if l.strip()]
    out = {"addr": "", "units": "", "amounts": [], "feature": "", "moveIn": ""}

    def after(label):
        for i, l in enumerate(lines):
            if l == label and i + 1 < len(lines):
                return lines[i + 1]
        return ""

    out["addr"] = after("공급위치")
    out["units"] = after("공급규모")

    for l in lines:
        if l.startswith("* 특이사항"):
            out["feature"] = l.replace("* 특이사항 :", "").strip(" :")
            break
    m = re.search(r"입주예정월\s*:\s*(\d{4}\.\d{2})", " ".join(lines))
    if m:
        out["moveIn"] = m.group(1)

    joined = " ".join(lines)
    if "공급금액 : 사업주체 문의" in joined or "공급금액: 사업주체 문의" in joined:
        out["amounts"] = []
    else:
        idx = next((i for i, l in enumerate(lines)
                    if "공급금액(최고가 기준)" in l or "공급금액(단위:만원)" in l), None)
        if idx is not None:
            nums = []
            for l in lines[idx: idx + 80]:
                for tok in re.findall(r"\b\d{1,3}(?:,\d{3})+\b", l):
                    try:
                        v = int(tok.replace(",", ""))
                    except ValueError:
                        continue
                    if 1000 <= v <= 500000:
                        nums.append(v)
            out["amounts"] = nums[:20]
    return out


# ---------------------------------------------------------------- 접수 자격 판정

EXCLUDE_CTX = re.compile(
    r"재당첨|제한기간|부적격|당첨자발표일부터|위반|과태료|청약제한|입주자선정 제한|공급질서교란"
)


def pdf_text(path, max_pages=10):
    """PDF 앞부분 텍스트. pypdf 우선, 없으면 pdftotext, 둘 다 없으면 빈 문자열."""
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(path)
        chunks = []
        for p in reader.pages[:max_pages]:
            try:
                chunks.append(p.extract_text() or "")
            except Exception:  # noqa: BLE001
                continue
        text = "\n".join(chunks)
        if text.strip():
            return text
    except Exception:  # noqa: BLE001
        pass

    exe = shutil.which("pdftotext")
    if exe:
        try:
            out = subprocess.run([exe, "-l", str(max_pages), path, "-"],
                                 capture_output=True, timeout=90)
            return out.stdout.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
    return ""


def classify_residence(text):
    """공고문 텍스트 → (eligible, note). 판정 불가면 (None, note)."""
    t = re.sub(r"[\u00a0\s]+", " ", text)
    sents = re.split(r"(?<=[.。])|■|●|▶", t)
    hits = [s for s in sents if "거주" in s and not EXCLUDE_CTX.search(s)]
    joined = " | ".join(hits)

    if re.search(r"국내에 거주하는 만 ?19세|국내에 거주하는 성년", joined):
        return True, "전국(국내) 거주 가능"
    if re.search(r"전국[^.|]{0,40}거주", joined):
        return True, "전국 거주 무주택세대구성원"
    if re.search(r"수도권[^.|]{0,50}거주", joined) or re.search(r"거주[^.|]{0,25}수도권", joined):
        return True, "수도권(경기·서울·인천) 거주 가능"
    m = re.search(r"([가-힣]{2,8}시)에?[^.|]{0,10}거주하는", joined)
    if m:
        return False, f"{m.group(1)} 거주자 한정"
    if re.search(r"경기도에? ?거주|경기도 거주자", joined):
        return True, "경기도 거주 가능"
    if re.search(r"서울특별시에?[^.|]{0,25}거주|서울시에?[^.|]{0,25}거주", joined):
        return False, "서울특별시 거주자 한정"
    return None, "거주 요건 자동 확인 불가"


def notice_attachments(detail_html):
    links = []
    for m in re.finditer(r'href="([^"]*getAtchmnfl[^"]*)"', detail_html):
        url = html.unescape(m.group(1))
        if url not in links:
            links.append(url)
    return links


def residence_of(pbno, detail_html):
    """상세 페이지의 공고문 첨부를 받아 접수 자격을 판정한다."""
    override = ELIGIBILITY_OVERRIDES.get(pbno)
    if override:
        return override["eligible"], override["note"]

    urls = notice_attachments(detail_html)
    if not urls:
        return None, "공고문 첨부 없음 (자격 확인 필요)"

    for url in urls[:2]:
        tmp = ""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read(MAX_PDF_BYTES)
            if not raw.startswith(b"%PDF"):
                continue
            fd, tmp = tempfile.mkstemp(suffix=".pdf")
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            text = pdf_text(tmp)
            if not text.strip():
                continue
            return classify_residence(text)
        except Exception as e:  # noqa: BLE001
            log(f"[warn] 공고문 확인 실패 {pbno}: {e}")
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)
    return None, "공고문 판독 실패 (자격 확인 필요)"


# ---------------------------------------------------------------- 표시 문자열

def eok(man):
    e, m = divmod(man, 10000)
    if e and m:
        return f"{e}억 {m:,}만원"
    if e:
        return f"{e}억"
    return f"{m:,}만원"


def short_region(addr, sido):
    if not addr:
        return sido
    out = []
    for tok in addr.replace(",", " ").split()[:6]:
        if tok.endswith(("특별시", "광역시", "특별자치시", "도")):
            continue
        if tok.endswith(("시", "군", "구")):
            out.append(tok)
        if len(out) >= 2:
            break
    return (sido + " " + " ".join(out)).strip() if out else sido


def norm(name):
    return re.sub(r"[\s\(\)\[\]·,\-]", "", name or "")


def build_items(existing):
    today = datetime.now(KST).date()
    now_time = datetime.now(KST).time()
    limit = today + timedelta(days=WINDOW_DAYS)
    begin_pd = (today - timedelta(days=40)).strftime("%Y%m")
    end_pd = today.strftime("%Y%m")

    prev = {}
    for it in (existing.get("housing", {}) or {}).get("items", []):
        prev[norm(it.get("name", ""))] = it

    collected = []
    for label, url, detail_url in (("잔여", LIST_REMNDR, DETAIL_REMNDR), ("분양", LIST_SALE, DETAIL_SALE)):
        for sido in SIDOS:
            try:
                page = fetch(url, {
                    "beginPd": begin_pd, "endPd": end_pd, "houseDetailSecd": "",
                    "suplyAreaCode": sido, "houseNm": "", "pageIndex": "1",
                }, referer=BASE + "/ai/aia/selectAPTLttotPblancListView.do")
            except Exception as e:  # noqa: BLE001
                log(f"[warn] 목록 조회 실패 {label}/{sido}: {e}")
                continue

            rows = parse_rows(page)
            log(f"[info] {label}/{sido}: {len(rows)}건")
            for row in rows:
                region, kind, notice, period = classify(row["cells"])
                if not period:
                    continue
                start = datetime.strptime(period[0], "%Y-%m-%d").date()
                end = datetime.strptime(period[1], "%Y-%m-%d").date()
                if start > limit:
                    continue
                # 접수 마감은 당일 17:30. 마감일이 지났거나, 오늘 마감인데 17:30을 넘겼으면 제외.
                if end < today or (end == today and now_time > dtime(17, 30)):
                    continue
                collected.append({
                    "pbno": row["pbno"], "hmno": row["hmno"], "name": row["name"],
                    "region": region or sido, "kind": kind or "분양", "notice": notice,
                    "start": start, "end": end, "detail_url": detail_url,
                })
            time.sleep(1)

    uniq = {}
    for c in collected:
        uniq[(c["name"], c["start"], c["end"])] = c
    collected = list(uniq.values())
    collected.sort(key=lambda c: c["end"])

    items, rejected = [], []
    for c in collected[:MAX_ITEMS * 2]:
        page = ""
        try:
            page = fetch(c["detail_url"],
                         {"houseManageNo": c["hmno"], "pblancNo": c["pbno"]},
                         referer=BASE + "/ai/aia/selectAPTLttotPblancListView.do")
            det = parse_detail(page)
        except Exception as e:  # noqa: BLE001
            log(f"[warn] 상세 조회 실패 {c['name']}: {e}")
            det = {}
        time.sleep(0.6)

        if page:
            eligible, note = residence_of(c["pbno"], page)
        elif c["pbno"] in ELIGIBILITY_OVERRIDES:
            ov = ELIGIBILITY_OVERRIDES[c["pbno"]]
            eligible, note = ov["eligible"], ov["note"]
        else:
            eligible, note = None, "상세 조회 실패 (자격 확인 필요)"

        if eligible is not True:
            rejected.append({"name": c["name"], "region": c["region"], "reason": note})
            log(f"[{'skip' if eligible is False else 'hold'}] {c['name']} — {note}")
            continue

        price_bits = []
        if det.get("feature"):
            price_bits.append(det["feature"].split(",")[0].strip())
        if det.get("amounts"):
            price_bits.append("공급금액 " + eok(min(det["amounts"])) + "~")
        if not price_bits:
            price_bits.append("공급금액 사업주체 문의")

        meta_bits = []
        if det.get("units"):
            meta_bits.append(det["units"])
        if det.get("moveIn"):
            meta_bits.append("입주 " + det["moveIn"])

        old = prev.get(norm(c["name"]), {})
        fixed = STAR_ITEMS.get(c["pbno"], {})
        margin = fixed.get("margin") or old.get("margin") or "시세 미분석 (공고 확인)"
        star = fixed.get("star")
        if star is None:
            star = bool(old.get("star"))

        apply_date = (f"{c['start'].isoformat()} ~ {c['end'].isoformat()}"
                      if c["start"] != c["end"] else c["start"].isoformat())

        if c["start"] > today:
            days = (c["start"] - today).days
            dday = f"D-{days}"
            badge = f"{days}일 뒤 접수 시작"
        elif c["end"] == today:
            dday = "D-Day"
            badge = "오늘 마감"
        else:
            dday = f"D-{(c['end'] - today).days}"
            badge = "접수중"

        account = "청약통장 불필요" if c["kind"] in NO_ACCOUNT_KINDS else "청약통장 필요"
        eligibility = f"{note} · {account}"
        if c["pbno"] in NOTE_OVERRIDES:
            eligibility += " · " + NOTE_OVERRIDES[c["pbno"]]
        items.append({
            "pbno": c["pbno"],
            "name": c["name"],
            "star": bool(star),
            "region": short_region(det.get("addr", ""), c["region"]),
            "type": c["kind"],
            "applyDate": apply_date,
            "dDay": dday,
            "price": " · ".join(price_bits)[:60],
            "margin": margin,
            "badge": f"{badge} · {' · '.join(meta_bits)}" if meta_bits else badge,
            "eligibility": eligibility,
            "url": "https://www.applyhome.co.kr",
            "_end": c["end"],
        })

    items.sort(key=lambda x: (not x["star"], x["_end"]))
    for it in items:
        it.pop("_end", None)

    # 이번에 수집된 창(window) 안에서 제외된 건만 남긴다.
    return items, rejected


def main():
    try:
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:  # noqa: BLE001
        log(f"[error] data.json 읽기 실패: {e}")
        return 0

    try:
        items, rejected = build_items(data)
    except Exception as e:  # noqa: BLE001
        log(f"[error] 수집 중 예외: {e}")
        return 0

    if not items:
        log("[warn] 조건에 맞는 공고가 없습니다. data.json을 그대로 둡니다.")
        return 0

    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    data.setdefault("housing", {})
    data["housing"]["regions"] = [TARGET_LABEL]
    data["housing"]["items"] = items
    data["housing"]["updatedAt"] = now
    data["housing"]["excluded"] = rejected
    data["updatedAt"] = now

    stock_meta.dump_data(data, DATA_PATH)
    log(f"[ok] housing {len(items)}건 갱신 · 제외 {len(rejected)}건 · {now}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
