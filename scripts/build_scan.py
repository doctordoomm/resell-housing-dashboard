#!/usr/bin/env python3
"""scan_raw.py 실측값 → data.json realEstate 블록 생성.

기준가(refPrice) = 최근 6개월 매매 실거래 중 최신 5건의 평균 (직거래·해제 제외).
  · 6개월 거래가 3건 미만이면 있는 것만으로 평균(2건·1건도 사용).
  · '급매' 표기는 쓰지 않는다. 오직 기준가 대비 할인율(%)·차액만 쓴다.
표시 대상 = 호가가 기준가보다 낮은 매물(gap < 0). 그중 최저 호가를 대표 매물로 올린다.
"""

import json
import os
from datetime import datetime, timedelta, timezone

from scan_raw import AS_OF, COMPLEXES

KST = timezone(timedelta(hours=9))
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")
MAX_TRADES = 5
WINDOW_DAYS = 183


def man_text(man):
    e, m = divmod(int(man), 10000)
    if e and m:
        return f"{e}억 {m:,}"
    if e:
        return f"{e}억"
    return f"{m:,}만"


def signed(man):
    return ("-" if man < 0 else "+") + f"{abs(int(man)):,}만"


def short(ymd):
    return f"{ymd[2:4]}.{ymd[5:7]}.{ymd[8:10]}" if ymd else ""


def ref_of(pyeong):
    trades = pyeong.get("trades") or []
    if not trades:
        return None, []
    cutoff = datetime.strptime(AS_OF, "%Y-%m-%d") - timedelta(days=WINDOW_DAYS)
    usable = [t for t in trades if datetime.strptime(t[0], "%Y-%m-%d") >= cutoff]
    if not usable:
        usable = trades[:3]
    used = usable[:MAX_TRADES]
    avg = round(sum(t[2] for t in used) / len(used))
    return avg, used


