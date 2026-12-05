#!/usr/bin/env python3
"""네이버 부동산에서 관심 단지 + 주요 인기지역 대장 단지의 매매 매물을 받아
'급매'와 '시세 대비 저가 호가'를 골라 data.json의 realEstate를 갱신한다.

분류 기준
  · 시세 대비 저가 (below_market) : 호가가 기준 시세(시세 일반가)보다
        3% 이상 또는 5,000만 원 이상 낮은 매물. '급매' 문구가 없어도 잡는다.
  · 급매 (urgent)                : 매물 설명/태그에 '급매'가 있는 매물.
  · 최저 호가 (cheapest)          : 같은 평형(전용면적)에서 수집된 매물 중 가장 싼 호가.
  · 관심 (interest)              : 그 외.

기준 시세는 MARKET_REF에 단지·평형별로 기록한다(네이버 부동산 시세/실거래가 화면의
한국부동산원 시세 또는 KB부동산 시세, 국토교통부 실거래가). 네이버 화면에서 값을 확인하면
MARKET_REF를 갱신하면 된다.

지도용 좌표(lat/lng)·구(gu)·동(dong)은 네이버 부동산 단지검색 API에서 확인한 값을 쓴다.
HOTDROPS는 실거래/호가 실측 + 언론·커뮤니티에서 화제가 된 저가 사례로, 지도와 카드에 함께 나온다.

※ 네이버 부동산은 해외 클라우드 IP(GitHub Actions 기본 러너 등)에서 접속이 막힌다.
   그래서 이 스크립트는 실패해도 종료코드 0으로 끝나고 data.json을 건드리지 않는다.
   한국 IP 환경(집 PC 등)에서 `python3 scripts/update_realestate.py`로 실행한다.
"""

import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

# group: 내 관심지역 / 주요 인기지역
TARGETS = [
    # ── 내 관심지역(처음부터 감시하던 3단지) ──────────────────────────────
    {"area": "감일동", "complex": "감일금강펜테리움센트럴파크", "complexNo": "136150",
     "group": "내 관심지역", "city": "하남시", "gu": "하남시", "dong": "감일동",
     "lat": 37.512346, "lng": 127.157886},
    {"area": "상일동", "complex": "고덕자이", "complexNo": "121977",
     "group": "내 관심지역", "city": "서울", "gu": "강동구", "dong": "상일동",
     "lat": 37.552376, "lng": 127.170896},
    {"area": "광교 더리브", "complex": "광교더리브", "complexNo": "136913",
     "group": "내 관심지역", "city": "수원시", "gu": "영통구", "dong": "하동",
     "lat": 37.289152, "lng": 127.06358},

    # ── 주요 인기지역 대장 단지 ─────────────────────────────────────────
    {"area": "잠실", "complex": "잠실엘스", "complexNo": "22627",
     "group": "주요 인기지역", "city": "서울", "gu": "송파구", "dong": "잠실동",
     "lat": 37.513348, "lng": 127.081556},
    {"area": "강남", "complex": "은마아파트", "complexNo": "236",
     "group": "주요 인기지역", "city": "서울", "gu": "강남구", "dong": "대치동",
     "lat": 37.49764, "lng": 127.065056},
    {"area": "서초", "complex": "래미안원베일리", "complexNo": "142155",
     "group": "주요 인기지역", "city": "서울", "gu": "서초구", "dong": "반포동",
     "lat": 37.5068, "lng": 126.998185},
    {"area": "과천", "complex": "과천자이", "complexNo": "125930",
     "group": "주요 인기지역", "city": "과천시", "gu": "과천시", "dong": "별양동",
     "lat": 37.428608, "lng": 126.998856},
    {"area": "철산", "complex": "철산래미안자이", "complexNo": "25902",
     "group": "주요 인기지역", "city": "광명시", "gu": "광명시", "dong": "철산동",
     "lat": 37.471957, "lng": 126.874532},
    {"area": "분당", "complex": "파크뷰(주상복합)", "complexNo": "3621",
     "group": "주요 인기지역", "city": "성남시", "gu": "성남시 분당구", "dong": "정자동",
     "lat": 37.375122, "lng": 127.106989},
]

