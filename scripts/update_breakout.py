#!/usr/bin/env python3
"""역배열 → 20일선 장대양봉 + 거래량 돌파 → 눌림(조정) 종목 스캔.

네이버 증권 공개 API만 사용한다(외부 패키지 없음).
- 종목 목록: m.stock.naver.com/api/stocks/marketValue/{KOSPI,KOSDAQ}
- 일봉: m.stock.naver.com/api/chart/domestic/item/{code}/day
- 수급: m.stock.naver.com/api/stock/{code}/trend?pageSize=20
- 실적: m.stock.naver.com/api/stock/{code}/finance/{annual,quarter}

포착 조건은 CRITERIA(아래)에 정의되어 있고, data.json 의 criteria 로도 함께 내보낸다.
"""

import concurrent.futures
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stock_meta  # noqa: E402  (업종·테마·기업개요·일봉 차트)

KST = timezone(timedelta(hours=9))
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://stock.naver.com/",
}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.path.join(ROOT, "data.json")

CRITERIA = {
    "breakWindowDays": [2, 15],      # 최근 2~15거래일 내 돌파
    "breakMinReturn": 5.0,           # 장대양봉: 등락률 +5% 이상
    "breakMinBodyRatio": 0.40,       # 몸통이 캔들 전체의 40% 이상
    "breakVolumeWindowDays": 7,     # 돌파 당일 직전 7거래일 평균 거래량과 비교
    "breakMinVolumeMul": 3.0,        # 돌파 당일 거래량이 직전 7거래일 평균 대비 3배 이상
    "pullbackRange": [1.0, 15.0],    # 돌파 후 고점 대비 1~15% 조정
    "ma20SupportRatio": 0.96,        # 현재가 >= 20일선 × 0.96
    "minTurnoverEok": 2.0,           # 20일 평균 거래대금 2억원 이상
}
CRITERIA_TEXT = (
    "① 돌파 직전 20일선 < 60일선(역배열) · 60일선 < 120일선이면 '완전역배열' "
    "② 최근 15거래일 내 20일선 상향 돌파 + 양봉, 등락률 +5% 이상, 몸통 40% 이상, "
    "돌파 당일 거래량이 직전 7거래일 평균 대비 3배 이상 "
    "(거래량이 몰린 뒤 조정 중인 종목) "
    "③ 돌파 후 고점 대비 1~15% 조정 중이면서 현재가가 20일선 -4% 이내(추세 유지) "
    "④ 20일 평균 거래대금 2억원 이상 (초저유동성 제외)"
)


def fetch_json(url, timeout=20):
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_num(val):
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("+", "").replace("%", "").strip()
    if not s or s == "-":
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


# ---------------------------------------------------------------- 종목 목록
def list_stocks(log):
    out = []
    for mkt in ("KOSPI", "KOSDAQ"):
        page = 1
        while True:
            try:
                d = fetch_json(
                    f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}"
                    f"?page={page}&pageSize=100"
                )
            except Exception as e:
                log.append(f"{mkt} 목록 page{page} 실패: {e}")
                break
            rows = d.get("stocks", [])
            for s in rows:
                out.append((s, mkt))
            if len(rows) < 100 or page * 100 >= d.get("totalCount", 0):
                break
            page += 1

    res = []
    for s, mkt in out:
        if s.get("stockEndType") != "stock":      # ETF·ETN 제외
            continue
        nm = (s.get("stockName") or "").strip()
        if not nm or "스팩" in nm or "ETN" in nm:  # 스팩 제외
            continue
        if re.search(r"(?:\d)?우(?:B|C)?$", nm):   # 우선주 제외
            continue
        res.append({
            "code": s["itemCode"],
            "name": nm,
            "market": mkt,
            "price": parse_num(s.get("closePrice")),
            "changeRate": parse_num(s.get("fluctuationsRatio")),
            "marketCapEok": round(parse_num(s.get("marketValue"))),  # 억원
        })
    return res


