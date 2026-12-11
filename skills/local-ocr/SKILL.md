---
name: local-ocr
description: PDF 지침의 쪽별 본문을 만든다. 글자층이 있으면 그대로 쓰고, 글자층이 없거나 글자가 그림인 부분은 PC 안의 OCR 엔진으로 읽는다. 지침 규칙 도출 전에, 또는 그림·스캔 쪽의 글자를 확인할 때 사용한다.
---

# PDF 본문 추출과 OCR (local-ocr)

이 도구는 PC 밖으로 아무것도 보내지 않는다. 너는 결과를 읽고 판단하며, 숫자·글자를 고쳐 쓰지 않는다.

## 0. 부르는 법

MCP 서버 `local-ocr`가 있으면 그 도구(`ocr_doctor`, `ocr_engines`, `ocr_run` 등)를 쓴다. 없으면 명령줄을 cmd 문법으로 한 줄씩 쓴다.

```
C:\SSISFrameStudio\workspace\local-ocr\ocr.cmd --work C:\SSISFrameStudio\workspace\ocr-work doctor --quick
```

아래 `OCR`은 `C:\SSISFrameStudio\workspace\local-ocr\ocr.cmd --work C:\SSISFrameStudio\workspace\ocr-work`를 줄인 것이다(무설치 묶음을 푼 폴더. 소스만 들인 PC는 `py -3.14 <폴더>\ocr.py --work …`). 실제 명령에는 전체를 쓴다. 한글이 깨져 보이면 `--work` 뒤에 `--ascii`를 넣는다.

- 명령은 2분 안에 끝나야 한다. 문서 전체 추출은 뒤에서 돌린다:
  `OCR job start -- run --pdf "D:\지침\2026 사업안내.pdf"` → 나온 `id`로 `OCR job status <id> --wait 100`을 `state`가 `done`이나 `failed`가 될 때까지 되풀이한다. `stopped`면 같은 명령으로 다시 시작한다(읽은 쪽은 건너뛴다).
  MCP의 `ocr_run`·`ocr_bench`는 처음부터 뒤에서 돈다. `ocr_job_status`로 확인한다.

## 1. 순서

0. 처음 연결했을 때 한 번 `OCR doctor --quick`(MCP: `ocr_doctor`): `ok`가 false면 `failed`에 적힌 점검 이름과 `detail`을 사람에게 알리고 멈춘다. 네가 파일을 고치거나 내려받지 않는다.
1. `OCR engines check`: 쓸 수 있는 엔진과 렌더러를 본다. `would_use`에 엔진이 둘이면 숫자를 두 엔진으로 교차 확인한다.
   - 엔진이 하나도 없으면 멈추고 사람에게 알린다. 그래도 `run`은 글자층 쪽을 추출하고, 그림 글자 쪽은 `missing`(원문 미확보)으로 남긴다.
   - 해시 상태가 `unverified`·`mismatch`인 엔진은 쓰지 않는다. 승인된 파일이면 사람이 `OCR engines pin <이름>`을 실행한다. 네가 `allow_unverified`를 켜지 않는다.
2. `OCR scan --pdf <PDF>`: 쪽마다 `plan`(text_layer·mixed·ocr·empty)을 본다. OCR이 필요한 쪽 수를 사람에게 알린다.
3. `OCR job start -- run --pdf <PDF>`: 끝나면 결과의 `outputs.pages_json`이 지침 장부 입력이다.
4. `quality`가 `pass`가 아닌 쪽(`hold_pages`, `missing_pages`)은 `OCR page --doc <doc_id> --page <쪽> --words`로 사유와 낮은 신뢰도 단어를 본다.
5. 목차 쪽이 있으면 목차 항목을 `제목<TAB>인쇄쪽` 줄로 파일에 적고 `OCR toc --doc <doc_id> --entries <파일> --offset <PDF쪽-인쇄쪽>`으로 대조한다.
6. 금액·비율 표가 있는 쪽은 `OCR table-check --doc <doc_id> --page <쪽>`으로 합계·순서를 검산한다.

## 2. 지켜야 할 것

- `hold` 쪽의 내용은 규칙을 만들 수는 있지만 판정 근거로 확정하지 않는다. 그 쪽에서 나온 규칙에는 "OCR 품질 미달 p.N(사유)"를 남기고 사람이 그림을 보고 확인하게 한다.
- `missing` 쪽은 원문이 없다. 내용을 짐작해서 채우지 않는다. 사람에게 그 쪽 번호와 사유를 알린다.
- 두 엔진이 다르게 읽은 숫자(`두 엔진 숫자 불일치`)는 어느 쪽이 맞는지 네가 정하지 않는다. 두 값을 함께 사람에게 보인다.
- `보이는 글자와 글자층의 위치가 어긋남` 경고는 글자층이 인쇄된 글자와 다른 자리에 있다는 뜻이다. 도구가 위치를 맞춰 대조했으나, `layer` 관문이 `fail`이면 글자층 값과 보이는 값이 다른 것이니 사람에게 보인다.
- 반복 머리글(`running`)과 도형으로 본 줄(`noise`)은 관문에서 빠진다. `noise`로 빠진 줄이 실제 글자라고 보이면 그 쪽을 사람에게 보인다.
- 엔진 설치·설정 변경·해시 고정은 사람이 한다. 너는 `config show`로 읽기만 한다.
