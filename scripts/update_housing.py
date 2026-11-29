#!/usr/bin/env python3
"""청약홈(한국부동산원)에서 서울·경기 청약 공고를 수집해 data.json의 housing 항목을 갱신한다.

- 표준 라이브러리만 사용 (GitHub Actions에서 pip 설치 없이 동작)
- API 키 불필요: 청약홈 공개 웹페이지(목록/상세)의 서버 렌더링 HTML을 파싱한다.
- 수집 실패(차단·구조 변경) 시 data.json을 건드리지 않고 종료코드 0으로 끝난다.
  (Actions에서 매일 실패 메일이 가지 않도록)
- resell / realEstate 항목은 그대로 보존하고, housing만 다시 쓴다.
"""

import json
import os
import re
import sys
import html
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://www.applyhome.co.kr"
LIST_REMNDR = BASE + "/ai/aia/selectAPTRemndrLttotPblancListView.do"  # 무순위·임의공급·불법행위 재공급
LIST_SALE = BASE + "/ai/aia/selectAPTLttotPblancListView.do"          # 분양주택(민영/국민)
DETAIL_REMNDR = BASE + "/ai/aia/selectAPTRemndrLttotPblancDetailView.do"
DETAIL_SALE = BASE + "/ai/aia/selectAPTLttotPblancDetail.do"

SIDOS = ["서울", "경기"]
WINDOW_DAYS = 7          # 접수 시작~마감이 오늘부터 7일 안에 걸치는 공고만
MAX_ITEMS = 12
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")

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
    with urllib.request.urlopen(req, timeout=25) as r:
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
    """지역·공급유형·공고일·접수기간·당첨발표일을 셀에서 찾아낸다."""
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

    # 공급금액 표: 주택형 다음에 오는 만원 단위 숫자들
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
                    if 1000 <= v <= 500000:  # 만원 단위 (1천만~50억)
                        nums.append(v)
            out["amounts"] = nums[:20]
    return out


def eok(man):
    """만원 단위 금액을 억/만원 표기로."""
    e, m = divmod(man, 10000)
    if e and m:
        return f"{e}억 {m:,}만원"
    if e:
        return f"{e}억"
    return f"{m:,}만원"


def short_region(addr, sido):
    """상세 주소를 시·군·구 수준으로 줄인다 ("경기 화성시 동탄구")."""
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
                if end < today or start > limit:
                    continue
                collected.append({
                    "pbno": row["pbno"], "hmno": row["hmno"], "name": row["name"],
                    "region": region or sido, "kind": kind or "분양", "notice": notice,
                    "start": start, "end": end, "detail_url": detail_url,
                    "phase": "잔여" if label == "잔여" else "분양",
                })
            time.sleep(1)

    # 같은 공고 중복 제거
    uniq = {}
    for c in collected:
        uniq[(c["name"], c["start"], c["end"])] = c
    collected = list(uniq.values())
    collected.sort(key=lambda c: c["end"])

    items = []
    for c in collected[:MAX_ITEMS]:
        det = {}
        try:
            det = parse_detail(fetch(c["detail_url"],
                                     {"houseManageNo": c["hmno"], "pblancNo": c["pbno"]},
                                     referer=BASE + "/ai/aia/selectAPTLttotPblancListView.do"))
        except Exception as e:  # noqa: BLE001
            log(f"[warn] 상세 조회 실패 {c['name']}: {e}")
        time.sleep(0.6)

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

        key = norm(c["name"])
        old = prev.get(key, {})
        star = old.get("star")
        if star is None:
            star = c["kind"] == "불법행위 재공급" or (c["kind"] == "무순위 사후접수" and c["region"].startswith("서울"))

        apply_date = (f"{c['start'].isoformat()} ~ {c['end'].isoformat()}"
                      if c["start"] != c["end"] else c["start"].isoformat())

        if c["start"] > today:
            days = (c["start"] - today).days
            dday = f"D-{days}"
            badge = f"{days}일 뒤 접수 시작"
        elif c["end"] == today:
            dday = "D-Day"
            badge = "오늘 마감"
        elif c["end"] > today:
            dday = f"D-{(c['end'] - today).days}"
            badge = "접수중"
        else:
            dday = "마감"
            badge = "접수 마감"

        items.append({
            "name": c["name"],
            "star": bool(star),
            "region": short_region(det.get("addr", ""), c["region"]),
            "type": c["kind"],
            "applyDate": apply_date,
            "dDay": dday,
            "price": " · ".join(price_bits)[:60],
            "margin": old.get("margin") or "시세 미분석 (공고 확인)",
            "badge": f"{badge} · {' · '.join(meta_bits)}" if meta_bits else badge,
            "url": "https://www.applyhome.co.kr",
        })

    items.sort(key=lambda x: (not x["star"], x["dDay"] == "마감"))
    return items


def main():
    try:
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:  # noqa: BLE001
        log(f"[error] data.json 읽기 실패: {e}")
        return 0

    try:
        items = build_items(data)
    except Exception as e:  # noqa: BLE001
        log(f"[error] 수집 중 예외: {e}")
        return 0

    if not items:
        log("[warn] 조건에 맞는 공고가 없습니다. data.json을 그대로 둡니다.")
        return 0

    data.setdefault("housing", {})
    data["housing"]["items"] = items
    data["updatedAt"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    data["housing"]["updatedAt"] = data["updatedAt"]

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    log(f"[ok] housing {len(items)}건 갱신 · {data['updatedAt']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