# ---------------------------------------------------------------- 일봉/지표
def fetch_chart(code, start, end):
    return fetch_json(
        f"https://m.stock.naver.com/api/chart/domestic/item/{code}/day"
        f"?startDateTime={start}&endDateTime={end}"
    )


def ma(vals, n, i):
    if i + 1 < n:
        return None
    return sum(vals[i - n + 1:i + 1]) / n


def analyze(st, rows):
    rows = [r for r in rows if r.get("closePrice") and r.get("localDate")]
    if len(rows) < 140:
        return None
    dates = [r["localDate"] for r in rows]
    o = [float(r["openPrice"] or 0) for r in rows]
    hi = [float(r["highPrice"] or 0) for r in rows]
    lo = [float(r["lowPrice"] or 0) for r in rows]
    c = [float(r["closePrice"]) for r in rows]
    v = [float(r.get("accumulatedTradingVolume") or 0) for r in rows]
    n = len(rows)

    ma20 = [ma(c, 20, i) for i in range(n)]
    ma60 = [ma(c, 60, i) for i in range(n)]
    ma120 = [ma(c, 120, i) for i in range(n)]

    lo_b, hi_b = CRITERIA["breakWindowDays"]
    found = None
    for back in range(lo_b, hi_b + 1):
        i = n - 1 - back
        if i < 121:
            continue
        if ma20[i] is None or ma20[i - 1] is None or ma60[i - 1] is None:
            continue
        # 20일선 상향 돌파 (전일 종가 <= 전일 20일선, 당일 종가 > 당일 20일선)
        if not (c[i] > ma20[i] and c[i - 1] <= ma20[i - 1]):
            continue
        if c[i] <= o[i]:
            continue
        ret = (c[i] / c[i - 1] - 1) * 100
        rng = hi[i] - lo[i]
        body_ratio = (c[i] - o[i]) / rng if rng > 0 else 0
        vol_win = CRITERIA["breakVolumeWindowDays"]
        avg_v = sum(v[i - vol_win:i]) / vol_win if i >= vol_win else 0
        vmul = v[i] / avg_v if avg_v > 0 else 0
        if ret < CRITERIA["breakMinReturn"]:
            continue
        if body_ratio < CRITERIA["breakMinBodyRatio"]:
            continue
        if vmul < CRITERIA["breakMinVolumeMul"]:
            continue
        # 돌파 직전 역배열
        inv_short = ma60[i - 1] is not None and ma20[i - 1] < ma60[i - 1]
        inv_full = (inv_short and ma120[i - 1] is not None
                    and ma60[i - 1] < ma120[i - 1])
        if not inv_short:
            continue
        found = {
            "i": i, "back": back, "ret": ret, "vmul": vmul,
            "bodyRatio": body_ratio, "invFull": inv_full,
            "ma60Before": ma60[i - 1], "ma120Before": ma120[i - 1],
        }
        break  # 가장 최근 돌파일을 사용
    if not found:
        return None

    i = found["i"]
    cur = c[-1]
    peak_hi = max(hi[i:])
    peak_idx = max(range(i, n), key=lambda k: hi[k])
    pull = (cur / peak_hi - 1) * 100
    ma20_now = ma20[-1]
    if ma20_now is None:
        return None
    dist = (cur / ma20_now - 1) * 100

    pb_lo, pb_hi = CRITERIA["pullbackRange"]
    if not (-pb_hi <= pull <= -pb_lo):
        return None
    if cur < ma20_now * CRITERIA["ma20SupportRatio"]:
        return None

    turnover = sum(c[j] * v[j] for j in range(n - 20, n)) / 20.0
    if turnover < CRITERIA["minTurnoverEok"] * 1e8:
        return None

    return {
        "_chart": stock_meta.chart_payload(rows),
        "code": st["code"],
        "name": st["name"],
        "market": st["market"],
        "price": round(cur),
        "changeRate": round((c[-1] / c[-2] - 1) * 100, 2) if c[-2] else 0.0,
        "marketCapEok": st["marketCapEok"],
        "breakDate": f"{dates[i][:4]}-{dates[i][4:6]}-{dates[i][6:]}",
        "breakDaysAgo": found["back"],
        "breakReturn": round(found["ret"], 2),
        "breakVolumeMul": round(found["vmul"], 2),
        "breakBodyRatio": round(found["bodyRatio"], 2),
        "breakOpen": round(o[i]),
        "breakClose": round(c[i]),
        "invType": "완전역배열" if found["invFull"] else "단기역배열",
        "ma20": round(ma20_now),
        "ma60": round(ma60[-1]) if ma60[-1] else 0,
        "ma120": round(ma120[-1]) if ma120[-1] else 0,
        "ma20Gap": round(dist, 2),
        "peakPrice": round(peak_hi),
        "peakDate": f"{dates[peak_idx][:4]}-{dates[peak_idx][4:6]}-{dates[peak_idx][6:]}",
        "pullbackPct": round(pull, 2),
        "pullbackDays": (n - 1) - peak_idx,
        "turnoverEok": round(turnover / 1e8, 1),
        "url": f"https://stock.naver.com/domestic/stock/{st['code']}/total",
        "lastDate": dates[-1],
    }


