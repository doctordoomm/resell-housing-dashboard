#!/usr/bin/env python3
"""전체 차트용 시계열(1시간·일·주·월봉)을 모아 data.json 의 chartsFull 에 넣는다.

화면의 전체 차트 모달은 5/20/50/100/200 이동평균선을 켜고 끌 수 있어야 하므로
200기간 이동평균이 그려질 만큼의 봉을 확보해 둔다.

데이터 출처
- 1시간봉 : Yahoo Finance chart API (interval=60m, range=3mo)
            · 네이버 분봉 API 는 최근 6거래일(3,810봉)까지만 주고 시가·고가·저가가 비어 있어
              200시간선을 그릴 수 없어 쓰지 않는다.
- 일/주/월봉: 네이버 증권 공개 API
            · 일봉  m.stock.naver.com/api/chart/domestic/item/{code}/day
            · 주/월봉 api.finance.naver.com/siseJson.naver?timeframe=week|month

용량
- 봉 하나를 [날짜, 시, 고, 저, 종, 거래량] 그대로 담으면 종목당 수십 KB 가 되어
  data.json 이 감당하지 못한다. 그래서 시계열을 열(column) 단위 델타로 압축해 담는다.
    d0 : 첫 봉 날짜(일/주/월: YYYYMMDD, 1시간: YYYYMMDDHH)
    dd : 직전 봉과의 날짜 차이
    c  : 종가(첫 값만 절대값, 이후는 직전 종가 대비 차이)
    o/h/l : 그 봉 종가 대비 시가/고가/저가 차이
    v  : 거래량(첫 값만 절대값, 이후는 직전 봉 대비 차이)
- 화면(JS)의 decodeSeries() 가 같은 규칙으로 되돌린다.
"""

import concurrent.futures
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://stock.naver.com/",
}
YHDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 남겨 둘 봉 수 (200기간 이동평균 + 화면에서 스크롤해 볼 여유)
BARS = {"hour": 220, "day": 280, "week": 210, "month": 210}
# 주/월봉은 분 단위로 바뀌지 않으므로 일정 시간마다만 새로 받는다.
WEEK_TTL_MIN = 60
MONTH_TTL_MIN = 180


