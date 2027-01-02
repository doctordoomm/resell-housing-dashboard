#!/usr/bin/env python3
"""관심종목 분석 탭 데이터(watchlist_data.json)를 갱신한다.

- 종목 목록 : scripts/watchlist.json
    → 종목을 추가하려면 items 배열에 항목을 하나 더 넣고 이 스크립트를 실행하면 된다.
- 주가 일봉 : KR → 네이버 증권 일봉 API (m.stock.naver.com)
                US → Yahoo Finance chart API
- 분기 실적 : StockAnalysis 분기 재무제표 페이지 (매출액 · 영업이익 · 영업이익률)
                · KR 5종목 20분기 내외, NVDA 20분기 (회계연도 1월 결산)
                · 원천에 없는 분기("-")는 추정하지 않고 null 로 둔다.
- 계산        : 20/60/120/200 이동평균, 일목균형표(9·26·52) 구름대,
                피보나치 되돌림(6개월·1년·전체 구간의 고점/저점), 가까운 지지·저항
                (화면(JS)도 같은 공식으로 계산하며, tech 는 1년 기준 검증용 요약이다.)

data.json 과는 완전히 분리된 파일이라 기존 정기 갱신(청약·수급·역배열 등)과 충돌하지 않는다.
"""

import argparse
import bisect
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "scripts", "watchlist.json")
OUT_PATH = os.path.join(ROOT, "watchlist_data.json")

NAVER_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://stock.naver.com/",
}
YAHOO_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
}
STOCKANALYSIS_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
}

# 일봉 수집 기간 (약 2년치 거래일 → 200일선·일목균형표·전체 피보나치 구간 계산에 충분)
DAILY_CAL_DAYS = 800
# 장기 일봉: 약 6.5년 (20분기 분기 말 종가 + 분기별 배당 매칭용)
QUARTER_CAL_DAYS = 2400
# 지수 일봉: 종목 일봉(약 2.2년) 전체를 덮는 기간
INDEX_CAL_DAYS = 1100
# 스윙 지지·저항 클러스터링 (좌우 3봉 고점·저점, ±1.5% 가격대)
SWING_K = 3
SWING_TOL = 0.015
# 분할매매 참고 구간 결합(Confluence) 허용폭 (±1.5%)
ZONE_TOL = 0.015
# 배당 최근 1년 합계 기준 (일)
TTM_DAYS = 365
# 분기 실적은 자주 바뀌지 않으므로 이 시간 안에 받은 값은 캐시를 쓴다.
FIN_TTL_HOURS = 20
# GitHub Actions 가 10분마다 sync_dashboard.py 를 돌리므로, 관심종목은 이 간격으로만 새로 받는다.
DEFAULT_TTL_MIN = 50

FIB_RATIOS = [0.0, 23.6, 38.2, 50.0, 61.8, 78.6, 100.0]
RANGES = {"6m": 126, "1y": 252}  # 전체(all)는 저장된 모든 일봉


# ------------------------------------------------------------------ 공통 유틸
def _get(url, hdr, timeout=25):
    req = urllib.request.Request(url, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _json(url, hdr, timeout=25):
    return json.loads(_get(url, hdr, timeout).decode("utf-8"))


def _round(v, country):
    if v is None:
        return None
    return int(round(float(v))) if country == "KR" else round(float(v), 2)


def _num(s):
    """'1,234.5' / '-' / '' → float 또는 None."""
    if s is None:
        return None
    s = str(s).replace(",", "").replace("%", "").strip()
    if s in ("", "-", "—", "N/A", "n/a"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ------------------------------------------------------------------ 주가 일봉
def fetch_naver_daily(code, cal_days=DAILY_CAL_DAYS):
    end = datetime.now(KST).strftime("%Y%m%d")
    start = (datetime.now(KST) - timedelta(days=cal_days)).strftime("%Y%m%d")
    url = (f"https://m.stock.naver.com/api/chart/domestic/item/{code}/day"
           f"?startDateTime={start}&endDateTime={end}")
    arr = _json(url, NAVER_HDR)
    rows = []
    for r in arr or []:
        try:
            if not r.get("localDate") or not r.get("closePrice"):
                continue
            op = float(r["openPrice"])
            hi = float(r["highPrice"])
            lo = float(r["lowPrice"])
            cl = float(r["closePrice"])
            vol = int(float(r.get("accumulatedTradingVolume") or 0))
            # 거래정지 등으로 시·고·저가 0으로 오는 행(거래량 0)은 지표를 망가뜨리므로 버린다.
            if min(op, hi, lo, cl) <= 0 or vol <= 0:
                continue
            rows.append([
                int(r["localDate"]),
                int(round(op)), int(round(hi)), int(round(lo)), int(round(cl)), vol,
            ])
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda x: x[0])
    if not rows:
        raise RuntimeError("naver daily empty")
    return rows


def fetch_naver_quote(code):
    """네이버 현재가 시세(전일 대비 등락률) — 대시보드 기관·외국인 수급 탭과 같은 수치."""
    d = _json(f"https://m.stock.naver.com/api/stock/{code}/basic", NAVER_HDR)

    def _int(s):
        return int(round(float(str(s).replace(",", ""))))

    close = _int(d.get("closePrice"))
    cmp_ = _int(d.get("compareToPreviousClosePrice") or 0)
    pct = float(str(d.get("fluctuationsRatio") or "0").replace(",", ""))
    traded = str(d.get("localTradedAt") or "")[:10].replace("-", "")
    return {"close": close, "prev": close - cmp_, "changePct": round(pct, 2), "date": traded}


def fetch_yahoo_daily(ticker):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
           f"?interval=1d&range=2y&includePrePost=false")
    d = _json(url, YAHOO_HDR)
    res = ((d.get("chart") or {}).get("result") or [None])[0]
    if not res:
        raise RuntimeError("yahoo chart empty")
    meta = res.get("meta") or {}
    ts = res.get("timestamp") or []
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    o, h, l, c, v = q.get("open") or [], q.get("high") or [], q.get("low") or [], \
        q.get("close") or [], q.get("volume") or []
    gmt = int((res.get("meta") or {}).get("gmtoffset") or 0)
    rows = []
    for i, t in enumerate(ts):
        try:
            if c[i] is None or o[i] is None or h[i] is None or l[i] is None:
                continue
            if not (isinstance(v[i], (int, float)) and v[i] > 0):
                continue
            dt = datetime.fromtimestamp(int(t) + gmt, timezone.utc)
            rows.append([
                int(dt.strftime("%Y%m%d")),
                round(float(o[i]), 2), round(float(h[i]), 2),
                round(float(l[i]), 2), round(float(c[i]), 2), int(v[i]),
            ])
        except (IndexError, TypeError, ValueError):
            continue
    rows.sort(key=lambda x: x[0])
    if not rows:
        raise RuntimeError("yahoo daily empty")
    quote = None
    try:
        price = float(meta.get("regularMarketPrice"))
        pct = float(meta.get("regularMarketChangePercent"))
        qdate = datetime.fromtimestamp(int(meta.get("regularMarketTime")) + gmt, timezone.utc).strftime("%Y%m%d")
        prev = round(price / (1 + pct / 100.0), 2) if pct != -100 else round(price, 2)
        quote = {"close": round(price, 2), "prev": prev, "changePct": round(pct, 2), "date": qdate}
    except (TypeError, ValueError):
        quote = None
    return rows, quote


