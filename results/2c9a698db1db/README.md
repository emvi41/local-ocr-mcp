# 2026 국민기초 생활보장 사업안내.pdf OCR 결과

- 문서 번호(doc_id): 2c9a698db1db
- 실행: GitHub Actions run 48868010710, 커밋 c4f70242a4193927c99842e5ec4b634dfeac2f9a, local-ocr 0.2.0, 기본 설정(PP-OCRv5 + 확인 판독)
- 러너: INTEL(R) XEON(R) PLATINUM 8573C 2코어 4스레드, 16GB, 실행 2455초
- 쪽 수 545, 판정 {"hold":20,"pass":525}, 쪽 계획 {"ocr":24,"mixed":93,"text_layer":427,"empty":1}, 오류 0
- pages/ 는 쪽별 본문(md), 50MB를 넘는 파일은 .gz로 압축해 두었다

## 쪽 판정 집계(tools/gate_summary.py)

- result=hold source=mixed pages=10
- result=hold source=ocr pages=7
- result=hold source=text_layer pages=3
- result=pass source=empty pages=1
- result=pass source=mixed pages=83
- result=pass source=ocr pages=17
- result=pass source=text_layer pages=424
- reason="글자로 보이는데 읽지 못한 곳 N곳(줄을 못 찾았을 수 있음)" pages=14 examples=p1,p26,p142,p196,p246
- reason="두 엔진 숫자 불일치 N건" pages=5 examples=p3,p105,p283,p515,p518
- reason="보이는 숫자와 글자층 숫자가 대부분 다름(N/N)" pages=2 examples=p197,p307
- reason="낮은 신뢰도 단어 N/N(N%)" pages=2 examples=p515,p518
- reason="신뢰도 낮은 숫자" pages=2 examples=p515,p518
- reason="표 칸 숫자 확인 실패 N칸" pages=1 examples=p142
- check=coverage state=fail pages=14
- check=numbers state=fail pages=5
- check=layer state=fail pages=2
- check=confidence state=fail pages=2
- check=cells state=fail pages=1

## 파일

| 파일 | 크기 |
|---|---|
| index.md | 0MB |
| pages-2.json | 14.3MB |
| pages.json | 4.2MB |
| result.json | 11MB |