# 단지·평형별 기준 시세(만원). low/general/high + 출처/기준일 + 최근 실거래.
MARKET_REF = {
    "136150": {
        "provider": "한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-23",
        "types": {
            "74": {
                "label": "103H/74㎡",
                "low": 121500, "general": 124000, "high": 127000,
                "trades": [
                    {"date": "2026-11-05", "price": 130000, "floor": "1층"},
                    {"date": "2026-04-18", "price": 127000, "floor": "13층"},
                    {"date": "2026-04-14", "price": 125000, "floor": "15층"},
                ],
            },
            "84": {
                "label": "116D/84㎡",
                "low": 128000, "general": 131000, "high": 134000,
                "trades": [
                    {"date": "2026-11-24", "price": 138100, "floor": "12층"},
                    {"date": "2026-08-12", "price": 138900, "floor": "20층"},
                    {"date": "2026-05-09", "price": 127500, "floor": "-"},
                ],
            },
        },
    },
    "121977": {
        "provider": "KB부동산 / 한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-23",
        "types": {
            "52": {
                "label": "73/52㎡",
                "low": 120000, "general": 125000, "high": 135000, "provider": "KB부동산",
                "trades": [{"date": "2026-06-20", "price": 130000, "floor": "13층"}],
            },
            "59": {
                "label": "83A/59㎡",
                "low": 167500, "general": 175000, "high": 180000, "provider": "KB부동산",
                "trades": [
                    {"date": "2026-10-24", "price": 175000, "floor": "2층"},
                    {"date": "2026-07-04", "price": 179500, "floor": "5층"},
                    {"date": "2026-05-09", "price": 171800, "floor": "16층"},
                ],
            },
            "84": {
                "label": "109A/84㎡",
                "low": 192000, "general": 202000, "high": 212000, "provider": "한국부동산원",
                "trades": [
                    {"date": "2026-10-01", "price": 212000, "floor": "7층"},
                    {"date": "2026-09-05", "price": 209000, "floor": "28층"},
                    {"date": "2026-05-29", "price": 196000, "floor": "12층"},
                ],
            },
        },
    },
    "136913": {
        "provider": "한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-23",
        "types": {
            "84": {
                "label": "112E/84㎡",
                "low": 141000, "general": 149000, "high": 157000,
                "trades": [
                    {"date": "2026-11-13", "price": 149000, "floor": "24층"},
                    {"date": "2026-10-23", "price": 160000, "floor": "18층"},
                    {"date": "2026-09-30", "price": 158000, "floor": "22층"},
                ],
            },
            "99": {
                "label": "99A/99㎡",
                "low": 122000, "general": 128500, "high": 135000,
                "trades": [
                    {"date": "2026-06-17", "price": 130000, "floor": "19층"},
                    {"date": "2026-06-10", "price": 132000, "floor": "17층"},
                    {"date": "2026-05-07", "price": 128000, "floor": "4층"},
                ],
            },
        },
    },

    # ── 2026-12-05 원격 브라우저(KR) 실측 ──────────────────────────────
    "22627": {
        "provider": "한국부동산원 · KB부동산 시세 (네이버 부동산)",
        "asOf": "2026-11-30",
        "types": {
            "59": {
                "label": "84/59㎡",
                "low": 270000, "general": 287500, "high": 300000,
                "provider": "KB부동산 일반 28억7,500 / 한국부동산원 27억~30억",
                "trades": [
                    {"date": "2026-10-30", "price": 288000, "floor": "21층"},
                    {"date": "2026-10-23", "price": 271000, "floor": "2층"},
                    {"date": "2026-10-20", "price": 284500, "floor": "8층"},
                    {"date": "2026-10-10", "price": 265000, "floor": "10층"},
                ],
            },
            "84": {
                "label": "111C/84㎡",
                "low": 310000, "general": 327500, "high": 345000,
                "provider": "한국부동산원 31억~34억5,000",
                "trades": [
                    {"date": "2026-11-11", "price": 315000, "floor": "9층"},
                    {"date": "2026-11-10", "price": 328000, "floor": "15층"},
                    {"date": "2026-11-09", "price": 310000, "floor": "22층"},
                    {"date": "2026-11-05", "price": 320000, "floor": "23층"},
                ],
            },
        },
    },
    "236": {
        "provider": "한국부동산원 · KB부동산 시세 (네이버 부동산)",
        "asOf": "2026-11-30",
        "types": {
            "76": {
                "label": "101/76㎡",
                "low": 315000, "general": 301700, "high": 335000,
                "provider": "KB부동산 일반 30억1,700 / 한국부동산원 31억5,000~33억5,000",
                "trades": [
                    {"date": "2026-11-16", "price": 308500, "floor": "12층"},
                    {"date": "2026-11-13", "price": 312000, "floor": "14층"},
                    {"date": "2026-11-07", "price": 318000, "floor": "7층"},
                    {"date": "2026-11-04", "price": 303500, "floor": "1층"},
                ],
            },
            "84": {
                "label": "115/84㎡",
                "low": 355000, "general": 370000, "high": 385000,
                "provider": "한국부동산원 35억5,000~38억5,000",
                "trades": [
                    {"date": "2026-11-20", "price": 340000, "floor": "5층"},
                    {"date": "2026-11-07", "price": 350000, "floor": "8층"},
                    {"date": "2026-11-06", "price": 340000, "floor": "11층"},
                    {"date": "2026-11-04", "price": 360000, "floor": "12층"},
                ],
            },
        },
    },
    "142155": {
        "provider": "한국부동산원 · KB부동산 시세 (네이버 부동산)",
        "asOf": "2026-11-30",
        "types": {
            "59": {
                "label": "80A/59㎡",
                "low": 422500, "general": 460000, "high": 487500,
                "provider": "KB부동산 하위 42억2,500 / 일반 46억 / 상위 48억7,500",
                "trades": [
                    {"date": "2026-09-12", "price": 485000, "floor": "9층"},
                    {"date": "2026-09-05", "price": 480000, "floor": "9층"},
                    {"date": "2026-08-27", "price": 470000, "floor": "21층"},
                    {"date": "2026-06-18", "price": 460000, "floor": "32층"},
                ],
            },
            "84": {
                "label": "113N/84㎡",
                "low": 600000, "general": 635000, "high": 670000,
                "provider": "한국부동산원 60억~67억",
                "trades": [
                    {"date": "2026-11-24", "price": 535000, "floor": "8층"},
                    {"date": "2026-11-24", "price": 669000, "floor": "9층"},
                    {"date": "2026-11-09", "price": 575000, "floor": "11층"},
                    {"date": "2026-11-13", "price": 520000, "floor": "20층"},
                ],
            },
        },
    },
    "125930": {
        "provider": "한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-30",
        "types": {
            "59": {
                "label": "83A/59㎡",
                "low": 195000, "general": 203500, "high": 212000,
                "trades": [
                    {"date": "2026-09-05", "price": 210000, "floor": "7층"},
                    {"date": "2026-08-24", "price": 221500, "floor": "19층"},
                    {"date": "2026-08-17", "price": 214000, "floor": "13층"},
                    {"date": "2026-07-20", "price": 220000, "floor": "21층"},
                ],
            },
            "84": {
                "label": "110A/84㎡",
                "low": 235000, "general": 246500, "high": 258000,
                "trades": [
                    {"date": "2026-11-07", "price": 261500, "floor": "32층"},
                    {"date": "2026-10-17", "price": 255000, "floor": "25층"},
                    {"date": "2026-08-29", "price": 259000, "floor": "28층"},
                    {"date": "2026-07-06", "price": 229500, "floor": "1층"},
                ],
            },
        },
    },
    "25902": {
        "provider": "한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-30",
        "types": {
            "59": {
                "label": "84A/59㎡",
                "low": 109000, "general": 117500, "high": 126000,
                "trades": [
                    {"date": "2026-08-14", "price": 130000, "floor": "4층"},
                    {"date": "2026-06-13", "price": 125000, "floor": "8층"},
                    {"date": "2026-06-10", "price": 123000, "floor": "21층"},
                    {"date": "2026-05-29", "price": 122000, "floor": "9층"},
                ],
            },
        },
    },
    "3621": {
        "provider": "한국부동산원 시세 (네이버 부동산)",
        "asOf": "2026-11-30",
        "types": {
            "84": {
                "label": "108/84㎡",
                "low": 247000, "general": 256000, "high": 265000,
                "trades": [
                    {"date": "2026-06-20", "price": 264000, "floor": "20층"},
                    {"date": "2026-05-28", "price": 248000, "floor": "28층"},
                    {"date": "2026-05-04", "price": 244000, "floor": "12층"},
                    {"date": "2026-04-29", "price": 265000, "floor": "26층"},
                ],
            },
        },
    },
}

