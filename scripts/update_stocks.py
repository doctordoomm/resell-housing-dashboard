#!/usr/bin/env python3
"""네이버 증권 공개 API에서 기관·외국인 5일 이상 연속 순매수 종목과 종목군(업종)을 수집한다."""

import concurrent.futures
import json
import os
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://stock.naver.com/",
}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.path.join(ROOT, "data.json")

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stock_meta  # noqa: E402  (업종·테마·기업개요·일봉 차트)


def fetch_json(url, timeout=10):
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_num(val):
    if val is None:
        return 0
    s = str(val).replace(",", "").replace("+", "").replace("%", "").strip()
    if not s or s == "-":
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def parse_float(val):
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("+", "").replace("%", "").strip()
    if not s or s == "-":
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def fetch_candidates():
    """KOSPI/KOSDAQ 최근 1주 순매수 상위 일반주식(ST) 후보를 수집한다."""
    candidates = {}
    for inv in ("ORGANIZATION", "FOREIGNER"):
        for mkt in ("KOSPI", "KOSDAQ"):
            url = (
                f"https://stock.naver.com/api/domestic/market/trend/trendForeignOrg"
                f"?investorType={inv}&tradeType=KRX&marketType={mkt}"
                f"&startIdx=0&pageSize=100&periodType=WEEK"
            )
            try:
                data = fetch_json(url)
                rows = data.get("sections", {}).get("buyRankList", [])
            except Exception as e:
                print(f"[warn] candidate fetch failed ({inv}/{mkt}): {e}")
                continue
            for row in rows:
                if row.get("type") != "ST":
                    continue
                code = row.get("itemcode")
                if not code:
                    continue
                if code not in candidates:
                    candidates[code] = {
                        "code": code,
                        "name": row.get("itemname", ""),
                        "market": mkt,
                    }
    return list(candidates.values())


def calc_streak_and_amount(trend_rows, field):
    """최근 확정 거래일부터 연속 순매수 일수와 최근 5일 추정 순매수 금액(원)을 계산한다."""
    if len(trend_rows) < 5:
        return 0, 0
    streak = 0
    for row in trend_rows:
        q = parse_num(row.get(field))
        if q > 0:
            streak += 1
        else:
            break
    if streak < 5:
        return streak, 0
    amount_5d = 0
    for row in trend_rows[:5]:
        q = parse_num(row.get(field))
        price = parse_num(row.get("closePrice"))
        amount_5d += q * price
    return streak, amount_5d


def inspect_stock(cand, theme_map=None, start=None, end=None):
    code = cand["code"]
    try:
        tr = fetch_json(f"https://m.stock.naver.com/api/stock/{code}/trend?pageSize=20")
    except Exception:
        return None
    if not isinstance(tr, list) or len(tr) < 5:
        return None

    org_streak, org_amt = calc_streak_and_amount(tr, "organPureBuyQuant")
    frgn_streak, frgn_amt = calc_streak_and_amount(tr, "foreignerPureBuyQuant")
    if org_streak < 5 and frgn_streak < 5:
        return None

    base_date = tr[0].get("bizdate", "")
    try:
        detail = fetch_json(f"https://stock.naver.com/api/domestic/detail/{code}/detail?codeType=KRX")
    except Exception:
        detail = {}

    now_price = parse_num(detail.get("nowPrice")) or parse_num(tr[0].get("closePrice"))
    change_rate = parse_float(detail.get("prevChangeRate"))
    market_sum = parse_num(detail.get("marketSum"))
    sector = (detail.get("upJongName") or "기타").strip()
    sector_rate = parse_float(detail.get("sameIndustryChangeRate"))
    sosok = detail.get("sosok")
    market = "KOSPI" if sosok == "0" else ("KOSDAQ" if sosok == "1" else cand["market"])

    chart = None
    try:
        rows = fetch_json(
            f"https://m.stock.naver.com/api/chart/domestic/item/{code}/day"
            f"?startDateTime={start}&endDateTime={end}"
        )
        chart = stock_meta.chart_payload(rows)
    except Exception:
        chart = None

    item = {
        "code": code,
        "name": detail.get("itemname") or cand["name"],
        "market": market,
        "sector": sector,
        "industry": (detail.get("upJongName") or sector).strip(),
        "themes": stock_meta.themes_for(code, theme_map),
        "desc": stock_meta.summarize_business(detail),
        "sectorChangeRate": round(sector_rate, 2),
        "price": now_price,
        "changeRate": round(change_rate, 2),
        "marketCapEok": round(market_sum / 100_000_000) if market_sum else 0,
        "orgStreak": org_streak,
        "frgnStreak": frgn_streak,
        "org5dAmountEok": round(org_amt / 100_000_000, 1) if org_streak >= 5 else 0.0,
        "frgn5dAmountEok": round(frgn_amt / 100_000_000, 1) if frgn_streak >= 5 else 0.0,
        "isBoth": org_streak >= 5 and frgn_streak >= 5,
        "baseDate": base_date,
        "url": f"https://stock.naver.com/domestic/stock/{code}/trend",
    }
    return item, chart