# ---------------------------------------------------------------- 수급/실적
def fetch_supply(code):
    try:
        rows = fetch_json(f"https://m.stock.naver.com/api/stock/{code}/trend?pageSize=20")
    except Exception:
        return [], {}
    if not isinstance(rows, list):
        return [], {}
    series = []
    for r in rows:
        d = r.get("bizdate") or ""
        series.append({
            "date": f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else d,
            "close": parse_num(r.get("closePrice")),
            "frgn": parse_num(r.get("foreignerPureBuyQuant")),
            "org": parse_num(r.get("organPureBuyQuant")),
        })
    series = [s for s in series if s["date"]][:20]

    def amt(days, key):
        tot = 0.0
        for s in series[:days]:
            tot += s[key] * s["close"]
        return round(tot / 1e8, 1)

    def streak(key):
        n = 0
        for s in series:
            if s[key] > 0:
                n += 1
            else:
                break
        return n

    summary = {
        "frgn5": amt(5, "frgn"),
        "frgn10": amt(10, "frgn"),
        "org5": amt(5, "org"),
        "org10": amt(10, "org"),
        "frgnStreak": streak("frgn"),
        "orgStreak": streak("org"),
        "baseDate": series[0]["date"] if series else "",
    }
    return series, summary


def fetch_finance(code):
    out = {"annual": [], "quarter": []}
    for period in ("annual", "quarter"):
        try:
            d = fetch_json(f"https://m.stock.naver.com/api/stock/{code}/finance/{period}")
        except Exception:
            continue
        info = (d or {}).get("financeInfo") or {}
        titles = info.get("trTitleList") or []
        rows = info.get("rowList") or []
        rev = next((r for r in rows if r.get("title") == "매출액"), None)
        op = next((r for r in rows if r.get("title") == "영업이익"), None)
        if not rev or not op:
            continue
        for t in titles:
            key = t.get("key")
            rv = (rev.get("columns") or {}).get(key, {}).get("value")
            ov = (op.get("columns") or {}).get(key, {}).get("value")
            rv_n, ov_n = parse_num(rv), parse_num(ov)
            if rv_n == 0 and ov_n == 0:
                continue
            out[period].append({
                "period": (t.get("title") or "").strip("."),
                "key": key,
                "revenue": round(rv_n),      # 억원
                "op": round(ov_n),           # 억원
                "consensus": t.get("isConsensus") == "Y",
            })
    return out


def flow_badge(sup):
    if not sup:
        return ("-", "수급 정보 없음", "gray", 0)
    f5, o5 = sup["frgn5"], sup["org5"]
    if f5 > 0 and o5 > 0:
        return ("🔥", "외인+기관 동반 유입", "red", 2)
    if f5 > 0:
        return ("🌍", "외국인 유입", "orange", 1)
    if o5 > 0:
        return ("🏦", "기관 유입", "blue", 1)
    return ("", "수급 중립·이탈", "gray", 0)


