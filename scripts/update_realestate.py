#!/usr/bin/env python3
"""네이버 부동산에서 주요 단지 매물 호가와 실거래를 받아 data.json realEstate를 갱신한다.

기준가 = 최근 6개월 매매 실거래 최신 5건의 평균 (직거래·해제 제외).
표시   = 호가가 그 평균보다 낮은 매물만. '급매' 표기는 쓰지 않는다.

사용 API (2026-12 기준 네이버 부동산 프론트 API)
  GET /front-api/v1/complex?complexNumber=            단지 기본(좌표·주소)
  GET /front-api/v1/complex/pyeongGroups?complexNumber= 평형 그룹(대표 평형 번호·세대수)
  GET /front-api/v1/complex/pyeong/realPrice/list?    실거래(기간)
  GET /front-api/v1/complex/asking-price?             현재 매매 호가 목록

※ 이 API는 한국 IP에서만 열린다. 해외 IP(클라우드 러너 등)에서는 타임아웃되며,
  그때는 아무 것도 바꾸지 않고 종료코드 0으로 끝난다.
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://fin.land.naver.com/front-api/v1"
KST = timezone(timedelta(hours=9))
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
WINDOW_DAYS = 183
MAX_TRADES = 5

# 주요 지역 대단지 (2026-12-05 실측 기준)
TARGETS = [
    {"area": "과천", "complex": "래미안슈르", "complexNo": "22781", "city": "경기도 과천시", "gu": "과천시", "dong": "원문동", "lat": 37.420912, "lng": 126.992161},
    {"area": "과천", "complex": "과천자이", "complexNo": "125930", "city": "경기도 과천시", "gu": "과천시", "dong": "별양동", "lat": 37.428608, "lng": 126.998856},
    {"area": "과천", "complex": "과천푸르지오써밋", "complexNo": "127071", "city": "경기도 과천시", "gu": "과천시", "dong": "중앙동", "lat": 37.431412, "lng": 126.992907},
    {"area": "과천", "complex": "과천위버필드", "complexNo": "120960", "city": "경기도 과천시", "gu": "과천시", "dong": "원문동", "lat": 37.423175, "lng": 126.990598},
    {"area": "잠실", "complex": "잠실엘스", "complexNo": "22627", "city": "서울시", "gu": "송파구", "dong": "잠실동", "lat": 37.513348, "lng": 127.081556},
    {"area": "잠실", "complex": "리센츠", "complexNo": "22746", "city": "서울시", "gu": "송파구", "dong": "잠실동", "lat": 37.513251, "lng": 127.08675},
    {"area": "잠실", "complex": "트리지움", "complexNo": "19127", "city": "서울시", "gu": "송파구", "dong": "잠실동", "lat": 37.509812, "lng": 127.088394},
    {"area": "잠실", "complex": "파크리오", "complexNo": "22675", "city": "서울시", "gu": "송파구", "dong": "신천동", "lat": 37.521278, "lng": 127.108677},
    {"area": "잠실", "complex": "헬리오시티", "complexNo": "111515", "city": "서울시", "gu": "송파구", "dong": "가락동", "lat": 37.497624, "lng": 127.107268},
    {"area": "강남", "complex": "은마", "complexNo": "236", "city": "서울시", "gu": "강남구", "dong": "대치동", "lat": 37.49764, "lng": 127.065056},
    {"area": "서초", "complex": "래미안원베일리", "complexNo": "142155", "city": "서울시", "gu": "서초구", "dong": "반포동", "lat": 37.5068, "lng": 126.998185},
    {"area": "서초", "complex": "아크로리버파크", "complexNo": "107613", "city": "서울시", "gu": "서초구", "dong": "반포동", "lat": 37.506089, "lng": 126.993312},
    {"area": "서초", "complex": "반포자이", "complexNo": "22853", "city": "서울시", "gu": "서초구", "dong": "반포동", "lat": 37.507784, "lng": 127.014484},
    {"area": "철산", "complex": "철산래미안자이", "complexNo": "25902", "city": "광명시", "gu": "광명시", "dong": "철산동", "lat": 37.471957, "lng": 126.874532},
    {"area": "철산", "complex": "철산센트럴푸르지오", "complexNo": "122487", "city": "광명시", "gu": "광명시", "dong": "철산동", "lat": 37.472096, "lng": 126.866706},
    {"area": "분당", "complex": "파크뷰(주상복합)", "complexNo": "3621", "city": "성남시 분당구", "gu": "성남시 분당구", "dong": "정자동", "lat": 37.375122, "lng": 127.106989},
    {"area": "분당", "complex": "시범삼성한신", "complexNo": "1821", "city": "성남시 분당구", "gu": "성남시 분당구", "dong": "서현동", "lat": 37.384173, "lng": 127.126891},
    {"area": "분당", "complex": "상록우성", "complexNo": "2645", "city": "성남시 분당구", "gu": "성남시 분당구", "dong": "정자동", "lat": 37.364204, "lng": 127.112097},
    {"area": "감일동", "complex": "감일금강펜테리움센트럴파크", "complexNo": "136150", "city": "하남시", "gu": "하남시", "dong": "감일동", "lat": 37.512346, "lng": 127.157886},
    {"area": "상일동", "complex": "고덕자이", "complexNo": "121977", "city": "서울시", "gu": "강동구", "dong": "상일동", "lat": 37.552376, "lng": 127.170896},
    {"area": "고덕", "complex": "고덕그라시움", "complexNo": "113907", "city": "서울시", "gu": "강동구", "dong": "고덕동", "lat": 37.557573, "lng": 127.163402},
    {"area": "고덕", "complex": "고덕아르테온", "complexNo": "119341", "city": "서울시", "gu": "강동구", "dong": "상일동", "lat": 37.555058, "lng": 127.168387},
    {"area": "광교 더리브", "complex": "광교더리브", "complexNo": "136913", "city": "수원시", "gu": "영통구", "dong": "하동", "lat": 37.289152, "lng": 127.06358},
    {"area": "광교", "complex": "광교중흥에스클래스", "complexNo": "111038", "city": "수원시 영통구", "gu": "영통구", "dong": "원천동", "lat": 37.282401, "lng": 127.058246},
    {"area": "광교", "complex": "자연앤힐스테이트", "complexNo": "101273", "city": "수원시 영통구", "gu": "영통구", "dong": "이의동", "lat": 37.287935, "lng": 127.05047},
]


# 2026-12-06 추가: 위례·감일·하남 미사·동탄 단지들을 scan_extra.META에서 합친다
try:
    from scan_extra import META as _EXTRA_META
    for _no, (_name, _region, _area, _city, _gu, _dong, _lat, _lng) in _EXTRA_META.items():
        TARGETS.append({"area": _area, "region": _region, "complex": _name, "complexNo": _no,
                        "city": _city, "gu": _gu, "dong": _dong, "lat": _lat, "lng": _lng})
except Exception as _e:  # noqa: BLE001
    print("[warn] scan_extra 병합 실패:", _e)

def get(path, params, timeout=20):
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json")
    req.add_header("Referer", "https://fin.land.naver.com/")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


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


def pick_types(groups, limit=2):
    """세대수가 많은 2개 평형 그룹(전용 40~90㎡)을 고른다."""
    rows = []
    for g in groups:
        types = g.get("pyeongTypes") or []
        if not types:
            continue
        main = max(types, key=lambda t: t.get("householdCount") or 0)
        excl = float(main.get("exclusiveArea") or 0)
        if not (40 <= excl <= 90):
            continue
        rows.append({"number": main["number"], "label": f"{main['name']}/{int(round(excl))}㎡",
                     "excl": excl, "hh": g.get("householdCount") or main.get("householdCount") or 0})
    rows.sort(key=lambda r: -r["hh"])
    return rows[:limit]


def build():
    today = datetime.now(KST)
    end = today.strftime("%Y-%m-%d")
    start = (today - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    items, targets, refs = [], [], []
    for t in TARGETS:
        try:
            groups = (get("/complex/pyeongGroups", {"complexNumber": t["complexNo"]}).get("result") or [])
            types = pick_types(groups)
            if not types:
                continue
            types_out = []
            for ty in types:
                tr = (get("/complex/pyeong/realPrice/list", {
                    "complexNumber": t["complexNo"], "pyeongTypeNumber": ty["number"],
                    "startDate": start, "endDate": end, "tradeType": "A1",
                    "realEstateType": "A01"}).get("result") or [])
                trades = [[r["tradeDate"], r.get("floor"), round(r["dealPrice"] / 10000)]
                          for r in tr if r.get("tradeCategory") != "직거래"][:MAX_TRADES]
                if not trades:
                    continue
                ref = round(sum(x[2] for x in trades) / len(trades))
                ask = get("/complex/asking-price", {
                    "complexNumber": t["complexNo"], "pyeongTypeNumber": ty["number"],
                    "realEstateType": "A01", "tradeType": "A1", "userChannelType": "PC"}).get("result") or {}
                seen, prices = set(), []
                for rows in ask.values():
                    for a in rows:
                        n = a.get("articleNumber")
                        if n in seen:
                            continue
                        seen.add(n)
                        prices.append(round(a["dealPrice"] / 10000))
                prices = sorted(prices)
                types_out.append({
                    "key": str(int(ty["excl"])), "label": ty["label"], "excl": ty["excl"], "hh": ty["hh"],
                    "refPrice": ref, "refCount": len(trades), "refFrom": short(trades[-1][0]),
                    "refTo": short(trades[0][0]), "trades": trades,
                    "askMin": prices[0] if prices else None,
                    "askCount": len(prices),
                    "belowCount": len([p for p in prices if p < ref]),
                })
                if prices and prices[0] < ref:
                    gap = prices[0] - ref
                    items.append({
                        "id": f"{t['complexNo']}-{ty['number']}-{prices[0]}",
                        "area": t["area"], "complex": t["complex"], "complexNo": t["complexNo"],
                        "city": t["city"], "gu": t["gu"], "dong": t["dong"],
                        "lat": t["lat"], "lng": t["lng"],
                        "typeLabel": ty["label"], "excl": ty["excl"],
                        "price": prices[0], "priceText": man_text(prices[0]),
                        "floor": "층 미확인", "dir": "", "confirmDate": today.strftime("%Y-%m-%d"),
                        "refPrice": ref, "refPriceText": man_text(ref),
                        "refSource": "실거래평균", "refCount": len(trades),
                        "refFrom": short(trades[-1][0]), "refTo": short(trades[0][0]),
                        "trades": trades,
                        "gapMan": gap, "gapPct": round(gap / ref * 100, 1),
                        "gapText": f"{signed(gap)} ({gap / ref * 100:+.1f}%)", "gapTone": "down",
                        "belowCount": len([p for p in prices if p < ref]),
                        "reason": "", "badge": "시세 대비 저가", "badgeStyle": "blue",
                        "status": "active", "url": f"https://fin.land.naver.com/complexes/{t['complexNo']}",
                        "capturedAt": today.strftime("%Y-%m-%d %H:%M"),
                    })
                time.sleep(0.6)
            if not types_out:
                continue
            refs.append({"complex": t["complex"], "complexNo": t["complexNo"], "area": t["area"],
                         "gu": t["gu"], "dong": t["dong"], "types": types_out})
            cheap = min([x for x in types_out if x["askMin"]], key=lambda x: x["askMin"], default=None)
            if cheap:
                gap = cheap["askMin"] - cheap["refPrice"]
                targets.append({"label": t["area"], "complex": t["complex"], "complexNo": t["complexNo"],
                                "gu": t["gu"], "dong": t["dong"], "lat": t["lat"], "lng": t["lng"],
                                "typeLabel": cheap["label"], "price": cheap["askMin"],
                                "priceText": man_text(cheap["askMin"]),
                                "refPrice": cheap["refPrice"], "refPriceText": man_text(cheap["refPrice"]),
                                "pct": round(gap / cheap["refPrice"] * 100, 1),
                                "belowCount": cheap["belowCount"],
                                "url": f"https://fin.land.naver.com/complexes/{t['complexNo']}"})
        except Exception as e:  # noqa: BLE001
            print(f"[warn] {t['complex']} 실패: {e}", flush=True)
        time.sleep(0.8)
    return items, sorted(targets, key=lambda x: x["pct"]), refs


def main():
    items, targets, refs = build()
    if not items:
        print("[warn] 수집된 매물이 없습니다(해외 IP 차단 가능). data.json 유지.", flush=True)
        return 0
    with open(DATA_PATH, encoding="utf-8") as f:
        data = json.load(f)
    re_prev = data.get("realEstate") or {}
    re_prev.update({
        "updatedAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "source": "네이버 부동산(fin.land.naver.com) 매물 호가 · 국토교통부 실거래",
        "autoUpdate": True,
        "note": ("기준가는 최근 6개월 실거래(최신 5건) 평균입니다. 그 평균보다 싼 매물만 표시하고, "
                 "평균보다 비싼 매물은 목록에서 뺐습니다."),
        "criteria": {
            "basis": "최근 6개월 실거래 최신 5건 평균",
            "windowDays": WINDOW_DAYS, "maxTrades": MAX_TRADES,
            "showOnly": "평균 실거래가보다 낮은 호가만(gap<0)",
            "description": ("기준가는 최근 6개월 매매 실거래 중 최신 5건의 평균입니다(직거래·해제 제외). "
                            "호가가 이 평균보다 낮은 매물만 보여주고, '급매' 표기는 쓰지 않습니다."),
        },
        "items": items, "targets": targets, "marketRef": refs,
    })
    data["realEstate"] = re_prev
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[ok] realEstate {len(items)}건 / {len(targets)}단지 갱신", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
