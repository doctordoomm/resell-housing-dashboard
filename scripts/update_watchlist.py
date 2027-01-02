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
import html
import json
import os
import re
import sys
import time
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
def fetch_naver_daily(code):
    end = datetime.now(KST).strftime("%Y%m%d")
    start = (datetime.now(KST) - timedelta(days=DAILY_CAL_DAYS)).strftime("%Y%m%d")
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


def build_item(cfg, prev_item, do_fin):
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
    results = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = []
        for c in items_cfg:
            p = prev_by_id.get(c["id"])
            need_fin = (not fin_fresh) or (not (p and p.get("financials")))
            futs.append(ex.submit(build_item, c, p, need_fin))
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
