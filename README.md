# shopping

사고 싶은 물건이 내 조건에 맞게 싸게 나오면 자동으로 찾아 텔레그램으로 알려 줍니다.

- 해외직구·일본 중고 가격 감시(지금은 꺼 둠): [docs/pricewatch.md](docs/pricewatch.md)
- 무엇을 볼지, 사이즈, 기준 가격: [data/watch.yaml](data/watch.yaml)
- 국내외 편집샵 약 580곳의 날마다 가격 기록: [docs/pricedb.md](docs/pricedb.md)
- 테스트: `pip install pyyaml pytest && python3 -m pytest tests`

가격 감시는 closet 레포의 PR #7(커밋 5c3ade1)에서 옮겨 왔습니다.
