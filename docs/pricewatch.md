# 핫딜 감시 (pricewatch)

해외 몰에서 **내 사이즈 재고가 있고 정가 대비 30% 이상 할인**인 상품이 나오면 텔레그램으로 알려 줍니다.
GitHub Actions가 매시간 돌립니다(`.github/workflows/pricewatch.yml`).

```
pip install pyyaml
python3 -m pricewatch --dry-run   # 지금 조건에 맞는 딜 출력(알림·기록 없음)
python3 -m pricewatch             # 새 딜만 텔레그램으로 보내고 data/watch_state.json 갱신
```

## 설정: `data/watch.yaml`
- `rules.min_discount`: 알림 기준 할인율(기본 30%). watch마다 `min_discount`, `max_price`(이 값 이하면 할인율 무관)로 덮어쓸 수 있음.
- `sizes`: 분류별 내 사이즈. 몰마다 표기가 다르면 `shops.<몰>.sizes`에 추가.
  신발은 발 255mm·발볼 넓음 → 260~265(UK 7~7.5, US 8~8.5, EU 41~42).
- `types`: 몰의 상품 종류 → 사이즈 분류. 없는 종류는 감시하지 않음.
- `shops`: Shopify 몰(공개 `/products.json`). `max_pages`는 250개 단위 페이지 수.
- `watches`: 몰 + `vendors`/`types`/`keywords`/`tags`(몰이 붙인 태그) 조건.

## 일본 중고 (`flea:`)
- 검색어마다 마켓 기본 정렬의 상위 결과(PayPay 100개, 라쿠마 40개)를 보고, 브랜드·제외어·엔화 상한·사이즈로 거른다.
  robots.txt가 막는 정렬·가격 필터는 쓰지 않으므로 검색어를 브랜드+종류로 구체적으로 둔다.
- 처음 보는 매물만 상세 페이지를 열어 사이즈를 확인(한 번 실행에 최대 20개). 사이즈 표기가 없으면 제목에서 찾고, 그래도 없으면 "확인 필요"로 알린다.
- 브랜드마다 사이즈가 다르면 watch에 `sizes: [M]`처럼 직접 지정(옷장 EG 아우터는 M).
- 처음 보는 매물이거나 알린 값보다 내려갔을 때만 알림. 검색에서 14일 동안 안 보이면 기록 삭제.
- 사이즈가 안 맞아 넘긴 매물은, 나중에 사이즈 설정을 바꿔 맞게 되면 알림.

## 알림 규칙
- 한 번 알린 상품은 **더 싸질 때만** 다시 알림. 세일이 끝나거나 내 사이즈가 품절되면 기록을 지워, 다음 세일 때 다시 알림.
- 몰을 못 읽으면 그 사실도 텔레그램으로 알림. 계속 실패하면 처음 한 번만, 복구된 뒤 다시 실패하면 또 알림.
- 못 읽은 몰·마켓의 알림 기록은 지우지 않음(복구 뒤 같은 상품을 또 알리지 않게).
- 텔레그램으로 보내지 못한 상품은 기록하지 않고 실행을 실패로 끝냄(다음 실행에서 그것만 다시 보냄).

## 대상 몰과 접속 확인 (2026-12-01, 클라우드에서 직접 접속)
| 사이트 | 결과 | 방법 |
|---|---|---|
| YMC 공식몰 (youmustcreate.com) | 가격·사이즈별 재고 읽힘 | **감시 중** |
| Union Los Angeles (Kapital 등) | 읽힘 | **감시 중** (Kapital) |
| Goodhood, Cultizm(orSlow) | 읽힘, 상품이 2,500개 이상이라 매시간 전체 읽기는 과함 | 필요하면 추가 |
| Engineered Garments 공식 | 온라인 판매 없음(브랜드 사이트) | 취급 편집숍으로 |
| SSENSE, Grailed | Cloudflare 봇 확인으로 차단 | 사이트 자체 알림(위시리스트 세일 메일, Grailed 찜 가격 인하 알림) |
| Mr Porter | 403 차단 | 사이트 자체 알림 |
| eBay | 공식 Browse API(개발자 키 필요) | 다음 단계 |
| PayPay 플리마(일본 중고) | 검색·상세 페이지 읽힘(robots 허용 범위) | **감시 중** (Buyee로 구매) |
| 라쿠마(일본 중고) | 검색·상세 페이지 읽힘 | **감시 중** (Buyee로 구매) |
| 메루카리 | 검색 결과가 robots.txt로 막힌 API(/v2/)에서만 나옴 | 불가 |
| Buyee·ZenMarket·FromJapan의 메루카리 검색 | 자동 접속 403 | 불가 |

차단된 곳은 브라우저 위장 등으로 **우회하지 않습니다**(약관 위반). 요청은 정직한 User-Agent, robots.txt 확인, 1초 간격으로 보냅니다.

## 처음 설정할 것
레포 Settings → Secrets and variables → Actions에 `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`를 추가해야 Actions에서 알림이 갑니다.
예약 실행은 레포에 60일간 활동이 없으면 GitHub가 멈출 수 있습니다(알림 기록 커밋이 생기면 유지됨).