# 실거래/호가 + 언론·커뮤니티에서 화제가 된 '너무 싸게 나온' 사례.
# 가격은 2026-12-05 네이버 부동산·국토부 실거래로 확인한 값만 넣는다.
HOTDROPS = [
    {
        "id": "hot-142155-84",
        "complex": "래미안원베일리", "complexNo": "142155",
        "gu": "서초구", "dong": "반포동", "area": "서초",
        "lat": 37.5068, "lng": 126.998185,
        "typeLabel": "84.98㎡", "priceMan": 535000, "priceText": "53억 5,000",
        "refMan": 635000, "refText": "시세 60억~67억 · 일반 63억 5,000",
        "dropPct": -15.7,
        "headline": "같은 날 9층 66.9억 vs 8층 53.5억 — 13.4억 차이",
        "detail": "2026-11-24 국토부 실거래로 8층 53.5억과 9층 66.9억이 나란히 신고됐습니다. 59㎡ 최저 호가도 40억까지 내려와 KB 일반시세 46억 대비 -13%입니다.",
        "caution": "8층 저가 거래는 층·특수관계 여부 확인 필요. 59㎡ 40억 매물은 '하락' 표기 급매입니다.",
        "sourceName": "국토교통부 실거래(2026.11.24) · 매일경제 2026.11.30",
        "sourceUrl": "https://www.mk.co.kr/news/realestate/12221815",
        "publishedAt": "2026-11-30",
        "url": "https://new.land.naver.com/complexes/142155",
    },
    {
        "id": "hot-22627-84",
        "complex": "잠실엘스", "complexNo": "22627",
        "gu": "송파구", "dong": "잠실동", "area": "잠실",
        "lat": 37.513348, "lng": 127.081556,
        "typeLabel": "111C/84㎡", "priceMan": 290000, "priceText": "29억",
        "refMan": 327500, "refText": "시세 31억~34억 5,000 · 일반 32억 7,500",
        "dropPct": -11.5,
        "headline": "30억선 붕괴 — 11/9 실거래 31억, 호가는 29억",
        "detail": "전용 84㎡ 최저 호가 29억(102동 저층), 109A는 28.5억. 전용 59㎡는 26.8억까지 나왔습니다. 11월 9일 같은 평형 실거래는 31억이었습니다.",
        "caution": "저층·전세 낀 매물(전용59 26.8억은 전세 10.1억 안고) 포함. 매경·뉴시스가 28.5억 매물을 보도했습니다.",
        "sourceName": "네이버 부동산 실측 · 매일경제 2026.11.30 · 뉴시스 2026.12.02",
        "sourceUrl": "https://www.newsis.com/view/NISX20261202_0003892969",
        "publishedAt": "2026-12-02",
        "url": "https://new.land.naver.com/complexes/22627",
    },
    {
        "id": "hot-236-76",
        "complex": "은마아파트", "complexNo": "236",
        "gu": "강남구", "dong": "대치동", "area": "강남",
        "lat": 37.49764, "lng": 127.065056,
        "typeLabel": "101/76㎡", "priceMan": 279000, "priceText": "27억 9,000",
        "refMan": 301700, "refText": "시세 31억 5,000~33억 5,000 · KB 일반 30억 1,700",
        "dropPct": -7.5,
        "headline": "'강남 블프' — 30억선 깨진 재건축 대장",
        "detail": "전용 76㎡ 최저 호가 27.9억(18동 저층, 조합원 지위양도). 11월 실거래는 30.35억~31.8억으로 호가가 실거래보다 2~3억 낮습니다.",
        "caution": "재건축 조합원 지위양도·전세 낀 매물이 섞여 있습니다. 11/30 매경은 27억 매물로 보도.",
        "sourceName": "네이버 부동산 실측 · 매일경제 2026.11.30",
        "sourceUrl": "https://www.mk.co.kr/news/realestate/12221815",
        "publishedAt": "2026-11-30",
        "url": "https://new.land.naver.com/complexes/236",
    },
    {
        "id": "hot-22809-59",
        "complex": "래미안파크팰리스", "complexNo": "22809",
        "gu": "송파구", "dong": "가락동", "area": "가락",
        "lat": 37.498181, "lng": 127.132407,
        "typeLabel": "86/59㎡", "priceMan": 210000, "priceText": "21억",
        "refMan": 212500, "refText": "시세 20억 5,000~22억",
        "dropPct": -1.2,
        "headline": "로얄층 12층이 21억 — 9월 실거래 22.9억보다 낮게",
        "detail": "101동 12층(16층 중) 남동향이 21억에 나왔습니다. 2026년 9월 같은 평형 6층 실거래는 22.9억, 5층은 21.9억이었습니다.",
        "caution": "시세 대비로는 보합(-1%). 실거래 대비로는 1~2억 낮은 '저가 급매' 성격입니다.",
        "sourceName": "네이버 부동산 실측 2026.12.05 (커뮤니티 '로얄층 급매' 화제)",
        "sourceUrl": "https://new.land.naver.com/complexes/22809",
        "publishedAt": "2026-12-05",
        "url": "https://new.land.naver.com/complexes/22809",
    },
    {
        "id": "hot-27482-84",
        "complex": "강일리버파크10단지", "complexNo": "27482",
        "gu": "강동구", "dong": "강일동", "area": "강일",
        "lat": 37.560728, "lng": 127.181055,
        "typeLabel": "110/84㎡", "priceMan": 68000, "priceText": "6억 8,000 (실거래)",
        "refMan": 135000, "refText": "부동산뱅크 일반 13억 5,000",
        "dropPct": -49.6,
        "headline": "실거래 6.8억 — 시세의 절반, 서울 급락 1위로 화제",
        "detail": "2026-09-30 13층 110㎡가 6.8억에 신고됐습니다. 직전 같은 평형 실거래는 2025-10 11.5억, 현재 최저 호가는 12.95억입니다.",
        "caution": "직거래·특수관계·경매 등 특수거래 가능성이 큽니다. 시세 판단 근거로 쓰지 말고 '확인 필요' 사례로 보세요.",
        "sourceName": "국토교통부 실거래(2026.09.30) · 급락 순위 커뮤니티 확산",
        "sourceUrl": "https://new.land.naver.com/complexes/27482",
        "publishedAt": "2026-09-30",
        "url": "https://new.land.naver.com/complexes/27482",
    },
]

