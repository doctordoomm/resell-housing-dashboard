#!/usr/bin/env python3
"""최소 사용량으로 대시보드(data.json)의 청약·부동산·기관/외국인 수급·역배열 돌파를 갱신한다.
- housing: scripts/update_housing.py 실행
- realEstate: --re-json <path> 로 전달된 매물 JSON을 MARKET_REF 기준으로 가공 반영
- stocks: scripts/update_stocks.py 로 기관·외국인 5일 연속 순매수 종목·종목군 반영
- breakout: scripts/update_breakout.py 로 역배열 뒤 20일선 장대양봉 돌파 후 눌림 종목 반영
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.path.join(ROOT, "data.json")
KST = timezone(timedelta(hours=9))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import update_realestate as re_mod  # noqa: E402
import stock_meta  # noqa: E402
import update_stocks as stock_mod  # noqa: E402
import update_breakout as breakout_mod  # noqa: E402
import update_full_charts as fullcharts_mod  # noqa: E402
import update_crypto as crypto_mod  # noqa: E402


def sync_breakout(data):
    try:
        breakout, charts = breakout_mod.collect(quiet=True)
        data["breakout"] = breakout
        s = breakout["summary"]
        print(
            f"[ok] breakout synced: total={s['totalCount']} "
            f"(fullInv={s['fullInvCount']}, bothFlow={s['bothFlowCount']}), "
            f"scanned={s['scannedCount']}, baseDate={breakout['baseDate']}"
        )
    except Exception as e:
        print(f"[warn] breakout sync failed, keeping previous: {e}")


def sync_stocks(data):
    try:
        stocks, charts = stock_mod.collect_stocks(quiet=True)
        data["stocks"] = stocks
        s = stocks["summary"]
        print(
            f"[ok] stocks synced: total={s['totalCount']} "
            f"(org={s['orgCount']}, frgn={s['frgnCount']}, both={s['bothCount']})"
        )
    except Exception as e:
        print(f"[warn] stocks sync failed, keeping previous: {e}")


def prune_full_charts(data):
    """전체 차트(chartsFull)는 두 탭에 실제로 남은 종목만 보관한다."""
    full = data.get("chartsFull") or {}
    keep = set()
    for key in ("breakout", "stocks"):
        for it in ((data.get(key) or {}).get("items") or []):
            code = it.get("code")
            if code:
                keep.add(code)
    pruned = {k: v for k, v in full.items() if k in keep}
    data["chartsFull"] = pruned
    if len(pruned) != len(full):
        print(f"[info] chartsFull pruned: {len(full)} → {len(pruned)}")
    return pruned


def sync_full_charts(data):
    try:
        full = fullcharts_mod.collect_full(data, quiet=True)
        print(f"[ok] chartsFull synced: {len(full)}종목 "
              f"({sum(len(v) for v in full.values())}개 시계열)")
    except Exception as e:
        print(f"[warn] chartsFull sync failed, keeping previous: {e}")


def sync_crypto(data):
    """코인 차트 탭 백업 스냅샷 — 브라우저가 직접 받는 5분 시세를 못 받을 때의 폴백."""
    try:
        snap = crypto_mod.collect(quiet=True)
        if snap.get("items"):
            data["crypto"] = snap
            print(f"[ok] crypto synced: {snap['count']}종목 × {snap['bars']}봉")
        else:
            print("[warn] crypto sync empty, keeping previous")
    except Exception as e:
        print(f"[warn] crypto sync failed, keeping previous: {e}")


def sync_realestate(data, re_json_path):
    if not re_json_path or not os.path.exists(re_json_path):
        print("[info] no --re-json provided, keeping realEstate")
        return
    raw = json.load(open(re_json_path, encoding="utf-8"))
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    items = []

    for t in re_mod.TARGETS:
        no = t["complexNo"]
        complex_ref = re_mod.MARKET_REF.get(no, {})
        rows = raw.get(no) or []
        out = []

        # type_ref 매핑별로 그룹핑
        for key, type_ref in complex_ref.get("types", {}).items():
            wanted = float(key)
            matched = [r for r in rows if re_mod.in_area_range(r.get("area2", ""), wanted)]
            if not matched:
                continue
            cheapest = min(matched, key=lambda r: r["man"])
            ref_price = type_ref.get("high") or type_ref.get("general")
            provider = type_ref.get("provider") or complex_ref.get("provider", "")
            as_of = complex_ref.get("asOf", "")
            trades = type_ref.get("trades") or []
            latest = trades[0] if trades else None

            for r in matched:
                gap_man = r["man"] - ref_price if ref_price else 0
                gap_pct = gap_man / ref_price * 100 if ref_price else 0
                urgent = "급매" in r.get("feat", "") or "급매" in r.get("tags", "")
                below = bool(ref_price) and (
                    -gap_pct >= re_mod.CRITERIA["belowMarketPct"]
                    or -gap_man >= re_mod.CRITERIA["belowMarketMan"]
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
                    trade_text = f"{re_mod.eok_text(latest['price'])} ({latest['date'][2:].replace('-', '.')} · {latest['floor']})"
                    t_gap = r["man"] - latest["price"]
                    trade_gap_text = f"{re_mod.signed_man(t_gap)} ({t_gap / latest['price'] * 100:+.1f}%)"

                out.append({
                    "id": f"{no}-{r.get('articleNo') or len(out)+1}",
                    "area": t["area"],
                    "complex": t["complex"],
                    "complexNo": no,
                    "typeLabel": type_ref["label"],
                    "price": r["man"],
                    "priceText": re_mod.eok_text(r["man"]),
                    "area2": r.get("area2", ""),
                    "floor": r.get("floor", ""),
                    "dir": r.get("dir", ""),
                    "refPrice": ref_price,
                    "refPriceText": re_mod.eok_text(ref_price) if ref_price else "",
                    "refLabel": f"시세 상한 {re_mod.eok_text(ref_price)}" if ref_price else "",
                    "refSource": provider,
                    "refAsOf": re_mod.short_date(as_of),
                    "gapMan": gap_man,
                    "gapPct": round(gap_pct, 1),
                    "gapText": f"{re_mod.signed_man(gap_man)} ({gap_pct:+.1f}%)" if ref_price else "",
                    "gapTone": "down" if gap_man < 0 else ("up" if gap_man > 0 else "flat"),
                    "tradeText": trade_text,
                    "tradeGapText": trade_gap_text,
                    "reason": r.get("feat", "")[:80],
                    "urgent": urgent,
                    "category": category,
                    "badge": badge,
                    "badgeStyle": style,
                    "status": "active" if category in ("below_market", "urgent") else "watch",
                    "confirmDate": r.get("confirm", ""),
                    "url": f"https://new.land.naver.com/complexes/{no}",
                    "capturedAt": now,
                })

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
            if len(picked) >= re_mod.PER_COMPLEX:
                break
        items.extend(picked)

    if items:
        re_prev = data.get("realEstate") or {}
        re_prev["items"] = items
        re_prev["updatedAt"] = now
        data["realEstate"] = re_prev
        print(f"[ok] realEstate updated: {len(items)} items ({now})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--re-json", default="")
    ap.add_argument("--skip-housing", action="store_true")
    ap.add_argument("--skip-stocks", action="store_true")
    ap.add_argument("--skip-breakout", action="store_true")
    ap.add_argument("--skip-full-charts", action="store_true")
    ap.add_argument("--skip-crypto", action="store_true")
    args = ap.parse_args()

    if not args.skip_housing:
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "update_housing.py")], check=False)

    data = json.load(open(DATA_PATH, encoding="utf-8"))
    data.pop("resell", None)
    sync_realestate(data, args.re_json)
    if not args.skip_stocks:
        sync_stocks(data)
    if not args.skip_breakout:
        sync_breakout(data)
    prune_full_charts(data)
    if not args.skip_full_charts:
        sync_full_charts(data)
    if not args.skip_crypto:
        sync_crypto(data)
    data.pop("charts", None)
    data["updatedAt"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    stock_meta.dump_data(data, DATA_PATH)
    size_kb = os.path.getsize(DATA_PATH) / 1024
    print(f"[done] data.json saved at {data['updatedAt']} ({size_kb:.0f}KB)")


if __name__ == "__main__":
    main()
