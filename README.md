# resell-housing-dashboard

리셀·청약·부동산 급매를 한 화면에서 보는 개인용 모바일 대시보드입니다.
GitHub Pages로 정적 호스팅하고, GitHub Actions로 데이터를 자동 갱신합니다.

## 탭 구성

| 탭 | 데이터 | 갱신 방식 |
| --- | --- | --- |
| 🔥 쿠팡 반품·리셀 | `data.json` → `resell` | 수동/피클이 갱신 (쿠팡은 클라우드 IP 차단으로 Actions 수집 제외) |
| 🏢 청약 (경기 무주택) | `data.json` → `housing` | 매일 08:30 KST, `scripts/update_housing.py` (청약홈 공개 웹 파싱 + 공고문 접수자격 필터) |
| 🏠 부동산 급매 | `data.json` → `realEstate` | 한국 IP 환경에서만 `scripts/update_realestate.py` 실행 |

## 구조

```
index.html                     대시보드 본체 (탭·필터·카드 렌더링)
data.json                      화면에 표시되는 데이터
scripts/update_housing.py      청약홈(한국부동산원) 서울·경기 무순위·분양 수집
scripts/update_realestate.py   네이버 부동산 매매 매물 중 급매·최저가 수집
.github/workflows/update.yml   매일 08:30 KST 청약 갱신 + 커밋/푸시
.github/workflows/update_realestate.yml  수동 실행 전용(자동 크론 주석 처리)
```

## 청약 탭 접수 자격 필터

- 이 탭은 **경기도(하남시) 거주 무주택자**가 실제로 접수할 수 있는 공고만 보여줍니다.
- `scripts/update_housing.py`가 각 공고의 모집공고문(PDF)을 내려받아 청약자격 문구를 읽고,
  - 전국 / 수도권(서울·경기·인천) / 경기도 거주 → 표시
  - 서울특별시 거주자 한정, 특정 시(예: 화성시) 거주자 한정 → 제외(`housing.excluded`에 사유 기록)
  - 판정 불가(공고문 첨부 없음 등) → 표시하지 않고 로그만 남김 (필요하면 `ELIGIBILITY_OVERRIDES`에 직접 등록)
- 접수 마감일이 지난 공고(마감일 < 오늘, 또는 오늘 마감인데 17:30 경과)는 자동 제거합니다.

## 알아둘 점

- 청약 수집은 API 키 없이 청약홈 공개 페이지를 파싱합니다. 사이트 구조가 바뀌면
  스크립트가 아무 것도 쓰지 않고 종료되므로 대시보드 데이터는 마지막 정상 상태로 남습니다.
- 네이버 부동산(`new.land.naver.com`)은 해외 데이터센터 IP에서 접속이 차단됩니다.
  GitHub Actions 기본 러너에서 1시간 크론을 돌리면 매번 실패하므로 크론을 걸지 않았습니다.
  집 PC 등 한국 IP에서 `python scripts/update_realestate.py`를 실행해 갱신합니다.
- GitHub Pages는 public 저장소에서만 무료입니다. 개인 식별 정보는 저장하지 않습니다.