CRITERIA = {
    "basis": "시세 일반가",
    "belowMarketPct": 3.0,
    "belowMarketMan": 5000,
    "description": (
        "급매 표기 매물과 함께, 호가가 기준 시세(한국부동산원 시세 범위의 일반가, KB부동산이 있으면 일반평균가)"
        "보다 3% 이상 또는 5,000만 원 이상 낮은 매물을 '시세 대비 저가'로 표시합니다. "
        "'급매' 문구가 없어도 가격이 낮으면 잡힙니다. 지도 색은 같은 기준(일반 시세 대비)으로 칠합니다."
    ),
}

API = ("https://new.land.naver.com/api/articles/complex/{no}"
       "?realEstateType=APT&tradeType=A1&page={page}&order={order}")
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")
KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
PER_COMPLEX = 6
PAGES_PER_TYPE = 2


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


def signed_man(man):
    """-7000 → '-7,000만', 3000 → '+3,000만'"""
    sign = "-" if man < 0 else "+"
    return f"{sign}{abs(int(man)):,}만"


def short_date(ymd):
    """'2026-11-23' → '26.11.23'"""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(ymd or ""))
    return f"{m.group(1)[2:]}.{m.group(2)}.{m.group(3)}" if m else str(ymd or "")


def area_key(area2):
    """'84㎡' / '84m²' / '74.5' → '84' (전용면적 정수부)"""
    m = re.search(r"(\d+(?:\.\d+)?)", str(area2 or ""))
    return str(int(float(m.group(1)))) if m else ""


