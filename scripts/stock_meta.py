#!/usr/bin/env python3
"""종목 부가정보(업종·테마·기업개요) 수집 도우미.

네이버 증권 공개 API만 사용한다(외부 패키지 없음).
- 업종·기업개요: stock.naver.com/api/domestic/detail/{code}/detail
    · upJongName  : 업종명
    · comment1~3  : 기업개요 문장(설립·주요 사업·최근 동향)
- 테마: m.stock.naver.com/api/stocks/theme (테마 목록) + /{no} (테마별 종목)
    테마-종목 매핑은 자주 바뀌지 않으므로 scripts/theme_map.json 에 캐시하고
    7일이 지났을 때만 다시 만든다(하루 두 번 도는 갱신에서 호출 수를 줄이기 위함).
"""

import concurrent.futures
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://stock.naver.com/",
}
HERE = os.path.dirname(os.path.abspath(__file__))
THEME_PATH = os.path.join(HERE, "theme_map.json")
THEME_TTL_DAYS = 7
THEME_LIST_URL = "https://m.stock.naver.com/api/stocks/theme?page={page}&pageSize=100"
THEME_DETAIL_URL = "https://m.stock.naver.com/api/stocks/theme/{no}?page={page}&pageSize=100"
DETAIL_URL = "https://stock.naver.com/api/domestic/detail/{code}/detail?codeType=KRX"


def fetch_json(url, timeout=15):
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ------------------------------------------------------------------ 테마 맵
def _theme_groups():
    groups, page = [], 1
    while True:
        d = fetch_json(THEME_LIST_URL.format(page=page))
        rows = d.get("groups") or []
        groups.extend(rows)
        if not rows or len(groups) >= int(d.get("totalCount") or 0) or page > 10:
            break
        page += 1
    return groups


def _theme_stocks(no):
    codes, page = [], 1
    while True:
        try:
            d = fetch_json(THEME_DETAIL_URL.format(no=no, page=page))
        except Exception:
            break
        rows = d.get("stocks") or []
        for s in rows:
            c = s.get("itemCode")
            if c:
                codes.append(c)
        if not rows or len(codes) >= int(d.get("totalCount") or 0) or page > 5:
            break
        page += 1
    return codes


