#!/usr/bin/env python3
"""코인 차트 탭의 백업 스냅샷을 만든다 (data.json → crypto).

화면(index.html)은 브라우저에서 바이낸스 공개 미러(data-api.binance.vision)를
직접 호출해 5분마다 시세를 새로 받는다. 이 스크립트는 그 호출이 막히거나
(회사망·해외 차단 등) 페이지를 처음 열었을 때 바로 그릴 수 있도록
최근 일봉 61개를 data.json 에 가볍게 남겨 두는 용도다.

- 종목: finviz.com/crypto/charts?p=d 의 40종목 (전부 {SYM}USDT 로 거래 중)
- 저장: [YYYYMMDD, 시, 고, 저, 종, 거래대금(USDT), 시장가매수대금(USDT)] × 61봉 × 40종목 ≈ 150~180KB
  (7번째 값 = 바이낸스 klines k[10] taker buy quote volume → 화면의 고래/세력 순매수 추이에 쓴다.
   기존 6원소 캐시·스냅샷도 읽을 수 있게 화면은 r[6] 유무를 확인해서 처리한다.)
- 압축: 종목당 한 줄로 써서 data.json diff 가 종목 단위로만 잡히게 한다
  (stock_meta.dump_data 참고)
"""

import concurrent.futures
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
API = "https://data-api.binance.vision"
BARS = 61           # 5일 수익률 + 60봉 미니 차트에 필요한 만큼만
WORKERS = 6
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
}

# finviz.com/crypto/charts?p=d 순서 그대로
COINS = [
    ("BTC", "Bitcoin"), ("ETH", "Ethereum"), ("BNB", "BNB"), ("XRP", "XRP"),
    ("SOL", "Solana"), ("TRX", "TRON"), ("HYPE", "Hyperliquid"), ("DOGE", "Dogecoin"),
    ("ZEC", "Zcash"), ("LINK", "Chainlink"), ("ADA", "Cardano"), ("XLM", "Stellar"),
    ("BCH", "Bitcoin Cash"), ("GRAM", "Gram"), ("LTC", "Litecoin"), ("HBAR", "Hedera"),
    ("AVAX", "Avalanche"), ("SHIB", "Shiba Inu"), ("SUI", "Sui"), ("UNI", "Uniswap"),
    ("TAO", "Bittensor"), ("NEAR", "NEAR Protocol"), ("AAVE", "Aave"), ("PUMP", "Pump.fun"),
    ("WLFI", "World Liberty Financial"), ("ONDO", "Ondo"), ("ENA", "Ethena"), ("PEPE", "Pepe"),
    ("SKY", "Sky"), ("WLD", "Worldcoin"), ("DOT", "Polkadot"), ("ICP", "Internet Computer"),
    ("POL", "Polygon"), ("ATOM", "Cosmos"), ("RENDER", "Render"), ("JUP", "Jupiter"),
    ("APT", "Aptos"), ("OP", "Optimism"), ("S", "Sonic"), ("TRUMP", "Official Trump"),
]


def _get(url, timeout=25):
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def kst_date(ms):
    dt = datetime.fromtimestamp(ms / 1000 + 9 * 3600, tz=timezone.utc)
    return int(dt.strftime("%Y%m%d"))


def fetch_coin(sym):
    url = f"{API}/api/v3/klines?symbol={sym}USDT&interval=1d&limit={BARS}"
    raw = _get(url)
    out = []
    for k in raw:
        out.append([
            kst_date(k[0]),
            round(float(k[1]), 8), round(float(k[2]), 8),
            round(float(k[3]), 8), round(float(k[4]), 8),
            round(float(k[7])),          # 거래대금(USDT)
            round(float(k[10])),         # 시장가 매수대금(USDT, taker buy quote volume)
        ])
    return out


def collect(quiet=False):
    rows = {}
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(fetch_coin, sym): sym for sym, _ in COINS}
        for fut in concurrent.futures.as_completed(futs):
            sym = futs[fut]
            try:
                data = fut.result()
                if data:
                    rows[sym] = data
                else:
                    errors.append(sym)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{sym}({e})")

    items = [{"s": sym, "n": name, "c": rows[sym]} for sym, name in COINS if sym in rows]
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    snap = {
        "updatedAt": now,
        "source": "Binance 공개 미러 (data-api.binance.vision) 일봉",
        "bars": BARS,
        "count": len(items),
        "items": items,
    }
    if not quiet:
        size = len(json.dumps(snap, ensure_ascii=False, separators=(",", ":"))) / 1024
        print(f"[ok] crypto snapshot: {len(items)}/{len(COINS)}종목 · {size:.0f}KB")
        if errors:
            print(f"[warn] 실패: {', '.join(errors)}")
    return snap


def main():
    snap = collect()
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "crypto.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[done] {out}")
    return 0 if snap["count"] else 1


if __name__ == "__main__":
    sys.exit(main())