def in_area_range(area2, target):
    m = re.search(r"(\d+(?:\.\d+)?)", str(area2 or ""))
    if not m:
        return False
    v = float(m.group(1))
    return target - 1.0 <= v <= target + 2.5


def fetch_articles(complex_no, area, page=1, order="price"):
    url = API.format(no=complex_no, page=page, order=order)
    if area is not None:
        url += f"&areaMin={area - 1.0:g}&areaMax={area + 2.5:g}"
    data = fetch_json(url)
    return data.get("articleList") or []


def collect_type(target, key, ref):
    """한 평형(전용면적)의 매물을 모은다. 면적 필터가 안 먹으면 전체를 받아 로컬 필터."""
    wanted = float(key)
    rows = []
    try:
        for page in range(1, PAGES_PER_TYPE + 1):
            for a in fetch_articles(target["complexNo"], wanted, page):
                rows.append(a)
            time.sleep(1)
    except Exception as e:  # noqa: BLE001
        log(f"[warn] {target['area']} {ref['label']} 수집 실패: {e}")

    parsed = []
    for a in rows:
        man = to_man(a.get("dealOrWarrantPrc"))
        if not man:
            continue
        parsed.append({
            "man": man,
            "area2": a.get("area2") or "",
            "floor": a.get("floorInfo") or "",
            "dir": a.get("direction") or "",
            "feat": (a.get("articleFeatureDesc") or "").strip(),
            "tags": ",".join(t.get("tagName", "") for t in (a.get("tagList") or [])),
            "articleNo": a.get("articleNo"),
            "confirm": a.get("articleConfirmYmd") or "",
        })

    # 다른 평형 매물을 이 평형으로 잘못 붙이지 않도록, 면적이 맞는 것만 남긴다
    return [r for r in parsed if in_area_range(r["area2"], wanted)]


