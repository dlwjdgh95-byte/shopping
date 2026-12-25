# 가격 DB

해외 몰의 전 상품을 하루 한 번 받아, 가격이나 재고가 바뀐 날만 기록합니다. 할인 시기를 예측하고 채점할 때 쓰는 바탕 자료입니다.

- **몰 목록:** `data/shops.yaml`. 공개 상품 목록(`/products.json`)이 열려 있는 Shopify 몰만 넣습니다. 이용약관이 자동 수집을 금지한 몰은 `skip: terms`로 표시하고 받지 않습니다.
- **몰별 하루 요약:** `data/daily.csv`. 재고 있는 상품 수, 그중 할인 상품 수, 할인율 중앙값(%)입니다.
- **전체 기록:** [price-db 릴리스](https://github.com/dlwjdgh95-byte/shopping/releases/tag/price-db)의 `pricedb-날짜.sqlite.gz`. 가장 최근 파일에 처음부터의 기록이 모두 들어 있습니다.

## 실행

GitHub Actions가 매일 한국 시간 오전 6시 40분쯤 돌립니다. 손으로 돌리려면 다음과 같습니다.

```
pip install pyyaml
python3 -m pricedb --db pricedb.sqlite --only kestin.co
```

## 표

| 표 | 내용 |
| --- | --- |
| `events` | 바뀐 날의 가격, 정가, 재고. `listed=0`은 몰에서 내려감 |
| `variants` | 사이즈별 현재 상태 |
| `products` | 브랜드, 이름, 주소(`handle`), 처음 본 날 |
| `runs` | 몰별 하루 실행 결과 |
| `sale_pages` | 몰이 세일 페이지를 공개한 날. 과거 세일 날짜의 근거 |

가격은 통화 단위에 100을 곱한 정수입니다. 통화는 `shops`에 있습니다.

## 상태

| 상태 | 뜻 |
| --- | --- |
| `ok` | 전 상품을 받음 |
| `partial` | 25,000개가 넘어 나눠 받은 몰(END.). 일부 빠질 수 있어, 사라진 상품은 판정하지 않음 |
| `suspect` | 상품 수가 직전의 70% 아래로 줄어 의심됨. 받은 가격은 기록하되 사라진 상품은 판정하지 않음 |
| `failed` | 못 읽음. 그 몰은 전날 상태로 남음 |

`failed`와 `suspect`가 새로 생기면 텔레그램으로 알립니다. 상품은 이틀 연달아 안 보일 때 내려간 것으로 봅니다.

## 지키는 것

접속 규칙(robots.txt)을 확인하고, 같은 몰에는 요청 사이에 1초를 쉬며, 막는 몰은 우회하지 않습니다. 로그인과 구매는 하지 않습니다.