def fetch_yahoo_long(ticker):
    """Yahoo Finance 7년치 일봉 + 배당 이벤트(events=div)."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker)}"
           f"?interval=1d&range=7y&events=div&includePrePost=false")
    d = _json(url, YAHOO_HDR)
    res = ((d.get("chart") or {}).get("result") or [None])[0]
    if not res:
        raise RuntimeError("yahoo long chart empty")
    gmt = int((res.get("meta") or {}).get("gmtoffset") or 0)
    ts = res.get("timestamp") or []
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    o, h, l, c, v = q.get("open") or [], q.get("high") or [], q.get("low") or [], \
        q.get("close") or [], q.get("volume") or []
    rows = []
    for i, t in enumerate(ts):
        try:
            if c[i] is None or o[i] is None or h[i] is None or l[i] is None:
                continue
            if not (isinstance(v[i], (int, float)) and v[i] > 0):
                continue
            dt = datetime.fromtimestamp(int(t) + gmt, timezone.utc)
            rows.append([
                int(dt.strftime("%Y%m%d")), round(float(o[i]), 2), round(float(h[i]), 2),
                round(float(l[i]), 2), round(float(c[i]), 2), int(v[i]),
            ])
        except (IndexError, TypeError, ValueError):
            continue
    rows.sort(key=lambda x: x[0])
    divs = []
    for x in ((res.get("events") or {}).get("dividends") or {}).values():
        try:
            ex = datetime.fromtimestamp(int(x["date"]), timezone.utc).strftime("%Y-%m-%d")
            divs.append({"ex": ex, "dps": float(x["amount"])})
        except (KeyError, TypeError, ValueError):
            continue
    divs.sort(key=lambda x: x["ex"])
    return rows, divs


def _money(s):
    """'567.000 KRW' / '$0.250' → float."""
    if s is None:
        return None
    s = re.sub(r"[^0-9.\-]", "", str(s))
    if s in ("", "-", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_stockanalysis_dividend(finance_path):
    """StockAnalysis 배당 페이지 — 요약(infoTable)과 배당 이력(history).
    배당 페이지가 없으면(404) 무배당 종목으로 본다."""
    url = f"https://stockanalysis.com/{finance_path}/dividend/"
    try:
        page = _get(url, STOCKANALYSIS_HDR).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": True, "noDividend": True, "info": {}, "history": []}
        raise
    info = {}
    m = re.search(r"infoTable:\{([^}]*)\}", page)
    if m:
        for k, v in re.findall(r'(\w+):"([^"]*)"', m.group(1)):
            info[k] = v
    hist = []
    m2 = re.search(r"history:\[(.*?)\],chartData", page, re.S)
    if m2:
        for dt, amt, record, pay in re.findall(
                r'\{dt:"([^"]+)",amt:"([^"]+)",record:"([^"]*)",pay:"([^"]*)"\}', m2.group(1)):
            v = _money(amt)
            if v is None:
                continue
            hist.append({"ex": dt, "dps": v, "record": record or None, "pay": pay or None})
    hist.sort(key=lambda x: x["ex"])
    no_div = (not hist) and ("does not pay" in page.lower() or info.get("annual", "").strip().lower() in ("", "n/a"))
    return {"ok": True, "noDividend": bool(no_div), "info": info, "history": hist}


def merge_dividends(yf_divs, sa_div):
    """Yahoo 이력(장기) + StockAnalysis 이력(최근)을 배당락일 기준으로 합친다."""
    m = {}
    for e in (yf_divs or []):
        ex = e["ex"]
        m[ex] = {"ex": ex, "dps": float(e["dps"]), "src": ["Yahoo"]}
    for e in ((sa_div or {}).get("history") or []):
        ex = e["ex"]
        if ex in m:
            if abs(m[ex]["dps"] - e["dps"]) > max(0.0005, abs(e["dps"]) * 0.005):
                m[ex]["mismatch"] = m[ex]["dps"]
            m[ex]["dps"] = float(e["dps"])
            if "StockAnalysis" not in m[ex]["src"]:
                m[ex]["src"].append("StockAnalysis")
            if e.get("pay"):
                m[ex]["pay"] = e["pay"]
            if e.get("record"):
                m[ex]["record"] = e["record"]
        else:
            m[ex] = {"ex": ex, "dps": float(e["dps"]), "src": ["StockAnalysis"],
                     "pay": e.get("pay"), "record": e.get("record")}
    return [m[k] for k in sorted(m)]


def fetch_index_daily(ix):
    """소속 지수 일봉 [(yyyymmdd, close)] — KR: 네이버 지수 API, US: Yahoo ^IXIC."""
    if ix.get("source") == "naver":
        end = datetime.now(KST).strftime("%Y%m%d")
        start = (datetime.now(KST) - timedelta(days=INDEX_CAL_DAYS)).strftime("%Y%m%d")
        url = (f"https://m.stock.naver.com/api/chart/domestic/index/{ix['code']}/day"
               f"?startDateTime={start}&endDateTime={end}")
        arr = _json(url, NAVER_HDR)
        rows = []
        for r in arr or []:
            try:
                d = int(r.get("localDate"))
                c = float(r.get("closePrice"))
                if c > 0:
                    rows.append((d, round(c, 2)))
            except (TypeError, ValueError):
                continue
        rows.sort(key=lambda x: x[0])
        if not rows:
            raise RuntimeError("naver index empty")
        return rows
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ix['code'])}"
           f"?interval=1d&range=3y&includePrePost=false")
    d = _json(url, YAHOO_HDR)
    res = ((d.get("chart") or {}).get("result") or [None])[0]
    if not res:
        raise RuntimeError("yahoo index empty")
    gmt = int((res.get("meta") or {}).get("gmtoffset") or 0)
    ts = res.get("timestamp") or []
    cl = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    rows = []
    for i, t in enumerate(ts):
        try:
            if i >= len(cl) or cl[i] is None:
                continue
            dt = datetime.fromtimestamp(int(t) + gmt, timezone.utc)
            rows.append((int(dt.strftime("%Y%m%d")), round(float(cl[i]), 2)))
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda x: x[0])
    if not rows:
        raise RuntimeError("yahoo index empty")
    return rows


# ------------------------------------------------------------------ 분기 실적
def _strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def fetch_stockanalysis_fin(finance_path):
    """StockAnalysis 분기 재무제표 페이지에서 매출액·영업이익을 읽는다(백만 통화 단위)."""
    url = f"https://stockanalysis.com/{finance_path}/financials/?p=quarterly"
    page = _get(url, STOCKANALYSIS_HDR).decode("utf-8", "replace")
    m = re.search(r"<table[^>]*>(.*?)</table>", page, re.S)
    if not m:
        raise RuntimeError("stockanalysis table not found")
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S)
    table = {}
    for r in rows:
        cells = re.findall(r"<(?:td|th)[^>]*>(.*?)</(?:td|th)>", r, re.S)
        if not cells:
            continue
        m2 = re.search(r'class="truncate font-medium[^"]*">([^<]*)</div>', cells[0])
        label = html.unescape(m2.group(1)).strip() if m2 else _strip_tags(cells[0])
        table[label] = [_strip_tags(c) for c in cells[1:]]
    qs = table.get("Fiscal Quarter") or []
    rev = table.get("Revenue") or []
    op = table.get("Operating Income") or []
    pe = table.get("Period Ending") or []
    if not qs or not op:
        raise RuntimeError("stockanalysis rows missing")
    out = []
    n = len(qs)
    # 페이지는 최신 분기가 왼쪽 → 오래된 순(왼→오른쪽 차트)으로 뒤집는다.
    for i in range(n - 1, -1, -1):
        mq = re.match(r"Q([1-4])\s+(\d{4})", qs[i])
        if not mq:
            continue
        q, y = int(mq.group(1)), int(mq.group(2))
        end = None
        if i < len(pe):
            me = re.search(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{4})", pe[i])
            if me:
                try:
                    end = datetime.strptime(f"{me.group(1)} {me.group(2)} {me.group(3)}", "%b %d %Y").strftime("%Y-%m-%d")
                except ValueError:
                    end = None
        rv = _num(rev[i]) if i < len(rev) else None
        ov = _num(op[i]) if i < len(op) else None
        margin = round(ov / rv * 100, 2) if (rv and ov is not None and rv > 0) else None
        out.append({
            "y": y, "q": q, "end": end,
            "rev": None if rv is None else round(rv, 1),
            "op": None if ov is None else round(ov, 1),
            "m": margin,
        })
    if not out:
        raise RuntimeError("stockanalysis no quarters")
    return out


# ------------------------------------------------------------------ 기술적 지표
def sma(vals, n):
    out = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ichimoku(rows):
    """일목균형표 (9, 26, 52). 반환 배열은 '그 날짜에 그려지는' 위치 기준이 아니라
    원시값(그 날까지의 값)이며, 구름대는 i+26 위치에 그린다(선행 스팬 26일)."""
    n = len(rows)
    highs = [r[2] for r in rows]
    lows = [r[3] for r in rows]
    tenkan = [None] * n
    kijun = [None] * n
    span_a = [None] * n
    span_b = [None] * n
    for i in range(n):
        if i >= 8:
            tenkan[i] = (max(highs[i - 8:i + 1]) + min(lows[i - 8:i + 1])) / 2.0
        if i >= 25:
            kijun[i] = (max(highs[i - 25:i + 1]) + min(lows[i - 25:i + 1])) / 2.0
        if tenkan[i] is not None and kijun[i] is not None:
            span_a[i] = (tenkan[i] + kijun[i]) / 2.0
        if i >= 51:
            span_b[i] = (max(highs[i - 51:i + 1]) + min(lows[i - 51:i + 1])) / 2.0
    return tenkan, kijun, span_a, span_b


def fib_levels(rows):
    if not rows:
        return None
    hi = max(r[2] for r in rows)
    lo = min(r[3] for r in rows)
    if hi <= lo:
        return None
    levels = [{"r": r, "p": hi - (hi - lo) * r / 100.0} for r in FIB_RATIOS]
    return {"high": hi, "low": lo, "levels": levels}


def _fmt_level(r):
    return f"{r:.1f}%" if r not in (0.0, 100.0) else f"{int(r)}%"


def rsi_wilder(closes, period=14):
    """Wilder's smoothing RSI(14). 화면(JS wlRSI)과 같은 공식."""
    n = len(closes)
    out = [None] * n
    if n <= period:
        return out

    def _val(ag, al):
        if al == 0:
            return 100.0
        if ag == 0:
            return 0.0
        return 100.0 - 100.0 / (1.0 + ag / al)

    gain = 0.0
    loss = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gain += d
        else:
            loss -= d
    ag, al = gain / period, loss / period
    out[period] = _val(ag, al)
    for i in range(period + 1, n):
        d = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + (d if d > 0 else 0.0)) / period
        al = (al * (period - 1) + (-d if d < 0 else 0.0)) / period
        out[i] = _val(ag, al)
    return out