def classify(r, ref_price, cheapest, feat, tags):
    gap_man = r["man"] - ref_price if ref_price else 0
    gap_pct = gap_man / ref_price * 100 if ref_price else 0
    urgent = "급매" in feat or "급매" in tags
    below = bool(ref_price) and (
        -gap_pct >= CRITERIA["belowMarketPct"] or -gap_man >= CRITERIA["belowMarketMan"]
    )
    is_cheapest = cheapest is not None and r is cheapest
    if below:
        return "below_market", "시세 대비 저가", "blue", gap_man, gap_pct, urgent
    if urgent:
        return "urgent", "급매", "red", gap_man, gap_pct, urgent
    if is_cheapest:
        return "cheapest", "최저 호가", "green", gap_man, gap_pct, urgent
    return "interest", "관심", "gray", gap_man, gap_pct, urgent


def build_items(target, ref):
    complex_ref = MARKET_REF.get(target["complexNo"], {})
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    out = []

    for key, type_ref in complex_ref.get("types", {}).items():
        rows = collect_type(target, key, type_ref)
        if not rows:
            log(f"[info] {target['area']} {type_ref['label']}: 매물 없음")
            continue
        cheapest = min(rows, key=lambda r: r["man"])
        ref_price = type_ref.get("general") or type_ref.get("high")
        provider = type_ref.get("provider") or complex_ref.get("provider", "")
        as_of = complex_ref.get("asOf", "")
        trades = type_ref.get("trades") or []
        latest = trades[0] if trades else None

        for r in rows:
            category, badge, style, gap_man, gap_pct, urgent = classify(
                r, ref_price, cheapest, r["feat"], r["tags"])
            trade_text = ""
            trade_gap_text = ""
            if latest:
                trade_text = f"{eok_text(latest['price'])} ({latest['date'][2:].replace('-', '.')} · {latest['floor']})"
                t_gap = r["man"] - latest["price"]
                trade_gap_text = f"{signed_man(t_gap)} ({t_gap / latest['price'] * 100:+.1f}%)"

            out.append(_item(target, complex_ref, type_ref, ref_price, provider, as_of,
                             r, category, badge, style, gap_man, gap_pct, urgent,
                             trade_text, trade_gap_text, now))

    return _pick(out)