def build_theme_map(verbose=False):
    groups = _theme_groups()
    mapping = {}
    per_theme = []

    def work(g):
        return g.get("name", ""), int(g.get("totalCount") or 0), _theme_stocks(g.get("no"))

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for name, size, codes in ex.map(work, groups):
            if not name:
                continue
            per_theme.append((name, len(codes)))
            for c in codes:
                lst = mapping.setdefault(c, [])
                if name not in lst:
                    lst.append((size or len(codes), name))

    # 테마 종목 수가 적을수록 그 종목만의 좁은(구체적인) 테마 → 앞에 노출
    mapping = {c: [n for _, n in sorted(v, key=lambda x: (x[0], x[1]))]
               for c, v in mapping.items()}

    payload = {
        "builtAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "themeCount": len(per_theme),
        "map": mapping,
    }
    with open(THEME_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    if verbose:
        print(f"[ok] theme map built: {len(per_theme)}개 테마, {len(mapping)}종목")
    return payload


def load_theme_map(verbose=False):
    payload = None
    if os.path.exists(THEME_PATH):
        try:
            payload = json.load(open(THEME_PATH, encoding="utf-8"))
        except Exception:
            payload = None
    if payload and payload.get("map"):
        built = payload.get("builtAt") or ""
        try:
            age = datetime.now(KST) - datetime.strptime(built, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        except ValueError:
            age = timedelta(days=THEME_TTL_DAYS + 1)
        if age < timedelta(days=THEME_TTL_DAYS):
            return payload["map"]
    try:
        return build_theme_map(verbose=verbose)["map"]
    except Exception as e:
        if verbose:
            print(f"[warn] theme map build failed: {e}")
        return (payload or {}).get("map", {})


def themes_for(code, theme_map=None):
    m = theme_map if theme_map is not None else load_theme_map()
    out = []
    for name in (m.get(code) or [])[:3]:
        out.append(name if len(name) <= 16 else name[:15].rstrip() + "…")
    return out


# ------------------------------------------------------- 업종·기업개요
def fetch_detail(code):
    try:
        return fetch_json(DETAIL_URL.format(code=code), timeout=12) or {}
    except Exception:
        return {}


def summarize_business(detail):
    """기업개요 문장 중 '무슨 사업을 하는 회사인지'를 1~2줄로 정리한다."""
    c1 = (detail.get("comment1") or "").strip()
    c2 = (detail.get("comment2") or "").strip()
    c3 = (detail.get("comment3") or "").strip()
    order = [c2, c1, c3] if c2 else [c1, c3, c2]
    text = ""
    for part in order:
        if not part:
            continue
        if not text:
            text = part
        elif len(text) < 80:
            text = text + " " + part
        else:
            break
    text = text.replace("동사는", "이 회사는").replace("동사가", "이 회사가")
    text = text.replace("동사", "이 회사")
    if len(text) > 160:
        text = text[:158].rstrip() + "…"
    return text


def fetch_profile(code, theme_map=None):
    d = fetch_detail(code)
    return {
        "industry": (d.get("upJongName") or "").strip(),
        "desc": summarize_business(d),
        "themes": themes_for(code, theme_map),
    }


# ---------------------------------------------------------------- 일봉 차트
CHART_BARS = 90


def _ma(vals, n, i):
    if i + 1 < n:
        return None
    return sum(vals[i - n + 1:i + 1]) / n


def chart_payload(rows, bars=CHART_BARS):
    """네이버 일봉 응답(오름차순)에서 최근 bars개 캔들 + 20/60/120 이동평균을 만든다.

    candles: [[YYMMDD, 시가, 고가, 저가, 종가, 거래량], ...] (과거 → 최근)
    ma20/ma60/ma120: 같은 구간의 이동평균(계산 불가 구간은 null)
    """
    rows = [r for r in rows if r.get("closePrice") and r.get("localDate")]
    n = len(rows)
    if n < 2:
        return None
    dates = [r["localDate"] for r in rows]
    o = [float(r.get("openPrice") or 0) for r in rows]
    hi = [float(r.get("highPrice") or 0) for r in rows]
    lo = [float(r.get("lowPrice") or 0) for r in rows]
    c = [float(r["closePrice"]) for r in rows]
    v = [float(r.get("accumulatedTradingVolume") or 0) for r in rows]
    ma20 = [_ma(c, 20, i) for i in range(n)]
    ma60 = [_ma(c, 60, i) for i in range(n)]
    ma120 = [_ma(c, 120, i) for i in range(n)]

    def ri(x):
        return None if x is None else int(round(x))

    s = max(0, n - bars)
    return {
        "candles": [
            [int(dates[i]), ri(o[i]), ri(hi[i]), ri(lo[i]), ri(c[i]), int(v[i])]
            for i in range(s, n)
        ],
        "ma20": [ri(ma20[i]) for i in range(s, n)],
        "ma60": [ri(ma60[i]) for i in range(s, n)],
        "ma120": [ri(ma120[i]) for i in range(s, n)],
    }


# ---------------------------------------------------------------- data.json 쓰기

def dump_data(data, path):
    """data.json 을 쓰되 종목별 시계열(charts·chartsFull·crypto)은 한 줄로 압축한다.

    - 전체를 indent=2 로 쓰면 캔들 배열이 줄마다 풀려 파일이 수 MB 불어난다.
    - 종목당 한 줄로 두면 파일이 작고, 갱신 커밋 diff 도 종목 단위로만 잡힌다.
    """
    charts = data.pop("charts", None)
    full = data.pop("chartsFull", None)
    crypto = data.pop("crypto", None)
    body = json.dumps(data, ensure_ascii=False, indent=2).rstrip()
    if body.endswith("}"):
        body = body[:-1].rstrip()
    parts = [body]
    if charts:
        rows = ["\"%s\": %s" % (code, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
                for code, payload in charts.items()]
        parts.append('  "charts": {\n' + ",\n".join(rows) + "\n  }")
    else:
        parts.append('  "charts": {}')
    if full:
        rows = ["\"%s\": %s" % (code, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
                for code, payload in full.items()]
        parts.append('  "chartsFull": {\n' + ",\n".join(rows) + "\n  }")
    else:
        parts.append('  "chartsFull": {}')
    if crypto and crypto.get("items"):
        meta = json.dumps({k: v for k, v in crypto.items() if k != "items"},
                          ensure_ascii=False, separators=(",", ":"))
        rows = [json.dumps(it, ensure_ascii=False, separators=(",", ":")) for it in crypto["items"]]
        parts.append('  "crypto": ' + meta[:-1] + ', "items": [\n' + ",\n".join(rows) + "\n  ]}")
    else:
        parts.append('  "crypto": null')
    text = ",\n".join(parts) + "\n}\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    data["charts"] = charts
    data["chartsFull"] = full
    data["crypto"] = crypto


if __name__ == "__main__":
    import time

    t0 = time.time()
    m = build_theme_map(verbose=True)
    print(f"[info] {time.time() - t0:.1f}s, 파일 크기 {os.path.getsize(THEME_PATH)/1024:.0f}KB")
    print(json.dumps(fetch_profile("298040", m["map"]), ensure_ascii=False, indent=1))