def _swing_clusters(sl, k=SWING_K, tol=SWING_TOL):
    """좌우 k봉보다 고점/저점인 스윙 피벗을 찾아 ±tol 가격대별로 묶는다."""
    n = len(sl)
    piv = []
    for i in range(k, n - k):
        hi, lo = sl[i][2], sl[i][3]
        is_h = True
        is_l = True
        for j in range(i - k, i + k + 1):
            if j == i:
                continue
            if sl[j][2] >= hi:
                is_h = False
            if sl[j][3] <= lo:
                is_l = False
        if is_h:
            piv.append((hi, "high"))
        if is_l:
            piv.append((lo, "low"))
    piv.sort(key=lambda x: x[0])
    clusters = []
    cur = None
    for p, kind in piv:
        if cur is not None and abs(p - cur["sum"] / cur["cnt"]) <= (cur["sum"] / cur["cnt"]) * tol:
            cur["sum"] += p
            cur["cnt"] += 1
            cur["highs" if kind == "high" else "lows"] += 1
        else:
            cur = {"sum": p, "cnt": 1, "highs": 1 if kind == "high" else 0, "lows": 1 if kind == "low" else 0}
            clusters.append(cur)
    return [{"price": c["sum"] / c["cnt"], "touches": c["cnt"], "highs": c["highs"], "lows": c["lows"]}
            for c in clusters]