def _item(target, complex_ref, type_ref, ref_price, provider, as_of, r, category, badge,
          style, gap_man, gap_pct, urgent, trade_text, trade_gap_text, now, **extra):
    item = {
        "id": f"{target['complexNo']}-{type_ref['label']}-{r['man']}-{str(r['floor']).replace('/', '_')}",
        "area": target["area"],
        "complex": target["complex"],
        "complexNo": target["complexNo"],
        "group": target.get("group", ""),
        "city": target.get("city", complex_ref.get("city", "")),
        "gu": target.get("gu", complex_ref.get("gu", "")),
        "dong": target.get("dong", complex_ref.get("dong", "")),
        "lat": target.get("lat", complex_ref.get("lat")),
        "lng": target.get("lng", complex_ref.get("lng")),
        "typeLabel": type_ref["label"],
        "price": r["man"],
        "priceText": eok_text(r["man"]),
        "area2": r["area2"],
        "floor": r["floor"],
        "dir": r["dir"],
        "refPrice": ref_price,
        "refPriceText": eok_text(ref_price) if ref_price else "",
        "refLow": type_ref.get("low"),
        "refHigh": type_ref.get("high"),
        "refRangeText": (f"{eok_text(type_ref['low'])} ~ {eok_text(type_ref['high'])}"
                         if type_ref.get("low") and type_ref.get("high") else ""),
        "refLabel": f"시세 일반 {eok_text(ref_price)}" if ref_price else "",
        "refSource": provider,
        "refAsOf": short_date(as_of),
        "gapMan": gap_man,
        "gapPct": round(gap_pct, 1),
        "gapText": f"{signed_man(gap_man)} ({gap_pct:+.1f}%)" if ref_price else "",
        "gapTone": "down" if gap_man < 0 else ("up" if gap_man > 0 else "flat"),
        "tradeText": trade_text,
        "tradeGapText": trade_gap_text,
        "reason": r["feat"][:80],
        "urgent": urgent,
        "category": category,
        "badge": badge,
        "badgeStyle": style,
        "status": "active" if category in ("below_market", "urgent") else "watch",
        "confirmDate": r["confirm"],
        "url": f"https://new.land.naver.com/complexes/{target['complexNo']}",
        "capturedAt": now,
    }
    item.update(extra)
    return item


def _pick(out):
    """한 단지에서 너무 많이 나오지 않게: 저가 → 급매 → 최저 호가 순으로,
    같은 평형은 최대 2건까지만 고른다. 같은 호가·층·향 매물은 한 번만."""
    order = {"below_market": 0, "urgent": 1, "cheapest": 2, "interest": 3}
    out.sort(key=lambda x: (order.get(x["category"], 9), x["gapPct"], x["price"]))
    picked, per_type, seen = [], {}, set()
    for it in out:
        if it["category"] == "interest":
            continue
        key = (it["typeLabel"], it["price"], str(it["floor"]), it["dir"])
        if key in seen:
            continue
        if per_type.get(it["typeLabel"], 0) >= 2:
            continue
        seen.add(key)
        picked.append(it)
        per_type[it["typeLabel"]] = per_type.get(it["typeLabel"], 0) + 1
        if len(picked) >= PER_COMPLEX:
            break
    return picked