def collect_stocks(quiet=True):
    now_dt = datetime.now(KST)
    now = now_dt.strftime("%Y-%m-%d %H:%M")
    end = now_dt.strftime("%Y%m%d")
    # 120일선(120거래일) + 최근 90봉을 채우려면 약 210거래일 → 여유 있게 400일
    start = (now_dt - timedelta(days=400)).strftime("%Y%m%d")
    cands = fetch_candidates()
    theme_map = stock_meta.load_theme_map(verbose=not quiet)
    results = []
    charts = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for res in ex.map(lambda c: inspect_stock(c, theme_map, start, end), cands):
            if res is None:
                continue
            item, chart = res
            results.append(item)
            if chart:
                charts[item["code"]] = chart

    # 정렬: 쌍끌이 우선, 그 다음 5일 합산 순매수 대금(기관+외국인) 큰 순
    results.sort(
        key=lambda x: (
            1 if x["isBoth"] else 0,
            x["org5dAmountEok"] + x["frgn5dAmountEok"],
        ),
        reverse=True,
    )

    # 종목군(업종)별 집계
    sec_map = defaultdict(lambda: {
        "name": "",
        "totalCount": 0,
        "orgCount": 0,
        "frgnCount": 0,
        "bothCount": 0,
        "orgAmountEok": 0.0,
        "frgnAmountEok": 0.0,
        "sectorChangeRate": 0.0,
        "stocks": [],
    })

    for it in results:
        sec = sec_map[it["sector"]]
        sec["name"] = it["sector"]
        sec["totalCount"] += 1
        if it["orgStreak"] >= 5:
            sec["orgCount"] += 1
            sec["orgAmountEok"] += it["org5dAmountEok"]
        if it["frgnStreak"] >= 5:
            sec["frgnCount"] += 1
            sec["frgnAmountEok"] += it["frgn5dAmountEok"]
        if it["isBoth"]:
            sec["bothCount"] += 1
        sec["sectorChangeRate"] = it["sectorChangeRate"]
        sec["stocks"].append({
            "code": it["code"],
            "name": it["name"],
            "isBoth": it["isBoth"],
            "orgStreak": it["orgStreak"],
            "frgnStreak": it["frgnStreak"],
        })

    sectors = []
    for sec in sec_map.values():
        sec["orgAmountEok"] = round(sec["orgAmountEok"], 1)
        sec["frgnAmountEok"] = round(sec["frgnAmountEok"], 1)
        sec["totalAmountEok"] = round(sec["orgAmountEok"] + sec["frgnAmountEok"], 1)
        sectors.append(sec)

    sectors.sort(
        key=lambda s: (s["totalCount"], s["bothCount"], s["totalAmountEok"]),
        reverse=True,
    )

    base_dates = [r["baseDate"] for r in results if r.get("baseDate")]
    base_date_raw = max(base_dates) if base_dates else ""
    base_date_fmt = (
        f"{base_date_raw[:4]}-{base_date_raw[4:6]}-{base_date_raw[6:]}"
        if len(base_date_raw) == 8 else base_date_raw
    )

    org_cnt = sum(1 for r in results if r["orgStreak"] >= 5)
    frgn_cnt = sum(1 for r in results if r["frgnStreak"] >= 5)
    both_cnt = sum(1 for r in results if r["isBoth"])

    return {
        "updatedAt": now,
        "baseDate": base_date_fmt,
        "summary": {
            "totalCount": len(results),
            "orgCount": org_cnt,
            "frgnCount": frgn_cnt,
            "bothCount": both_cnt,
            "topSector": sectors[0]["name"] if sectors else "",
        },
        "sectors": sectors,
        "items": results,
    }, charts


def main():
    stocks_data, charts = collect_stocks(quiet=False)
    if os.path.exists(DATA_PATH):
        data = json.load(open(DATA_PATH, encoding="utf-8"))
    else:
        data = {}
    data["stocks"] = stocks_data
    merged = data.get("charts") or {}
    merged.update(charts)
    data["charts"] = merged
    stock_meta.dump_data(data, DATA_PATH)
    s = stocks_data["summary"]
    print(
        f"[ok] stocks updated: total={s['totalCount']} "
        f"(org={s['orgCount']}, frgn={s['frgnCount']}, both={s['bothCount']}), "
        f"sectors={len(stocks_data['sectors'])}, baseDate={stocks_data['baseDate']}"
    )


if __name__ == "__main__":
    main()
