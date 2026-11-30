#!/usr/bin/env python3
"""네이버 부동산에서 감시 단지(감일동·상일동·광교 더리브) 매매 매물을 받아
'급매'와 '시세 대비 저가 호가'를 함께 골라 data.json의 realEstate를 갱신한다.

분류 기준
  · 시세 대비 저가 (below_market) : 호가가 기준 시세(시세 상한가)보다
        3% 이상 또는 5,000만 원 이상 낮은 매물. '급매' 문구가 없어도 잡는다.
  · 급매 (urgent)                : 매물 설명/태그에 '급매'가 있는 매물.
  · 최저 호가 (cheapest)          : 같은 평형(전용면적)에서 수집된 매물 중 가장 싼 호가.
  · 관심 (interest)              : 그 외.

기준 시세는 MARKET_REF에 단지·평형별로 기록한다(네이버 부동산 시세/실거래가 화면의
한국부동산원 시세 또는 KB부동산 시세, 국토교통부 실거래가). 네이버 화면에서 값을 확인하면
MARKET_REF를 갱신하면 된다.

※ 네이버 부동산은 해외 클라우드 IP(GitHub Actions 기본 러너 등)에서 접속이 막힌다.
   그래서 이 스크립트는 실패해도 종료코드 0으로 끝나고 data.json을 건드리지 않는다.
   한국 IP 환경(집 PC 등)에서 `python3 scripts/update_realestate.py`로 실행한다.
"""

import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

TARGETS = [
    {"area": "감일동", "complex": "감일금강펜테리움센트럴파크", "complexNo": "136150"},
    {"area": "상일동", "complex": "고덕자이", "complexNo": "121977"},
    {"area": "광교 더리브", "complex": "광교더리브", "complexNo": "136913"},
]

# 단지·평형별 기준 시세(만원). 출처와 기준일을 함께 적는다.
MARKET_REF = {
    "136150": {
        "provider": "한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-23",
        "types": {
            "74": {
                "label": "103H/74㎡",
                "low": 121500, "general": 124000, "high": 127000,
                "trades": [
                    {"date": "2026-11-05", "price": 130000, "floor": "1층"},
                    {"date": "2026-04-18", "price": 127000, "floor": "13층"},
                    {"date": "2026-04-14", "price": 125000, "floor": "15층"},
                ],
            },
            "84": {
                "label": "116D/84㎡",
                "low": 128000, "general": 131000, "high": 134000,
                "trades": [
                    {"date": "2026-11-24", "price": 138100, "floor": "12층"},
                    {"date": "2026-08-12", "price": 138900, "floor": "20층"},
                    {"date": "2026-05-09", "price": 127500, "floor": "-"},
                ],
            },
        },
    },
    "121977": {
        "provider": "KB부동산 / 한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-23",
        "types": {
            "52": {
                "label": "73/52㎡",
                "low": 120000, "general": 125000, "high": 135000, "provider": "KB부동산",
                "trades": [{"date": "2026-06-20", "price": 130000, "floor": "13층"}],
            },
            "59": {
                "label": "83A/59㎡",
                "low": 167500, "general": 175000, "high": 180000, "provider": "KB부동산",
                "trades": [
                    {"date": "2026-10-24", "price": 175000, "floor": "2층"},
                    {"date": "2026-07-04", "price": 179500, "floor": "5층"},
                    {"date": "2026-05-09", "price": 171800, "floor": "16층"},
                ],
            },
            "84": {
                "label": "109A/84㎡",
                "low": 192000, "general": 202000, "high": 212000, "provider": "한국부동산원",
                "trades": [
                    {"date": "2026-10-01", "price": 212000, "floor": "7층"},
                    {"date": "2026-09-05", "price": 209000, "floor": "28층"},
                    {"date": "2026-05-29", "price": 196000, "floor": "12층"},
                ],
            },
        },
    },
    "136913": {
        "provider": "한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-23",
        "types": {
            "84": {
                "label": "112E/84㎡",
                "low": 141000, "general": 149000, "high": 157000,
                "trades": [
                    {"date": "2026-11-13", "price": 149000, "floor": "24층"},
                    {"date": "2026-10-23", "price": 160000, "floor": "18층"},
                    {"date": "2026-09-30", "price": 158000, "floor": "22층"},
                ],
            },
            "99": {
                "label": "99A/99㎡",
                "low": 122000, "general": 128500, "high": 135000,
                "trades": [
                    {"date": "2026-06-17", "price": 130000, "floor": "19층"},
                    {"date": "2026-06-10", "price": 132000, "floor": "17층"},
                    {"date": "2026-05-07", "price": 128000, "floor": "4층"},
                ],
            },
        },
    },
}

CRITERIA = {
    "basis": "시세 상한가",
    "belowMarketPct": 3.0,
    "belowMarketMan": 5000,
    "description": (
        "급매 표기 매물과 함께, 호가가 기준 시세(한국부동산원 시세 상한가 · KB 상위평균가)보다 "
        "3% 이상 또는 5,000만 원 이상 낮은 매물을 '시세 대비 저가'로 표시합니다. "
        "'급매' 문구가 없어도 가격이 낮으면 잡힙니다."
    ),
}