def main():
    try:
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:  # noqa: BLE001
        log(f"[error] data.json 읽기 실패: {e}")
        return 0

    re_prev = data.get("realEstate") or {}
    items = []
    for t in TARGETS:
        try:
            got = build_items(t, MARKET_REF.get(t["complexNo"], {}))
            log(f"[info] {t['area']}/{t['complex']}: {len(got)}건")
            for it in got:
                log(f"       · {it['badge']:8s} {it['typeLabel']:12s} {it['priceText']:>10s} "
                    f"({it['gapText']}) {it['floor']} {it['dir']}")
            items.extend(got)
        except Exception as e:  # noqa: BLE001
            log(f"[warn] {t['area']} 수집 실패: {e}")
        time.sleep(2)

    if not items:
        log("[warn] 수집된 매물이 없습니다(네이버 부동산 IP 차단 가능). data.json 유지.")
        return 0

    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    re_prev.update(build_payload(items, now))
    data["realEstate"] = re_prev

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    log(f"[ok] realEstate {len(items)}건 갱신 · {now}")
    return 0


def build_payload(items, now):
    """data.json의 realEstate 블록(지도·핫딜 포함)을 만든다."""
    return {
        "items": items,
        "hotDrops": HOTDROPS,
        "targets": [
            {
                "label": t["area"],
                "complex": t["complex"],
                "complexNo": t["complexNo"],
                "group": t.get("group", ""),
                "gu": t.get("gu", ""),
                "dong": t.get("dong", ""),
                "lat": t.get("lat"),
                "lng": t.get("lng"),
                "url": f"https://new.land.naver.com/complexes/{t['complexNo']}",
            }
            for t in TARGETS
        ],
        "updatedAt": now,
        "source": "네이버 부동산 (new.land.naver.com) · 시세는 한국부동산원/KB부동산, 실거래는 국토교통부",
        "autoUpdate": True,
        "note": ("한국 IP 환경에서만 자동 갱신됩니다. 호가가 기준 시세(일반가)보다 낮으면 '급매' 표기가 없어도 "
                 "'시세 대비 저가'로 표시합니다. 주요 인기지역은 대장 단지 1곳씩, 최저 호가 위주로 실측합니다."),
        "criteria": CRITERIA,
        "map": {
            "center": [37.49, 127.05],
            "zoom": 10,
            "tiles": "https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png",
            "legend": [
                {"id": "crash", "label": "-10% 이하 (초급락)", "color": "#1d4ed8", "max": -10},
                {"id": "low", "label": "-5% ~ -10% (급매·저가)", "color": "#2563eb", "max": -5},
                {"id": "minor", "label": "-3% ~ -5% (시세 이하)", "color": "#0ea5e9", "max": -3},
                {"id": "flat", "label": "-3% ~ +1% (보합)", "color": "#64748b", "max": 1},
                {"id": "over", "label": "+1% 이상 (시세 이상)", "color": "#ef4444", "max": 999},
            ],
        },
        "marketRef": [
            {
                "complex": t["complex"],
                "complexNo": t["complexNo"],
                "area": t["area"],
                "gu": t.get("gu", ""),
                "dong": t.get("dong", ""),
                "provider": MARKET_REF[t["complexNo"]].get("provider", ""),
                "asOf": MARKET_REF[t["complexNo"]].get("asOf", ""),
                "types": [
                    {
                        "label": v["label"],
                        "low": v.get("low"),
                        "general": v.get("general"),
                        "high": v.get("high"),
                        "provider": v.get("provider") or MARKET_REF[t["complexNo"]].get("provider", ""),
                        "trades": (v.get("trades") or [])[:4],
                    }
                    for v in MARKET_REF[t["complexNo"]].get("types", {}).values()
                ],
            }
            for t in TARGETS if t["complexNo"] in MARKET_REF
        ],
    }


if __name__ == "__main__":
    sys.exit(main())