def _get(url, hdr, timeout=25):
    req = urllib.request.Request(url, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_json(url, hdr=HDR, timeout=25):
    return json.loads(_get(url, hdr, timeout).decode("utf-8"))


def rounded(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------- 1시간봉 (Yahoo)
def yahoo_symbol(code, market):
    return f"{code}.{'KS' if (market or '').upper() == 'KOSPI' else 'KQ'}"


def fetch_hour(code, market):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{yahoo_symbol(code, market)}?interval=60m&range=3mo")
    res = None
    for attempt in range(2):
        try:
            d = fetch_json(url, YHDR, timeout=25)
            got = (d.get("chart") or {}).get("result") or []
            if got:
                res = got[0]
                break
        except Exception:
            if attempt:
                raise
    if not res:
        return []
    ts = res.get("timestamp") or []
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    o = q.get("open") or []
    h = q.get("high") or []
    l = q.get("low") or []
    c = q.get("close") or []
    v = q.get("volume") or []
    gmt = int((res.get("meta") or {}).get("gmtoffset") or 32400)
    rows = []
    for i, t in enumerate(ts):
        try:
            if c[i] is None or not v[i]:
                continue  # 거래량 0(종가 단일가 스냅샷)봉은 버린다
            dt = datetime.fromtimestamp(int(t) + gmt, timezone.utc)
            rows.append((int(dt.strftime("%Y%m%d%H")),
                         rounded(o[i] if o[i] is not None else c[i]),
                         rounded(h[i] if h[i] is not None else c[i]),
                         rounded(l[i] if l[i] is not None else c[i]),
                         rounded(c[i]), int(v[i])))
        except (IndexError, TypeError, ValueError):
            continue
    rows.sort(key=lambda r: r[0])
    return rows[-BARS["hour"]:]


# ------------------------------------------------------------------ 일봉 (네이버)
def fetch_day(code, days=470):
    now = datetime.now(KST)
    start = (now - timedelta(days=days)).strftime("%Y%m%d")
    end = now.strftime("%Y%m%d")
    rows = fetch_json(
        f"https://m.stock.naver.com/api/chart/domestic/item/{code}/day"
        f"?startDateTime={start}&endDateTime={end}")
    out = []
    for r in rows or []:
        if not r.get("closePrice") or not r.get("localDate"):
            continue
        out.append((int(r["localDate"]), rounded(r.get("openPrice")), rounded(r.get("highPrice")),
                    rounded(r.get("lowPrice")), rounded(r["closePrice"]),
                    int(float(r.get("accumulatedTradingVolume") or 0))))
    out.sort(key=lambda r: r[0])
    return out[-BARS["day"]:]


# --------------------------------------------------------------- 주/월봉 (네이버)
_SISE_ROW = re.compile(
    r'\["(\d{8})",\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+)')


def fetch_sise(code, timeframe, start):
    end = datetime.now(KST).strftime("%Y%m%d")
    url = (f"https://api.finance.naver.com/siseJson.naver?symbol={code}"
           f"&requestType=1&startTime={start}&endTime={end}&timeframe={timeframe}")
    text = _get(url, {**HDR, "Referer": "https://finance.naver.com/"}).decode("utf-8", "replace")
    rows = []
    for m in _SISE_ROW.finditer(text):
        rows.append((int(m.group(1)), rounded(m.group(2)), rounded(m.group(3)),
                     rounded(m.group(4)), rounded(m.group(5)), int(float(m.group(6)))))
    rows.sort(key=lambda r: r[0])
    return rows


def fetch_week(code):
    # 200주선 + 여유 → 5년치(약 260주)
    start = (datetime.now(KST) - timedelta(days=365 * 5 + 60)).strftime("%Y%m%d")
    return fetch_sise(code, "week", start)[-BARS["week"]:]


def fetch_month(code):
    # 200개월선 → 18년치(상장 초기 종목은 있는 만큼)
    start = (datetime.now(KST) - timedelta(days=365 * 18 + 60)).strftime("%Y%m%d")
    return fetch_sise(code, "month", start)[-BARS["month"]:]


# ------------------------------------------------------------------ 압축 인코딩
def encode_series(tf, rows, limit=None):
    """[(date, o, h, l, c, v), ...] → 화면용 델타 압축 dict."""
    # 값이 비었거나 0 인 봉(데이터 구멍)은 차트를 망가뜨리므로 버린다.
    rows = [r for r in (rows or []) if min(r[1], r[2], r[3], r[4]) > 0 and r[5] >= 0]
    if not rows:
        return None
    rows = rows[-limit:] if limit else rows
    if len(rows) < 2:
        return None
    ds = [r[0] for r in rows]
    prev_c = rows[0][4]
    prev_v = rows[0][5]
    dd, oo, hh, ll, cc, vv = [], [], [], [], [], []
    for i, (d, op, hi, lo, cl, vol) in enumerate(rows):
        if i:
            dd.append(d - ds[i - 1])
            cc.append(cl - prev_c)
            vv.append(vol - prev_v)
        else:
            cc.append(cl)
            vv.append(vol)
        oo.append(op - cl)
        hh.append(hi - cl)
        ll.append(lo - cl)
        prev_c, prev_v = cl, vol
    return {"tf": tf, "n": len(rows), "d0": ds[0], "dd": dd,
            "o": oo, "h": hh, "l": ll, "c": cc, "v": vv}


def decode_series(s):
    """encode_series 의 역변환(검증·테스트용)."""
    out = []
    date = s["d0"]
    prev_c = prev_v = 0
    for i in range(s["n"]):
        if i:
            date += s["dd"][i - 1]
        c = s["c"][i] if i == 0 else prev_c + s["c"][i]
        v = s["v"][i] if i == 0 else prev_v + s["v"][i]
        out.append([date, c + s["o"][i], c + s["h"][i], c + s["l"][i], c, v])
        prev_c, prev_v = c, v
    return out


# ------------------------------------------------------------------ 수집
def collect_for(code, market, want):
    """want: {'hour','day','week','month'} 중 새로 받을 것."""
    res = {}
    getters = {"hour": lambda: fetch_hour(code, market), "day": lambda: fetch_day(code),
               "week": lambda: fetch_week(code), "month": lambda: fetch_month(code)}
    for tf in want:
        try:
            enc = encode_series(tf, getters[tf](), BARS[tf])
            if enc:
                res[tf] = enc
        except Exception:
            pass
    return code, res


def _age_min(meta, key):
    stamp = (meta or {}).get(key) or ""
    try:
        return (datetime.now(KST) - datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
                ).total_seconds() / 60
    except ValueError:
        return 1e9


def collect_full(data, quiet=True, force=False):
    """data 의 stocks·breakout 종목 전체에 대해 chartsFull 을 갱신한다."""
    meta = data.get("chartsFullMeta") or {}
    want = {"hour", "day"}
    if force or _age_min(meta, "weekAt") > WEEK_TTL_MIN:
        want.add("week")
    if force or _age_min(meta, "monthAt") > MONTH_TTL_MIN:
        want.add("month")
    want = [tf for tf in ("hour", "day", "week", "month") if tf in want]

    targets = {}
    for key in ("stocks", "breakout"):
        for it in ((data.get(key) or {}).get("items") or []):
            code = it.get("code")
            if code:
                targets.setdefault(code, it.get("market") or "KOSPI")

    prev = data.get("chartsFull") or {}
    out = {}
    partial = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for code, got in ex.map(lambda kv: collect_for(kv[0], kv[1], want), targets.items()):
            merged = dict(prev.get(code) or {})
            merged.update({k: v for k, v in got.items() if v})
            if merged:
                out[code] = merged
            if len(got) < len(want):
                partial += 1

    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    new_meta = dict(meta)
    new_meta["at"] = now
    if "week" in want:
        new_meta["weekAt"] = now
    if "month" in want:
        new_meta["monthAt"] = now
    data["chartsFull"] = out
    data["chartsFullMeta"] = new_meta
    if not quiet:
        print(f"[ok] chartsFull: {len(out)}종목 (받은 구간={want}, 실패={partial})")
    return out


if __name__ == "__main__":
    data = json.load(open(os.path.join(ROOT, "data.json"), encoding="utf-8"))
    import time
    t0 = time.time()
    out = collect_full(data, quiet=False, force=True)
    size = sum(len(json.dumps(v, separators=(",", ":"))) for v in out.values())
    print(f"[info] {time.time() - t0:.1f}s, chartsFull raw {size / 1024 / 1024:.2f}MB")
    code = sorted(out)[0]
    for tf, s in out[code].items():
        rows = decode_series(s)
        print(code, tf, "n=", s["n"], "first", rows[0], "last", rows[-1])
