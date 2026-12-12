# 2026 국민기초 생활보장 사업안내.pdf OCR 결과

- 문서 번호(doc_id): 2c9a698db1db
- 실행: GitHub Actions run 48936402404, 커밋 8deec9f8b093aec9394be8ffea306f92a5c63d3c, local-ocr 0.2.0, 기본 설정(PP-OCRv5 + 확인 판독)
- 러너: AMD EPYC 9V45 96-Core Processor 2코어 4스레드, 16GB, 실행 1059초
- 쪽 수 545, 판정 {"hold":32,"pass":513}, 쪽 계획 {"ocr":24,"mixed":114,"text_layer":406,"empty":1}, 오류 0
- pages/ 는 쪽별 본문(md), 50MB를 넘는 파일은 .gz로 압축해 두었다

## 쪽 판정 집계(tools/gate_summary.py)

- result=hold source=mixed pages=25
- result=hold source=ocr pages=4
- result=hold source=text_layer pages=3
- result=pass source=empty pages=1
- result=pass source=mixed pages=89
- result=pass source=ocr pages=20
- result=pass source=text_layer pages=403
- reason="글자로 보이는데 읽지 못한 곳 N곳(줄을 못 찾았을 수 있음)" pages=31 examples=p1,p26,p47,p57,p122
- reason="낮은 신뢰도 단어 N/N(N%)" pages=2 examples=p515,p518
- reason="두 엔진 숫자 불일치 N건" pages=2 examples=p515,p518
- reason="신뢰도 낮은 숫자" pages=2 examples=p515,p518
- check=coverage state=fail pages=31
- check=confidence state=fail pages=2
- check=numbers state=fail pages=2

## 파일

| 파일 | 크기 |
|---|---|
| index.md | 0MB |
| pages-2.json | 14.3MB |
| pages.json | 4.2MB |
| result.json | 11.1MB |