def _sr_basis(c):
    if c["highs"] and c["lows"]:
        return f"스윙 고점 {c['highs']}회·저점 {c['lows']}회"
    if c["highs"]:
        return f"스윙 고점 {c['highs']}회"
    return f"스윙 저점 {c['lows']}회"


def swing_sr(sl, close):
    """스윙 고점·저점 클러스터로 핵심 지지(S1·S2)·저항(R1·R2)을 뽑는다.
    터치 2회 이상 클러스터를 우선하고, 부족하면 가까운 1회 클러스터로 채운다."""
    cls = _swing_clusters(sl)
    sups = sorted([c for c in cls if c["price"] < close], key=lambda c: -c["price"])
    ress = sorted([c for c in cls if c["price"] > close], key=lambda c: c["price"])

    def pick(lst):
        chosen = [c for c in lst if c["touches"] >= 2][:2]
        if len(chosen) < 2:
            ids = {id(x) for x in chosen}
            for c in lst:
                if id(c) not in ids:
                    chosen.append(c)
                    ids.add(id(c))
                if len(chosen) >= 2:
                    break
        # 가격이 현재가에 가까운 순서로 정렬 (지지는 내림차순, 저항은 오름차순)
        return sorted(chosen, key=lambda c: c["price"], reverse=(lst is sups))[:2]

    def pack(c, label):
        if c is None:
            return None
        return {
            "label": label,
            "price": round(c["price"], 2),
            "touches": c["touches"],
            "highs": c["highs"],
            "lows": c["lows"],
            "basis": _sr_basis(c),
            "gapPct": round((c["price"] / close - 1) * 100, 2),
        }

    s = pick(sups)
    r = pick(ress)
    return {
        "basis": "최근 1년(252거래일) 스윙 고점·저점 ±1.5% 클러스터 · 터치=스윙 형성 횟수",
        "s1": pack(s[0] if len(s) > 0 else None, "지지1"),
        "s2": pack(s[1] if len(s) > 1 else None, "지지2"),
        "r1": pack(r[0] if len(r) > 0 else None, "저항1"),
        "r2": pack(r[1] if len(r) > 1 else None, "저항2"),
    }


def _zone_clusters(cands, tol=ZONE_TOL):
    cs = sorted(cands, key=lambda c: c["p"])
    clusters = []
    cur = None
    for c in cs:
        if cur is not None and abs(c["p"] - cur["sum"] / cur["n"]) <= (cur["sum"] / cur["n"]) * tol:
            cur["sum"] += c["p"]
            cur["n"] += 1
            cur["items"].append(c)
        else:
            cur = {"sum": c["p"], "n": 1, "items": [c]}
            clusters.append(cur)
    out = []
    for cl in clusters:
        prices = [x["p"] for x in cl["items"]]
        types = sorted({x["type"] for x in cl["items"]})
        out.append({
            "center": sum(prices) / len(prices),
            "min": min(prices), "max": max(prices),
            "items": cl["items"], "types": types, "confluent": len(types) >= 2,
        })
    return out


def rsi_state(v):
    if v is None:
        return {"value": None, "state": "–", "note": "RSI를 계산할 데이터가 부족합니다."}
    if v < 35:
        state = "과매도"
        note = "RSI 과매도 구간 — 분할매수 비중을 1·2차에 나눠 확대, 분할매도는 반등 확인 후"
    elif v < 50:
        state = "매수 관심"
        note = "RSI 매수 관심 구간 — 분할매수 1차부터 단계적으로, 분할매도는 1차부터"
    elif v <= 65:
        state = "중립"
        note = "RSI 중립 구간 — 1차·2차 구간에 정해진 비중으로 분할"
    else:
        state = "과열 주의"
        note = "RSI 과매수 구간 — 분할매도 비중 확대, 신규 분할매수는 2차 구간부터"
    return {"value": round(v, 2), "state": state, "note": note}