def build():
    items, targets, refs = [], [], []
    scanned_complexes = 0
    for cx in COMPLEXES:
        complex_types, best = [], None
        scanned_complexes += 1
        for py in cx["pyeongs"]:
            ref, used = ref_of(py)
            asks = sorted(py.get("asks") or [])
            ask_min = py.get("askMin") or (asks[0] if asks else None)
            below = [a for a in asks if ref and a < ref]
            below_count = py.get("belowCount")
            if below_count is None and asks:
                below_count = len(below)
            discount = None
            if ref and ask_min:
                discount = round((ask_min - ref) / ref * 100, 1)
            complex_types.append({
                "key": py["key"], "label": py["label"], "excl": py["excl"], "hh": py.get("hh"),
                "refPrice": ref,
                "refCount": len(used),
                "refFrom": short(used[-1][0]) if used else "",
                "refTo": short(used[0][0]) if used else "",
                "trades": [[t[0], t[1], t[2]] for t in used],
                "askMin": ask_min, "askCount": len(asks) or None,
                "belowCount": below_count,
                "discountPct": discount,
                "note": py.get("note", ""),
            })
            # 대표(최저) 매물이 기준가보다 낮은 경우만 카드로
            if ref and ask_min and ask_min < ref:
                it_info = py.get("item") or {}
                price = it_info.get("price") or ask_min
                gap = price - ref
                items.append({
                    "id": f"{cx['no']}-{py['key']}-{price}",
                    "area": cx["area"], "region": cx.get("region", "기타"),
                    "complex": cx["name"], "complexNo": cx["no"],
                    "group": cx.get("group", ""), "city": cx["city"], "gu": cx["gu"], "dong": cx["dong"],
                    "lat": cx["lat"], "lng": cx["lng"],
                    "typeLabel": py["label"], "excl": py["excl"],
                    "price": price, "priceText": man_text(price),
                    "floor": it_info.get("floor", "층 미확인"), "dir": it_info.get("dir", ""),
                    "confirmDate": it_info.get("confirm", ""),
                    "refPrice": ref, "refPriceText": man_text(ref),
                    "refSource": "실거래평균", "refSourceFull": "최근 실거래 평균",
                    "refCount": len(used), "refFrom": short(used[-1][0]), "refTo": short(used[0][0]),
                    "refAsOf": short(used[0][0]),
                    "refLabel": f"실거래 {len(used)}건 평균 {man_text(ref)}",
                    "trades": [[t[0], t[1], t[2]] for t in used],
                    "tradeText": " · ".join(f"{short(t[0])} {man_text(t[2])}" for t in used[:3]),
                    "gapMan": gap, "gapPct": round(gap / ref * 100, 1),
                    "gapText": f"{signed(gap)} ({gap / ref * 100:+.1f}%)",
                    "gapTone": "down",
                    "belowCount": below_count,
                    "reason": it_info.get("feat", ""),
                    "badge": "시세 대비 저가", "badgeStyle": "blue",
                    "status": "active",
                    "url": f"https://fin.land.naver.com/complexes/{cx['no']}",
                    "articleUrl": (f"https://fin.land.naver.com/articles/{it_info['art']}"
                                   if it_info.get("art") else ""),
                    "capturedAt": f"{AS_OF} 실측",
                })
                if best is None or gap / ref < best[0]:
                    best = (gap / ref, py["key"], ask_min, ref)
            refs.append({
                "complex": cx["name"], "complexNo": cx["no"], "area": cx["area"],
                "gu": cx["gu"], "dong": cx["dong"],
                "types": [dict(t) for t in complex_types],
            })
        # 지도용: 단지별 최저 호가(평형 무관 최저)와 그 평형의 기준가
        cheapest = None
        for t in complex_types:
            if t["askMin"] and (cheapest is None or t["askMin"] < cheapest["askMin"]):
                cheapest = t
        if cheapest and cheapest["refPrice"] and cheapest["askMin"] < cheapest["refPrice"]:
            gap = cheapest["askMin"] - cheapest["refPrice"]
            targets.append({
                "label": cx["area"], "region": cx.get("region", "기타"),
                "complex": cx["name"], "complexNo": cx["no"],
                "group": cx.get("group", ""), "gu": cx["gu"], "dong": cx["dong"],
                "lat": cx["lat"], "lng": cx["lng"],
                "typeLabel": cheapest["label"],
                "price": cheapest["askMin"], "priceText": man_text(cheapest["askMin"]),
                "refPrice": cheapest["refPrice"], "refPriceText": man_text(cheapest["refPrice"]),
                "pct": round(gap / cheapest["refPrice"] * 100, 1),
                "belowCount": cheapest["belowCount"],
                "url": f"https://fin.land.naver.com/complexes/{cx['no']}",
            })

    items.sort(key=lambda x: x["gapPct"])
    region_count = {}
    for cx in COMPLEXES:
        r = cx.get("region", "기타")
        region_count[r] = region_count.get(r, 0) + 1
    return {
        "updatedAt": f"{AS_OF} 22:30",
        "scanStats": {
            "complexCount": scanned_complexes,
            "typeCount": sum(len(cx["pyeongs"]) for cx in COMPLEXES),
            "itemCount": len(items),
            "regions": region_count,
        },
        "source": "네이버 부동산(fin.land.naver.com) 매물 호가 · 국토교통부 실거래",
        "autoUpdate": True,
        "note": ("서울·하남·위례·광교·동탄의 주요 단지를 네이버 부동산에서 직접 조회해, "
                 "최근 6개월 실거래 평균보다 싸게 나온 매물만 남겼습니다. "
                 "평균보다 비싸거나 매물이 없는 단지는 목록·지도에 표시하지 않습니다."),
        "criteria": {
            "basis": "최근 6개월 실거래 최신 5건 평균",
            "windowDays": WINDOW_DAYS,
            "maxTrades": MAX_TRADES,
            "showOnly": "평균 실거래가보다 낮은 호가만(gap<0)",
            "description": ("기준가는 최근 6개월 매매 실거래 중 최신 5건의 평균입니다(직거래·해제 제외, "
                            "거래가 3건 미만이면 있는 만큼). 호가가 이 평균보다 낮은 매물만 보여주고, "
                            "평균보다 비싼 매물과 '급매' 표기는 쓰지 않습니다. 카드의 '평균 대비'가 "
                            "그 차액·할인율입니다."),
        },
        "map": {
            "center": [37.49, 127.05], "zoom": 10,
            "tiles": "https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png",
            "legend": [
                {"id": "deep", "label": "-10% 이하", "color": "#1d4ed8", "max": -10},
                {"id": "mid", "label": "-5% ~ -10%", "color": "#2563eb", "max": -5},
                {"id": "small", "label": "-3% ~ -5%", "color": "#0ea5e9", "max": -3},
                {"id": "tiny", "label": "-3% 미만", "color": "#64748b", "max": 0},
                {"id": "over", "label": "평균 이상", "color": "#cbd5e1", "max": 999},
            ],
        },
        "items": items,
        "targets": targets,
        "marketRef": refs,
    }


def main():
    block = build()
    with open(DATA_PATH, encoding="utf-8") as f:
        data = json.load(f)
    prev = data.get("realEstate") or {}
    prev.update(block)
    data["realEstate"] = prev
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[ok] items={len(block['items'])} targets={len(block['targets'])} refs={len(block['marketRef'])}")
    for it in block["items"][:30]:
        print(f"  {it['complex']:14s} {it['typeLabel']:14s} {it['priceText']:>10s} "
              f"기준 {it['refPriceText']:>10s}({it['refCount']}건) {it['gapText']}")


if __name__ == "__main__":
    main()