def inspect(st, start, end, theme_map=None):
    try:
        rows = fetch_chart(st["code"], start, end)
    except Exception:
        return None
    try:
        item = analyze(st, rows)
    except Exception:
        return None
    if not item:
        return None
    chart = item.pop("_chart", None)
    series, sup = fetch_supply(st["code"])
    fin = fetch_finance(st["code"])
    emoji, label, style, w = flow_badge(sup)
    item["flowEmoji"] = emoji
    item["flowLabel"] = label
    item["flowStyle"] = style
    item["flowWeight"] = w
    item["supply"] = series
    item["supplySummary"] = sup
    item["finance"] = fin
    prof = stock_meta.fetch_profile(st["code"], theme_map)
    item["industry"] = prof["industry"]
    item["themes"] = prof["themes"]
    item["desc"] = prof["desc"]
    score = min(item["breakReturn"], 30) / 5 + min(item["breakVolumeMul"], 8) \
        + (1.5 if item["invType"] == "완전역배열" else 0) \
        + (1.0 if 0 <= item["ma20Gap"] <= 8 else 0)
    item["score"] = round(score, 2)
    return item, chart


def collect(quiet=False):
    log = []
    now = datetime.now(KST)
    end = now.strftime("%Y%m%d")
    start = (now - timedelta(days=560)).strftime("%Y%m%d")
    stocks = list_stocks(log)
    if not quiet:
        print(f"[info] 일반주식 {len(stocks)}종목 스캔 시작 ({start}~{end})")

    theme_map = stock_meta.load_theme_map(verbose=not quiet)
    items = []
    charts = {}
    errors = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as ex:
        for res in ex.map(lambda s: inspect(s, start, end, theme_map), stocks):
            if res is None:
                errors += 1
                continue
            item, chart = res
            items.append(item)
            if chart:
                charts[item["code"]] = chart

    items.sort(key=lambda x: (-x["flowWeight"], 0 if x["invType"] == "완전역배열" else 1,
                              -x["score"]))

    latest = max((i["breakDate"] for i in items), default="")
    last_raw = max((i["lastDate"] for i in items), default=end)
    intraday = last_raw == end and (now.hour, now.minute) < (15, 35)
    base_date = f"{last_raw[:4]}-{last_raw[4:6]}-{last_raw[6:]}"

    summary = {
        "totalCount": len(items),
        "fullInvCount": sum(1 for i in items if i["invType"] == "완전역배열"),
        "shortInvCount": sum(1 for i in items if i["invType"] == "단기역배열"),
        "bothFlowCount": sum(1 for i in items if i["flowWeight"] == 2),
        "orgFlowCount": sum(1 for i in items if i["supplySummary"] and i["supplySummary"]["org5"] > 0),
        "frgnFlowCount": sum(1 for i in items if i["supplySummary"] and i["supplySummary"]["frgn5"] > 0),
        "scannedCount": len(stocks),
        "latestBreakDate": latest,
        "intraday": intraday,
    }
    payload = {
        "updatedAt": now.strftime("%Y-%m-%d %H:%M"),
        "baseDate": base_date,
        "intraday": intraday,
        "criteria": {"text": CRITERIA_TEXT, **CRITERIA},
        "summary": summary,
        "items": items,
        "log": log,
    }
    return payload, charts


def main():
    data_out, charts = collect()
    if os.path.exists(DATA_PATH):
        data = json.load(open(DATA_PATH, encoding="utf-8"))
    else:
        data = {}
    data["breakout"] = data_out
    merged = data.get("charts") or {}
    merged.update(charts)
    data["charts"] = merged
    stock_meta.dump_data(data, DATA_PATH)
    s = data_out["summary"]
    print(f"[ok] breakout updated: {s['totalCount']}종목 / 스캔 {s['scannedCount']}종목 "
          f"(완전역배열 {s['fullInvCount']}, 쌍끌이 {s['bothFlowCount']}), 기준일 {data_out['baseDate']}")


if __name__ == "__main__":
    main()