def trade_zones(sl, close, ma_last, cloud, fib, sr, rsi_val):
    """지표 결합(Confluence)으로 분할매수 1·2차 / 분할매도 1·2차 참고 구간을 계산한다.
    후보: 이평선 20/60/120/200 · 구름 상·하단 · 피보나치 7레벨 · 스윙 지지/저항(S1·S2·R1·R2)."""
    cands = []
    for k in ("20", "60", "120", "200"):
        v = ma_last.get(k)
        if v is not None:
            cands.append({"p": v, "label": f"{k}일선", "type": "ma"})
    if cloud:
        cands.append({"p": cloud["top"], "label": "구름 상단", "type": "cloud"})
        cands.append({"p": cloud["bottom"], "label": "구름 하단", "type": "cloud"})
    if fib:
        for lv in fib["levels"]:
            cands.append({"p": lv["p"], "label": f"피보 {_fmt_level(lv['r'])}", "type": "fib"})
    sr_names = {"s1": "스윙 지지1", "s2": "스윙 지지2", "r1": "스윙 저항1", "r2": "스윙 저항2"}
    for key in ("s1", "s2", "r1", "r2"):
        lv = (sr or {}).get(key)
        if lv:
            cands.append({"p": lv["price"], "label": sr_names[key], "type": "sr"})
    clusters = _zone_clusters(cands)
    below = sorted([c for c in clusters if c["center"] < close], key=lambda c: -c["center"])
    above = sorted([c for c in clusters if c["center"] > close], key=lambda c: c["center"])

    def qualifies(c):
        # 지표 2개 이상(서로 다른 종류)이 겹치는 구간 또는 스윙 지지·저항(핵심 레벨)을 포함한 구간
        return c["confluent"] or any(x["type"] == "sr" for x in c["items"])

    def pick(lst, desc):
        # lst 는 현재가에 가까운 순 → 가까운 '핵심' 구간부터 최대 2개, 부족하면 가까운 나머지로 채움
        chosen = [c for c in lst if qualifies(c)][:2]
        if len(chosen) < 2:
            ids = {id(x) for x in chosen}
            for c in lst:
                if id(c) not in ids:
                    chosen.append(c)
                    ids.add(id(c))
                if len(chosen) >= 2:
                    break
        return sorted(chosen, key=lambda c: c["center"], reverse=desc)[:2]

    order = {"sr": 0, "fib": 1, "cloud": 2, "ma": 3}
    rv = 50.0 if rsi_val is None else rsi_val

    def pack(c, kind, rank):
        if c is None:
            return None
        center = c["center"]
        half = max(0.006, (center - c["min"]) / center, (c["max"] - center) / center)
        half = min(half, 0.02)
        items = sorted(c["items"], key=lambda x: (order.get(x["type"], 9), x["p"]))
        indicators = [{"label": x["label"], "price": round(x["p"], 2), "type": x["type"]} for x in items]
        if kind == "buy":
            wnote = "비중 확대" if rv < 35 else ("신규 매수 주의" if rv > 65 else "기본 비중")
        else:
            wnote = "비중 확대" if rv > 65 else ("반등 확인 후" if rv < 35 else "기본 비중")
        return {
            "kind": kind, "rank": rank,
            "center": round(center, 2),
            "lo": round(center * (1 - half), 2),
            "hi": round(center * (1 + half), 2),
            "gapPct": round((center / close - 1) * 100, 2),
            "confluent": bool(c["confluent"]),
            "count": len(items),
            "evidence": " + ".join(x["label"] for x in items),
            "indicators": indicators,
            "weightNote": wnote,
        }

    b = pick(below, True)
    s = pick(above, False)
    return {
        "basis": "지표 결합(Confluence): 스윙 지지·저항 + 피보나치 + 구름대 + 이평선(20·60·120·200) · ±1.5% 이내 겹침",
        "buy1": pack(b[0] if len(b) > 0 else None, "buy", 1),
        "buy2": pack(b[1] if len(b) > 1 else None, "buy", 2),
        "sell1": pack(s[0] if len(s) > 0 else None, "sell", 1),
        "sell2": pack(s[1] if len(s) > 1 else None, "sell", 2),
        "disclaimer": "지표 결합 기반 기술적 참고 구간이며 투자 권유가 아닙니다.",
    }


def compute_summary(item):
    """최근 1년(252거래일) 기준 현재 기술적 위치 요약 (화면 기본값과 동일)."""
    dl = item["daily"]
    rows = [[dl["d"][i], dl["o"][i], dl["h"][i], dl["l"][i], dl["c"][i], dl["v"][i]]
            for i in range(len(dl["d"]))]
    n = len(rows)
    if n < 60:
        return None
    closes = [r[4] for r in rows]
    close = closes[-1]
    ma = {str(p): sma(closes, p) for p in (20, 60, 120, 200)}
    ma_last = {k: v[-1] for k, v in ma.items()}
    gap = {k: (None if v is None else round((close / v - 1) * 100, 2)) for k, v in ma_last.items()}
    vals = [ma_last[k] for k in ("20", "60", "120", "200")]
    if all(v is not None for v in vals):
        if vals[0] > vals[1] > vals[2] > vals[3]:
            align = "정배열"
        elif vals[0] < vals[1] < vals[2] < vals[3]:
            align = "역배열"
        else:
            align = "혼조"
    else:
        align = "혼조"
    tenkan, kijun, span_a, span_b = ichimoku(rows)
    ci = n - 1 - 26  # 현재 봉에 그려진 구름 = 26일 전에 계산된 선행 스팬
    cloud = None
    if ci >= 0 and span_a[ci] is not None and span_b[ci] is not None:
        a, b = span_a[ci], span_b[ci]
        top, bot = max(a, b), min(a, b)
        pos = "위" if close > top else ("아래" if close < bot else "안")
        fut_a, fut_b = span_a[n - 1], span_b[n - 1]
        if pos == "위":
            pos_txt = "구름 위"
        elif pos == "아래":
            pos_txt = "구름 아래"
        else:
            pos_txt = "구름 안"
        cloud = {
            "spanA": round(a, 2), "spanB": round(b, 2),
            "top": round(top, 2), "bottom": round(bot, 2),
            "position": pos, "positionText": pos_txt,
            "kind": "양운" if a >= b else "음운",
            "futureKind": ("양운" if fut_a >= fut_b else "음운") if (fut_a is not None and fut_b is not None) else None,
            "tenkan": None if tenkan[n - 1] is None else round(tenkan[n - 1], 2),
            "kijun": None if kijun[n - 1] is None else round(kijun[n - 1], 2),
        }
    # 피보나치: 최근 1년 구간 고점·저점
    sl = rows[-RANGES["1y"]:]
    fl = fib_levels(sl)
    fib = None
    if fl:
        hi, lo = fl["high"], fl["low"]
        retr = (hi - close) / (hi - lo) * 100.0
        zone = None
        for a, b in zip(FIB_RATIOS, FIB_RATIOS[1:]):
            if a <= retr <= b:
                zone = f"{_fmt_level(a)} ~ {_fmt_level(b)}"
                break
        fib = {
            "basis": "최근 1년(252거래일)",
            "high": hi, "low": lo,
            "retrPct": round(retr, 2),
            "zone": zone,
            "levels": [{"r": lv["r"], "p": round(lv["p"], 2)} for lv in fl["levels"]],
        }
    # 지지·저항: 이동평균·구름 상/하단·피보나치 레벨 중 현재가에 가장 가까운 것
    cands = []
    for k in ("20", "60", "120", "200"):
        if ma_last[k] is not None:
            cands.append((ma_last[k], f"{k}일선"))
    if cloud:
        cands.append((cloud["top"], "구름 상단"))
        cands.append((cloud["bottom"], "구름 하단"))
    if fib:
        for lv in fib["levels"]:
            cands.append((lv["p"], f"피보나치 {_fmt_level(lv['r'])}"))
    sups = [c for c in cands if c[0] < close]
    ress = [c for c in cands if c[0] > close]
    support = None
    resistance = None
    if sups:
        p, lab = max(sups, key=lambda x: x[0])
        support = {"price": round(p, 2), "label": lab, "gapPct": round((p / close - 1) * 100, 2)}
    if ress:
        p, lab = min(ress, key=lambda x: x[0])
        resistance = {"price": round(p, 2), "label": lab, "gapPct": round((p / close - 1) * 100, 2)}
    # RSI(14) · 스윙 지지·저항 · 분할매매 참고 구간 (화면 기본값 1년 범위와 동일)
    rsi_arr = rsi_wilder(closes, 14)
    rsi_info = rsi_state(rsi_arr[-1])
    sr = swing_sr(sl, close)
    zones = trade_zones(sl, close, ma_last, cloud, fib, sr, rsi_arr[-1])
    return {
        "basis": "최근 1년(252거래일)",
        "close": close,
        "ma": {k: (None if v is None else round(v, 2)) for k, v in ma_last.items()},
        "maGapPct": gap,
        "align": align,
        "ichimoku": cloud,
        "fib": fib,
        "support": support,
        "resistance": resistance,
        "rsi": rsi_info,
        "swingSR": sr,
        "zones": zones,
    }


