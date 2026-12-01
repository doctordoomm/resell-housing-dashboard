#!/usr/bin/env python3
"""최소 사용량으로 대시보드(data.json)의 쿠팡 리셀·청약·부동산을 갱신한다.
- resell: scheduled-actions/🎯-당근-인기-리셀-품목-쿠팡-특가·반품-감시/notes.md 최신 실측 반영
- housing: scripts/update_housing.py 실행
- realEstate: --re-json <path> 로 전달된 매물 JSON을 MARKET_REF 기준으로 가공 반영
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.path.join(ROOT, "data.json")
NOTES_PATH = os.path.abspath(os.path.join(
    ROOT, "..", "..", "scheduled-actions",
    "🎯-당근-인기-리셀-품목-쿠팡-특가·반품-감시", "notes.md"
))
KST = timezone(timedelta(hours=9))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import update_realestate as re_mod  # noqa: E402


def sync_resell(data):
    if not os.path.exists(NOTES_PATH):
        print("[warn] notes.md not found, keeping resell")
        return
    txt = open(NOTES_PATH, encoding="utf-8").read()
    m_time = re.search(r"최근 확인 시각:\s*([^\n]+)", txt)
    captured = m_time.group(1).strip() if m_time else datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    # 최신 점검 블록만 추출
    m_blk = re.search(r"- 점검 결과 \([^)]+\):(.*?)(?=\n- 점검 결과 |\Z)", txt, re.S)
    blk = m_blk.group(1) if m_blk else txt

    resell = data.get("resell") or {}
    items = resell.get("items") or []
    for it in items:
        if it.get("id") == "tefal-tryme-3p":
            m_ret = re.search(r"\*\*(반품-[^*]+)\s*([\d,]+)원\*\*", blk)
            m_new = re.search(r"새상품\s*([\d,]+)원", blk)
            if m_new:
                it["newPrice"] = int(m_new.group(1).replace(",", ""))
            if m_ret:
                cond = m_ret.group(1).strip()
                price = int(m_ret.group(2).replace(",", ""))
                it["coupangPrice"] = price
                it["condition"] = cond
                margin_low = 70000 - price
                margin_high = 75000 - price
                it["expectedMargin"] = f"{margin_low:,} ~ {margin_high:,}원"
                if margin_low >= 10000 and ("최상" in cond or "상" in cond):
                    it["status"] = "active"
                    it["note"] = f"{cond} {price:,}원 포착 · 새상품 {it['newPrice']:,}원"
                else:
                    it["status"] = "watch"
                    it["note"] = f"{cond} {price:,}원 (마진/등급 기준 미달) · 새상품 {it['newPrice']:,}원"
            else:
                it["status"] = "soldout"
                it["note"] = f"현재 반품 매물 품절 · 새상품 {it.get('newPrice', 67930):,}원"
            it["capturedAt"] = captured
        elif it.get("id") in ("aptamil-6", "aptamil-tabs-4"):
            it["capturedAt"] = captured

    resell["updatedAt"] = captured
    data["resell"] = resell
    print(f"[ok] resell synced ({captured})")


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
    args = ap.parse_args()

    if not args.skip_housing:
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "update_housing.py")], check=False)

    data = json.load(open(DATA_PATH, encoding="utf-8"))
    sync_resell(data)
    sync_realestate(data, args.re_json)
    data["updatedAt"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"[done] data.json saved at {data['updatedAt']}")


if __name__ == "__main__":
    main()
