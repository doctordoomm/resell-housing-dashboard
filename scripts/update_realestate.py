#!/usr/bin/env python3
"""네이버 부동산에서 감일동·상일동·광교 더리브 아파트 매매 매물을 받아 급매/최저가를 골라
data.json의 realEstate 항목을 갱신한다.

※ 한국 IP에서만 동작한다. 해외 클라우드 IP(GitHub Actions 기본 러너, AWS 등)에서는
   new.land.naver.com 접속이 TCP 타임아웃으로 막힌다(2026-11-30 실측).
   그래서 이 스크립트는 실패해도 종료코드 0으로 끝나고 data.json을 건드리지 않는다.
"""

import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

TARGETS = [
    {"area": "감일동", "complex": "감일금강펜테리움센트럴파크", "complexNo": "136150"},
    {"area": "상일동", "complex": "고덕자이", "complexNo": "121977"},
    {"area": "광교 더리브", "complex": "광교더리브", "complexNo": "136913"},
]
API = ("https://new.land.naver.com/api/articles/complex/{no}"
       "?realEstateType=APT&tradeType=A1&page=1&order=rank")
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")
KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
PER_COMPLEX = 3


def log(msg):
    print(msg, flush=True)


def fetch_json(url):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json, text/plain, */*")
    req.add_header("Accept-Language", "ko-KR,ko;q=0.9")
    req.add_header("Referer", "https://new.land.naver.com/")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def to_man(text):
    """'15억 5,000' → 155000 (만원)"""
    if not text:
        return None
    t = str(text).replace(",", "").replace(" ", "")
    e = re.search(r"(\d+)억", t)
    m = re.search(r"억(\d+)", t) or re.search(r"^(\d+)만", t)
    if e:
        v = int(e.group(1)) * 10000
        if m:
            v += int(m.group(1))
        return v
    m2 = re.search(r"(\d+)", t)
    return int(m2.group(1)) if m2 else None


def eok_text(man):
    e, m = divmod(int(man), 10000)
    if e and m:
        return f"{e}억 {m:,}"
    if e:
        return f"{e}억"
    return f"{m:,}만"


def collect(target, prev):
    data = fetch_json(API.format(no=target["complexNo"]))
    articles = data.get("articleList") or []
    if not articles:
        return []

    rows = []
    for a in articles:
        man = to_man(a.get("dealOrWarrantPrc"))
        if not man:
            continue
        feat = (a.get("articleFeatureDesc") or "").strip()
        tags = ",".join(t.get("tagName", "") for t in (a.get("tagList") or []))
        rows.append({
            "man": man,
            "area2": a.get("area2") or "",
            "floor": a.get("floorInfo") or "",
            "dir": a.get("direction") or "",
            "feat": feat,
            "urgent": "급매" in feat or "급매" in tags,
            "articleNo": a.get("articleNo"),
        })
    if not rows:
        return []

    # 평형별 최저가 표시
    min_by_area = {}
    for r in rows:
        key = r["area2"]
        if key not in min_by_area or r["man"] < min_by_area[key]["man"]:
            min_by_area[key] = r
    for r in rows:
        r["cheapest"] = min_by_area.get(r["area2"]) is r

    urgent = [r for r in rows if r["urgent"]]
    cheapest = [r for r in rows if r["cheapest"]]
    picked, seen = [], set()
    for r in sorted(urgent, key=lambda x: x["man"]) + sorted(cheapest, key=lambda x: x["man"]):
        key = (r["area2"], r["man"])
        if key in seen:
            continue
        seen.add(key)
        picked.append(r)
        if len(picked) >= PER_COMPLEX:
            break

    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    out = []
    for r in picked:
        out.append({
            "id": f"{target['complexNo']}-{r['articleNo']}",
            "area": target["area"],
            "complex": target["complex"],
            "complexNo": target["complexNo"],
            "price": r["man"],
            "priceText": eok_text(r["man"]),
            "recentTrade": prev.get("recentTrade", ""),
            "compare": "급매 표기 매물" if r["urgent"] else "동일 평형 최저가",
            "area2": r["area2"],
            "floor": r["floor"],
            "dir": r["dir"],
            "reason": r["feat"][:60],
            "badge": "급매" if r["urgent"] else "최저가",
            "status": "active" if r["urgent"] else "watch",
            "url": f"https://new.land.naver.com/complexes/{target['complexNo']}",
            "capturedAt": now,
        })
    return out


def main():
    try:
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:  # noqa: BLE001
        log(f"[error] data.json 읽기 실패: {e}")
        return 0

    re_prev = data.get("realEstate") or {}
    prev_by_complex = {}
    for it in re_prev.get("items", []):
        c = it.get("complex")
        if c and c not in prev_by_complex and it.get("recentTrade"):
            prev_by_complex[c] = it

    items = []
    for t in TARGETS:
        try:
            got = collect(t, prev_by_complex.get(t["complex"], {}))
            log(f"[info] {t['area']}/{t['complex']}: {len(got)}건")
            items.extend(got)
        except Exception as e:  # noqa: BLE001
            log(f"[warn] {t['area']} 수집 실패: {e}")
        time.sleep(2)

    if not items:
        log("[warn] 수집된 매물이 없습니다(네이버 부동산 IP 차단 가능). data.json 유지.")
        return 0

    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    re_prev["items"] = items
    re_prev["updatedAt"] = now
    re_prev["source"] = "네이버 부동산 (new.land.naver.com)"
    re_prev["autoUpdate"] = True
    re_prev["note"] = "한국 IP 환경에서만 자동 갱신됩니다."
    data["realEstate"] = re_prev

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    log(f"[ok] realEstate {len(items)}건 갱신 · {now}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