# ------------------------------------------------------------------ 아이템 조립
def _quarter_label(country, y, q):
    # KR: '2026 Q3' / US(NVDA, 1월 결산): 'FY27 Q3'
    if country == "US":
        return f"FY{str(y)[2:]} Q{q}", f"{str(y)[2:]}Q{q}"
    return f"{y} Q{q}", f"{str(y)[2:]}Q{q}"


def _pack_daily(rows):
    return {
        "d": [r[0] for r in rows],
        "o": [r[1] for r in rows],
        "h": [r[2] for r in rows],
        "l": [r[3] for r in rows],
        "c": [r[4] for r in rows],
        "v": [r[5] for r in rows],
    }


# ------------------------------------------------------------------ 분기 주가·배당
def _dparse(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def _quarter_end_kr(y, q):
    return f"{y}-{'03-31' if q == 1 else ('06-30' if q == 2 else ('09-30' if q == 3 else '12-31'))}"


def build_quarterly(cfg, item, long_rows, div_events, sa_div):
    """20분기 실적 + 분기 말 종가 + 분기별 배당(DPS, 배당락일 귀속) + 배당 요약."""
    country = cfg.get("country", "KR")
    fin = item.get("financials") or []
    if not fin or not long_rows:
        return None, None
    dates = [r[0] for r in long_rows]

    def close_at(end_date):
        ed = int(end_date.replace("-", ""))
        idx = bisect.bisect_right(dates, ed) - 1
        if idx < 0:
            return None, None
        d0 = datetime.strptime(str(dates[idx]), "%Y%m%d").date()
        if (_dparse(end_date) - d0).days > 14:
            return None, None
        return long_rows[idx][4], str(dates[idx])

    quarters = []
    for f in fin:
        if not f.get("end"):
            continue
        quarters.append({
            "label": f["label"], "short": f["short"], "end": f["end"],
            "y": f["y"], "q": f["q"], "op": f.get("op"), "fromFin": True,
        })
    if not quarters:
        return None, None

    last = fin[-1]
    prev = fin[-2] if len(fin) > 1 else None
    ny, nq = last["y"], last["q"] + 1
    if nq > 4:
        nq, ny = 1, ny + 1
    if country == "US" and prev and prev.get("end"):
        step = (_dparse(last["end"]) - _dparse(prev["end"])).days
        next_end = (_dparse(last["end"]) + timedelta(days=step)).strftime("%Y-%m-%d")
    else:
        next_end = _quarter_end_kr(ny, nq)
    nlabel, nshort = _quarter_label(country, ny, nq)
    last_price_date = str(long_rows[-1][0])
    has_div_next = any(last["end"] < e["ex"] <= next_end for e in div_events)
    include_next = has_div_next or (last_price_date > str(last["end"]).replace("-", ""))
    if include_next:
        quarters.append({
            "label": nlabel, "short": nshort, "end": next_end,
            "y": ny, "q": nq, "op": None, "fromFin": False,
        })

    # 각 분기 주가: 분기 말(마지막 거래일) 종가. 실적 미발표 분기는 최근 종가.
    for q in quarters:
        if q["fromFin"]:
            p, pd = close_at(q["end"])
            q["price"], q["priceDate"] = p, pd
            q["partial"] = False
        else:
            q["price"] = long_rows[-1][4]
            q["priceDate"] = last_price_date
            gap_days = (_dparse(q["end"]) - datetime.strptime(last_price_date, "%Y%m%d").date()).days
            q["partial"] = gap_days > 5

    # 배당 귀속: 배당락일이 (직전 분기 말, 해당 분기 말] 안에 있는 분기
    for i, q in enumerate(quarters):
        if i == 0:
            if country == "US" and len(fin) > 1:
                step = (_dparse(fin[1]["end"]) - _dparse(fin[0]["end"])).days
                q["_start"] = (_dparse(q["end"]) - timedelta(days=step)).strftime("%Y-%m-%d")
            else:
                y0, q0 = q["y"], q["q"] - 1
                if q0 < 1:
                    q0, y0 = 4, y0 - 1
                q["_start"] = _quarter_end_kr(y0, q0)
        else:
            q["_start"] = quarters[i - 1]["end"]
    for q in quarters:
        q["dps"] = None
        q["divEvents"] = []
    for e in sorted(div_events, key=lambda x: x["ex"]):
        for q in quarters:
            if q["_start"] < e["ex"] <= q["end"]:
                q["divEvents"].append({"ex": e["ex"], "dps": e["dps"]})
                break
    for q in quarters:
        if q["divEvents"]:
            tot = sum(x["dps"] for x in q["divEvents"])
            q["dps"] = (round(tot, 4) if country == "US" else int(round(tot)))
        q.pop("_start", None)

    # 배당 요약 — 최근 1년 합계는 기준일 직전 365일 안에 배당락된 이력 기준
    last_obj = item.get("last") or {}
    try:
        asof_d = datetime.strptime(str(last_obj.get("date")), "%Y%m%d").date()
    except ValueError:
        asof_d = datetime.now(KST).date()
    asof_s = asof_d.strftime("%Y-%m-%d")
    ttm_start = (asof_d - timedelta(days=TTM_DAYS)).strftime("%Y-%m-%d")
    evs = [e for e in div_events if ttm_start < e["ex"] <= asof_s]
    ttm = sum(e["dps"] for e in evs)
    close = last_obj.get("close")
    ttm_r = (round(ttm, 4) if country == "US" else int(round(ttm)))
    yield_pct = round(ttm / close * 100, 2) if (close and ttm > 0) else 0.0
    if not div_events:
        freq = "무배당"
    elif len(evs) >= 4:
        freq = "분기배당"
    elif len(evs) == 3:
        freq = "분기배당(3회)"
    elif len(evs) == 2:
        freq = "반기배당"
    elif len(evs) == 1:
        freq = "연배당"
    else:
        freq = "최근 1년 배당 없음"
    sa_info = (sa_div or {}).get("info") or {}
    out_events = []
    for e in sorted(div_events, key=lambda x: x["ex"]):
        out_events.append({
            "ex": e["ex"], "dps": e["dps"], "pay": e.get("pay"),
            "src": "+".join(e.get("src") or []),
        })
    dividend = {
        "status": "무배당" if not div_events else "지급",
        "frequency": freq,
        "ttmDps": ttm_r,
        "ttmCount": len(evs),
        "yieldPct": yield_pct,
        "close": close,
        "asOf": asof_s,
        "ttmEvents": [{"ex": e["ex"], "dps": (round(e["dps"], 4) if country == "US" else int(round(e["dps"])))} for e in evs],
        "latest": ({"ex": out_events[-1]["ex"], "dps": out_events[-1]["dps"]} if out_events else None),
        "saInfo": {
            "annual": _money(sa_info.get("annual")),
            "yield": _money(sa_info.get("yield")),
            "frequency": sa_info.get("frequency"),
        },
        "source": "Yahoo Finance 배당 이력(events=div) + StockAnalysis 배당 내역 교차확인",
        "events": out_events,
    }
    quarterly = {
        "basis": "분기 말 종가(각 분기 마지막 거래일 종가) · 배당은 배당락일(ex-date) 귀속 분기",
        "priceSource": ("Yahoo Finance 일봉" if country == "US" else "네이버 증권 일봉"),
        "divSource": "Yahoo Finance 배당 이력 + StockAnalysis 배당 내역",
        "partialLast": bool(quarters and quarters[-1].get("partial")),
        "items": quarters,
    }
    return quarterly, dividend


def build_item(cfg, prev_item, do_fin, index_data=None):
    country = cfg.get("country", "KR")
    item = {
        "id": cfg["id"],
        "name": cfg["name"],
        "ticker": cfg["ticker"],
        "market": cfg.get("market", ""),
        "country": country,
        "currency": cfg.get("currency", "KRW"),
        "unit": "백만원" if country == "KR" else "백만 USD",
        "financeLabel": cfg.get("financeLabel", ""),
        "note": cfg.get("note", ""),
        "priceUrl": cfg.get("priceUrl", ""),
        "financeUrl": cfg.get("financeUrl", ""),
    }
    errors = []

    # --- 주가 일봉 ---
    try:
        if cfg.get("quote") == "yahoo":
            rows, quote = fetch_yahoo_daily(cfg["quoteCode"])
        else:
            rows = fetch_naver_daily(cfg["quoteCode"])
            quote = fetch_naver_quote(cfg["quoteCode"])
        rows = rows[-620:]  # 약 2.5년치까지만 보관
        daily = _pack_daily(rows)
        last = {
            "date": str(rows[-1][0]),
            "close": rows[-1][4],
            "prev": rows[-2][4] if len(rows) > 1 else rows[-1][4],
        }
        # 현재가 시세가 일봉 마지막 날짜와 같으면 시세 API의 전일 대비를 쓴다(다른 탭과 동일 기준).
        if quote and quote.get("date") == str(rows[-1][0]) and quote.get("close"):
            last = {
                "date": str(rows[-1][0]),
                "close": quote["close"],
                "prev": quote["prev"],
                "changePct": quote["changePct"],
            }
        else:
            last["changePct"] = round((last["close"] / last["prev"] - 1) * 100, 2) if last["prev"] else None
        item["daily"] = daily
        item["last"] = last
    except Exception as e:  # 이전 데이터가 있으면 그대로 유지
        errors.append(f"price:{e}")
        if prev_item and prev_item.get("daily"):
            item["daily"] = prev_item["daily"]
            item["last"] = prev_item.get("last")
            item["stalePrice"] = True

    # --- 분기 실적 ---
    fin = None
    if not do_fin and prev_item and prev_item.get("financials"):
        fin = prev_item["financials"]
    if fin is None:
        try:
            raw = fetch_stockanalysis_fin(cfg["financePath"])
            fin = []
            for q in raw:
                label, short = _quarter_label(country, q["y"], q["q"])
                ev = {
                    "y": q["y"], "q": q["q"], "label": label, "short": short,
                    "end": q["end"], "rev": q["rev"], "op": q["op"], "m": q["m"],
                }
                ev["rev"] = _round(ev["rev"], country)
                ev["op"] = _round(ev["op"], country)
                fin.append(ev)
        except Exception as e:
            errors.append(f"fin:{e}")
            if prev_item and prev_item.get("financials"):
                fin = prev_item["financials"]
                item["staleFinance"] = True
    if fin:
        item["financials"] = fin

    # --- 장기 일봉 · 분기별 주가 · 배당금 ---
    long_rows = None
    yf_divs = []
    try:
        if cfg.get("quote") == "yahoo":
            long_rows, yf_divs = fetch_yahoo_long(cfg["quoteCode"])
        else:
            long_rows = fetch_naver_daily(cfg["quoteCode"], cal_days=QUARTER_CAL_DAYS)
            yq = cfg.get("yahooQuote")
            if yq:
                try:
                    _, yf_divs = fetch_yahoo_long(yq)
                except Exception as e:
                    errors.append(f"ydiv:{e}")
    except Exception as e:
        errors.append(f"longprice:{e}")
        long_rows = None

    sa_div = None
    try:
        sa_div = fetch_stockanalysis_dividend(cfg["financePath"])
    except Exception as e:
        errors.append(f"div:{e}")

    if long_rows and item.get("daily") and item.get("financials") and sa_div is not None:
        try:
            div_events = merge_dividends(yf_divs, sa_div)
            qz, dsum = build_quarterly(cfg, item, long_rows, div_events, sa_div)
            if qz:
                item["quarterly"] = qz
            if dsum:
                item["dividend"] = dsum
        except Exception as e:
            errors.append(f"quarterly:{e}")
            if prev_item:
                if prev_item.get("quarterly"):
                    item["quarterly"] = prev_item["quarterly"]
                if prev_item.get("dividend"):
                    item["dividend"] = prev_item["dividend"]
    elif prev_item:
        if prev_item.get("quarterly"):
            item["quarterly"] = prev_item["quarterly"]
        if prev_item.get("dividend"):
            item["dividend"] = prev_item["dividend"]

    # --- 소속 지수 일봉 (종목 일봉 날짜와 inner join) ---
    if item.get("daily") and cfg.get("index") and index_data:
        ix = cfg["index"]
        rows_i = index_data.get(ix["code"]) or []
        if rows_i:
            mp = {d: c for d, c in rows_i}
            ds, cs = [], []
            for d in item["daily"]["d"]:
                if d in mp:
                    ds.append(d)
                    cs.append(mp[d])
            if len(ds) >= 30 and len(ds) >= len(item["daily"]["d"]) * 0.8:
                item["index"] = {
                    "code": ix["code"], "label": ix.get("label", ix["code"]),
                    "source": ix.get("source", ""), "d": ds, "c": cs,
                }

    # --- 기술적 요약 ---
    if item.get("daily"):
        try:
            item["tech"] = compute_summary(item)
        except Exception as e:
            errors.append(f"tech:{e}")
            if prev_item and prev_item.get("tech"):
                item["tech"] = prev_item["tech"]
    if errors:
        item["errors"] = errors
    return item


def update(quiet=False, respect_ttl=False, force=False, force_fin=False,
           ttl_min=DEFAULT_TTL_MIN):
    cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
    items_cfg = cfg.get("items") or []
    prev = {}
    if os.path.exists(OUT_PATH):
        try:
            prev = json.load(open(OUT_PATH, encoding="utf-8"))
        except Exception:
            prev = {}
    prev_by_id = {it.get("id"): it for it in (prev.get("items") or []) if it.get("id")}
    want_ids = [it["id"] for it in items_cfg]

    if not force and respect_ttl and prev.get("items"):
        age_min = 1e9
        try:
            stamp = datetime.strptime(prev.get("updatedAt", ""), "%Y-%m-%d %H:%M").replace(tzinfo=KST)
            age_min = (datetime.now(KST) - stamp).total_seconds() / 60.0
        except ValueError:
            pass
        if age_min < ttl_min and set(want_ids) <= set(prev_by_id):
            if not quiet:
                print(f"[skip] watchlist_data.json 최근 갱신 {age_min:.0f}분 전 → {ttl_min}분 TTL 유지")
            return prev

    # 분기 실적 캐시 판단 (종목별로 financials 가 없으면 받는다)
    fin_age_h = 1e9
    try:
        fstamp = datetime.strptime(prev.get("finUpdatedAt", ""), "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        fin_age_h = (datetime.now(KST) - fstamp).total_seconds() / 3600.0
    except ValueError:
        pass
    fin_fresh = (not force and not force_fin) and fin_age_h < FIN_TTL_HOURS
    try:
        watch_mtime = os.path.getmtime(CONFIG_PATH)
        prev_mtime = os.path.getmtime(OUT_PATH) if os.path.exists(OUT_PATH) else 0
        if watch_mtime > prev_mtime:
            fin_fresh = False
    except OSError:
        pass

    t0 = time.time()
    # 소속 지수 일봉은 종목별로 같은 지수를 공유하므로 한 번만 받는다.
    index_data = {}
    for c in items_cfg:
        ix = c.get("index")
        if not ix or not ix.get("code"):
            continue
        code = ix["code"]
        if code in index_data:
            continue
        try:
            index_data[code] = fetch_index_daily(ix)
        except Exception as e:
            index_data[code] = []
            print(f"[warn] index {code} 수집 실패: {e}")

    results = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = []
        for c in items_cfg:
            p = prev_by_id.get(c["id"])
            need_fin = (not fin_fresh) or (not (p and p.get("financials")))
            futs.append(ex.submit(build_item, c, p, need_fin, index_data))
        for f in futs:
            results.append(f.result())

    ok = [it for it in results if it.get("daily")]
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    out = {
        "updatedAt": now,
        "finUpdatedAt": now if (not fin_fresh) else prev.get("finUpdatedAt", now),
        "sources": {
            "priceKR": "네이버 증권 일봉 API (m.stock.naver.com)",
            "priceUS": "Yahoo Finance chart API",
            "finance": "StockAnalysis 분기 재무제표 (KR 연결 기준 · NVDA는 회계연도 1월 결산)",
            "quarterlyPrice": "분기 말 종가 — KR 네이버 증권 장기 일봉(6.5년) · US Yahoo Finance 장기 일봉",
            "dividend": "Yahoo Finance 배당 이력(events=div) + StockAnalysis 배당 내역 교차확인",
            "index": "KOSPI·KOSDAQ 네이버 증권 지수 일봉 · NASDAQ Yahoo Finance ^IXIC 일봉",
        },
        "items": results,
    }
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT_PATH)
    if not quiet:
        errs = [(it["id"], it.get("errors")) for it in results if it.get("errors")]
        print(f"[ok] watchlist_data.json: {len(ok)}/{len(results)}종목 · {now} KST · "
              f"{os.path.getsize(OUT_PATH) / 1024:.0f}KB · {time.time() - t0:.1f}s")
        if errs:
            print("[warn] 일부 수집 실패(이전 값 유지):", errs)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--respect-ttl", action="store_true",
                    help=f"최근 {DEFAULT_TTL_MIN}분 안에 갱신됐으면 건너뛴다(정기 자동화용)")
    ap.add_argument("--force", action="store_true", help="TTL·실적 캐시 무시하고 전부 새로 받기")
    ap.add_argument("--force-fin", action="store_true", help="분기 실적만 새로 받기")
    ap.add_argument("--ttl-min", type=int, default=DEFAULT_TTL_MIN)
    args = ap.parse_args()
    update(quiet=False, respect_ttl=args.respect_ttl, force=args.force,
           force_fin=args.force_fin, ttl_min=args.ttl_min)


if __name__ == "__main__":
    main()