API = ("https://new.land.naver.com/api/articles/complex/{no}"
       "?realEstateType=APT&tradeType=A1&page={page}&order={order}")
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")
KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
PER_COMPLEX = 6
PAGES_PER_TYPE = 2


def log(msg):
    print(msg, flush=True)


def fetch_json(url):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json, text/plain, */*")
    req.add_header("Accept-Language", "ko-KR,ko;q=0.9")
    req.add_header("Referer", "https://new.land.naver.com/")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def to_man(text):
    """'15억 5,000' → 155000 (만원)"""
    if not text:
        return None
    t = str(text).replace(",", "").replace(" ", "")
    e = re.search(r"(\d+)억", t)
    m = re.search(r"억(\d+)", t) or re.search(r"^(\d+)만", t)
    if e:
        v = int(e.group(1)) * 10000
        if m:
            v += int(m.group(1))
        return v
    m2 = re.search(r"(\d+)", t)
    return int(m2.group(1)) if m2 else None


def eok_text(man):
    e, m = divmod(int(man), 10000)
    if e and m:
        return f"{e}억 {m:,}"
    if e:
        return f"{e}억"
    return f"{m:,}만"


def signed_man(man):
    """-7000 → '-7,000만', 3000 → '+3,000만'"""
    sign = "-" if man < 0 else "+"
    return f"{sign}{abs(int(man)):,}만"


def short_date(ymd):
    """'2026-11-23' → '26.11.23'"""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(ymd or ""))
    return f"{m.group(1)[2:]}.{m.group(2)}.{m.group(3)}" if m else str(ymd or "")


def area_key(area2):
    """'84㎡' / '84m²' / '74.5' → '84' (전용면적 정수부)"""
    m = re.search(r"(\d+(?:\.\d+)?)", str(area2 or ""))
    return str(int(float(m.group(1)))) if m else ""


def in_area_range(area2, target):
    m = re.search(r"(\d+(?:\.\d+)?)", str(area2 or ""))
    if not m:
        return False
    v = float(m.group(1))
    return target - 1.0 <= v <= target + 2.5


def fetch_articles(complex_no, area, page=1, order="price"):
    url = API.format(no=complex_no, page=page, order=order)
    if area is not None:
        url += f"&areaMin={area - 1.0:g}&areaMax={area + 2.5:g}"
    data = fetch_json(url)
    return data.get("articleList") or []


def collect_type(target, key, ref):
    """한 평형(전용면적)의 매물을 모은다. 면적 필터가 안 먹으면 전체를 받아 로컬 필터."""
    wanted = float(key)
    rows = []
    try:
        for page in range(1, PAGES_PER_TYPE + 1):
            for a in fetch_articles(target["complexNo"], wanted, page):
                rows.append(a)
            time.sleep(1)
    except Exception as e:  # noqa: BLE001
        log(f"[warn] {target['area']} {ref['label']} 수집 실패: {e}")

    parsed = []
    for a in rows:
        man = to_man(a.get("dealOrWarrantPrc"))
        if not man:
            continue
        parsed.append({
            "man": man,
            "area2": a.get("area2") or "",
            "floor": a.get("floorInfo") or "",
            "dir": a.get("direction") or "",
            "feat": (a.get("articleFeatureDesc") or "").strip(),
            "tags": ",".join(t.get("tagName", "") for t in (a.get("tagList") or [])),
            "articleNo": a.get("articleNo"),
            "confirm": a.get("articleConfirmYmd") or "",
        })

    # 다른 평형 매물을 이 평형으로 잘못 붙이지 않도록, 면적이 맞는 것만 남긴다
    return [r for r in parsed if in_area_range(r["area2"], wanted)]


def build_items(target, ref):
    complex_ref = MARKET_REF.get(target["complexNo"], {})
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    out = []

    for key, type_ref in complex_ref.get("types", {}).items():
        rows = collect_type(target, key, type_ref)
        if not rows:
            log(f"[info] {target['area']} {type_ref['label']}: 매물 없음")
            continue
        cheapest = min(rows, key=lambda r: r["man"])
        ref_price = type_ref.get("high") or type_ref.get("general")
        provider = type_ref.get("provider") or complex_ref.get("provider", "")
        as_of = complex_ref.get("asOf", "")
        trades = type_ref.get("trades") or []
        latest = trades[0] if trades else None

        for r in rows:
            # gap_man = 호가 - 기준 시세 → 음수면 시세보다 싼 매물
            gap_man = r["man"] - ref_price if ref_price else 0
            gap_pct = gap_man / ref_price * 100 if ref_price else 0
            urgent = "급매" in r["feat"] or "급매" in r["tags"]
            below = bool(ref_price) and (
                -gap_pct >= CRITERIA["belowMarketPct"] or -gap_man >= CRITERIA["belowMarketMan"]
            )
            is_cheapest = r is cheapest

            if below:
                category, badge, style = "below_market", "시세 대비 저가", "blue"
            elif urgent:
                category, badge, style = "urgent", "급매", "red"
            elif is_cheapest:
                category, badge, style = "cheapest", "최저 호가", "green"
            else:
                category, badge, style = "interest", "관심", "gray"

            trade_text = ""
            trade_gap_text = ""
            if latest:
                trade_text = f"{eok_text(latest['price'])} ({latest['date'][2:].replace('-', '.')} · {latest['floor']})"
                # 실거래가 대비: 음수면 그 거래보다 싼 호가
                t_gap = r["man"] - latest["price"]
                trade_gap_text = f"{signed_man(t_gap)} ({t_gap / latest['price'] * 100:+.1f}%)"

            out.append({
                "id": f"{target['complexNo']}-{r['articleNo']}",
                "area": target["area"],
                "complex": target["complex"],
                "complexNo": target["complexNo"],
                "typeLabel": type_ref["label"],
                "price": r["man"],
                "priceText": eok_text(r["man"]),
                "area2": r["area2"],
                "floor": r["floor"],
                "dir": r["dir"],
                "refPrice": ref_price,
                "refPriceText": eok_text(ref_price) if ref_price else "",
                "refLabel": f"시세 상한 {eok_text(ref_price)}" if ref_price else "",
                "refSource": provider,
                "refAsOf": short_date(as_of),
                "gapMan": gap_man,
                "gapPct": round(gap_pct, 1),
                "gapText": f"{signed_man(gap_man)} ({gap_pct:+.1f}%)" if ref_price else "",
                "gapTone": "down" if gap_man < 0 else ("up" if gap_man > 0 else "flat"),
                "tradeText": trade_text,
                "tradeGapText": trade_gap_text,
                "reason": r["feat"][:80],
                "urgent": urgent,
                "category": category,
                "badge": badge,
                "badgeStyle": style,
                "status": "active" if category in ("below_market", "urgent") else "watch",
                "confirmDate": r["confirm"],
                "url": f"https://new.land.naver.com/complexes/{target['complexNo']}",
                "capturedAt": now,
            })

    # 한 단지에서 너무 많이 나오지 않게: 저가 → 급매 → 최저 호가 순으로,
    # 같은 평형은 최대 2건까지만 고른다.
    order = {"below_market": 0, "urgent": 1, "cheapest": 2, "interest": 3}
    out.sort(key=lambda x: (order.get(x["category"], 9), x["gapPct"], x["price"]))
    picked, per_type = [], {}
    for it in out:
        if it["category"] == "interest":
            continue
        if per_type.get(it["typeLabel"], 0) >= 2:
            continue
        picked.append(it)
        per_type[it["typeLabel"]] = per_type.get(it["typeLabel"], 0) + 1
        if len(picked) >= PER_COMPLEX:
            break
    return picked


def main():
    try:
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:  # noqa: BLE001
        log(f"[error] data.json 읽기 실패: {e}")
        return 0

    re_prev = data.get("realEstate") or {}
    items = []
    for t in TARGETS:
        try:
            got = build_items(t, MARKET_REF.get(t["complexNo"], {}))
            log(f"[info] {t['area']}/{t['complex']}: {len(got)}건")
            for it in got:
                log(f"       · {it['badge']:8s} {it['typeLabel']:12s} {it['priceText']:>10s} "
                    f"({it['gapText']}) {it['floor']} {it['dir']}")
            items.extend(got)
        except Exception as e:  # noqa: BLE001
            log(f"[warn] {t['area']} 수집 실패: {e}")
        time.sleep(2)

    if not items:
        log("[warn] 수집된 매물이 없습니다(네이버 부동산 IP 차단 가능). data.json 유지.")
        return 0

    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    re_prev["items"] = items
    re_prev["updatedAt"] = now
    re_prev["source"] = "네이버 부동산 (new.land.naver.com) · 시세는 한국부동산원/KB부동산"
    re_prev["autoUpdate"] = True
    re_prev["note"] = ("한국 IP 환경에서만 자동 갱신됩니다. "
                       "호가가 기준 시세보다 낮으면 '급매' 표기가 없어도 '시세 대비 저가'로 표시합니다.")
    re_prev["criteria"] = CRITERIA
    re_prev["marketRef"] = [
        {
            "complex": t["complex"],
            "complexNo": t["complexNo"],
            "provider": MARKET_REF[t["complexNo"]].get("provider", ""),
            "asOf": MARKET_REF[t["complexNo"]].get("asOf", ""),
            "types": [
                {
                    "label": v["label"],
                    "low": v.get("low"),
                    "general": v.get("general"),
                    "high": v.get("high"),
                    "provider": v.get("provider") or MARKET_REF[t["complexNo"]].get("provider", ""),
                    "trades": (v.get("trades") or [])[:3],
                }
                for v in MARKET_REF[t["complexNo"]].get("types", {}).values()
            ],
        }
        for t in TARGETS if t["complexNo"] in MARKET_REF
    ]
    data["realEstate"] = re_prev

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    log(f"[ok] realEstate {len(items)}건 갱신 · {now}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
