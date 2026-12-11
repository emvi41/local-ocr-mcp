# local-ocr: 폐쇄망 PC의 PDF 지침 본문 추출·OCR (MCP)

PDF 지침을 쪽별 본문으로 만든다. 글자층이 있는 글자는 그대로 쓰고, 글자층이 없거나 글자가 그림인 부분만
PC 안의 OCR 엔진으로 읽는다. 쪽·영역·좌표·신뢰도·엔진을 남기고, 품질 관문(신뢰도, 두 엔진 숫자 일치,
글자층 대조, 표 검산, 목차 대조)으로 쪽마다 `pass`·`hold`·`missing`을 매긴다.

- 네트워크를 쓰지 않는다. 엔진 실행 파일·모델은 저장소에 없다. 설정에 경로와 SHA-256만 적고, 해시가 맞을 때만 쓴다.
- 표준 라이브러리 + `vendor/py`(pdfminer.six, charset-normalizer 원문)만 쓴다. pip이 필요 없다.
- 결과 `pages.json`(스키마 `local-ocr/pages-1`)은 welfare-rule-audit 지침 장부의 쪽 입력이다.

판정은 이 도구가 하지 않는다. `pass`는 정해진 검사를 통과했다는 뜻이지 읽은 글자가 맞다는 보증이 아니다.

## 1. 설치 (그 PC: .md/.txt만 반입)

1. 이 저장소에서 `python make_bundle.py`로 `dist/local-ocr-bundle.txt` 한 파일을 만든다(파일마다 SHA-256 포함).
2. 그 파일만 반입한다. 그 PC에서:
   ```
   py -3.14 local-ocr-bundle.txt install C:\SSISFrameStudio\workspace\local-ocr-mcp
   py -3.14 local-ocr-bundle.txt check C:\SSISFrameStudio\workspace\local-ocr-mcp
   ```
   `install`은 파일을 쓰기만 하고 아무것도 지우지 않는다(작업 폴더·고친 설정 보존). `check`는 빠진 파일과
   내용이 다른 파일을 보고한다.
3. 작업 폴더를 정하고 설정을 만든다:
   ```
   py -3.14 C:\SSISFrameStudio\workspace\local-ocr-mcp\ocr.py --work C:\SSISFrameStudio\workspace\ocr-work config init
   ```

## 2. Qwen Code에 MCP로 등록

`settings.json`의 `mcpServers`에 더한다(기존 항목은 그대로 둔다). `timeout`은 밀리초다.

```json
"local-ocr": {
  "command": "py",
  "args": ["-3.14", "C:\\SSISFrameStudio\\workspace\\local-ocr-mcp\\ocr.py",
           "--work", "C:\\SSISFrameStudio\\workspace\\ocr-work", "mcp"],
  "timeout": 600000
}
```

스킬 `skills/local-ocr/SKILL.md`를 Qwen Code 스킬 폴더에 복사하면 Qwen이 쓰는 순서와 금지 사항을 읽는다.

MCP 도구: `ocr_engines`, `ocr_scan`, `ocr_run`(뒤에서 실행), `ocr_job_status`, `ocr_page`, `ocr_image`,
`ocr_gate`, `ocr_numbers`, `ocr_table_check`, `ocr_toc`, `ocr_bench`(뒤에서 실행).
MCP 서버가 없어도 같은 일을 명령줄로 할 수 있다(아래 4절).

## 3. 엔진 준비 (보안팀 승인 뒤)

| 엔진 | 설정 키 | 필요한 것 | 비고 |
|---|---|---|---|
| Windows.Media.Ocr | `engines.winocr` | Windows 10/11, 한국어 OCR 언어 기능 | 설치 파일 없음. `engines check`가 PowerShell로 WinRT 사용 가능 여부·한국어 인식기·언어 모드를 자동 확인 |
| Tesseract | `engines.tesseract` | `tesseract.exe`(설계 고정 버전 5.5.5), `kor.traineddata`, `eng.traineddata` | `exe`, `tessdata_dir` 경로 지정 |
| RapidOCR(PaddleOCR ONNX) | `engines.rapidocr` | RapidOCR-json 실행 파일과 한국어 det/cls/rec ONNX·keys 파일 | `command`(실행 파일), `models_dir`, `det`, `cls`, `rec`, `keys` |

쪽 그림 만들기(렌더러) 순서는 `render.order`: `winpdf`(Windows.Data.Pdf, 설치 파일 없음) → `command`(예: mutool,
pdftoppm. `argv`에 `{pdf}` `{page}` `{dpi}` `{out}` `{out_base}`) → `embedded`(PDF 안 그림만, 경고 남김).

```
OCR config set engines.tesseract.exe "C:\ocr\tesseract\tesseract.exe"
OCR config set engines.tesseract.tessdata_dir "C:\ocr\tesseract\tessdata"
OCR engines check
OCR engines pin tesseract
```

- 해시가 고정되지 않았거나 다르면(`unverified`·`mismatch`) 그 엔진을 쓰지 않는다. `engines pin`은 승인된 파일을
  확인한 사람이 실행한다. `allow_unverified`는 개발 PC용이다.
- `tessdata_dir`를 정하지 않으면 언어 모델 해시를 확인하지 못한다고 경고한다.
- WinOCR은 Windows 구성 요소라 해시 고정 대상이 아니다. PowerShell이 제한 언어 모드(ConstrainedLanguage)면
  WinRT를 못 쓰므로 `engines check`가 사유를 보인다.
- 엔진이 둘 이상이면 주 엔진(`engines.primary`)이 본문을, 보조 엔진(`engines.secondary`)이 숫자 교차 확인을 맡는다.

## 4. 명령

`OCR` = `py -3.14 C:\SSISFrameStudio\workspace\local-ocr-mcp\ocr.py --work C:\SSISFrameStudio\workspace\ocr-work`
(cp949 콘솔에서 한글이 깨지면 `--work …` 뒤에 `--ascii`).

| 명령 | 하는 일 |
|---|---|
| `engines check` / `engines pin <이름>` | 엔진·렌더러 사용 가능 여부와 해시 / 해시 고정 |
| `config init` / `config show` / `config set <키> <값>` | 설정 |
| `scan --pdf <PDF>` | 쪽마다 글자층 글자 수, 그림 역할, `plan`(text_layer·mixed·ocr·empty) |
| `run --pdf <PDF> [--pages 1-20] [--force-ocr]` | 추출과 OCR. 쪽별 캐시로 끊겨도 이어 감 |
| `job start -- run --pdf <PDF>` / `job status <id> --wait 100` | 2분이 넘는 실행을 뒤에서 |
| `page --doc <id> --page N [--words]` | 한 쪽의 본문·관문·경고(단어별 OCR 결과) |
| `regate --doc <id>` | 설정의 관문 값만 바꿔 다시 판정(OCR 재실행 없음) |
| `toc --doc <id> --entries <파일> --offset <PDF쪽-인쇄쪽>` | 목차 제목이 해당 쪽에 있는지 |
| `table-check --doc <id> --page N` | 합계 행·인원수 행의 순서 검산 |
| `numbers --a <글> --b <글>` | 두 글의 숫자 비교 |
| `image --image <png/jpg>` | 그림 한 장 OCR |
| `bench --pdf <PDF> [--limit 5]` | 글자층 쪽을 OCR로 읽어 글자층과 비교(CER, 숫자 재현율) |

## 5. 출력과 계약

`<work>/docs/<doc_id>/` 아래:

- `pages.json`: 지침 장부 입력(`schema/pages.schema.json`). 쪽마다 `text`, `source`(text_layer·ocr·mixed·empty·missing),
  `chars`(본문의 공백 아닌 글자 수), `measured_chars`(PDF 글자층에서 직접 센 글리프 수, 조립과 독립),
  `ocr_chars`, `quality.gate`(pass·hold·missing)와 `reasons`, `spans`(출처·엔진·bbox·신뢰도).
  `chars = measured_chars + ocr_chars`가 아니면 조립에서 글자가 빠지거나 겹친 것이다.
- `result.json`: 전체 결과(관문 세부, 정합 이동량, 잡음으로 뺀 줄).
- `pages/p0001.md` …, `index.md`: 사람이 읽는 쪽별 본문과 요약.

좌표는 pt, 쪽 CropBox 왼쪽 위가 원점이다. 쪽 번호는 PDF 쪽(인쇄 쪽 아님)이다.

## 6. 품질 관문

| 관문 | 기준(설정 `gates`) | 결과 |
|---|---|---|
| 신뢰도 | 단어 신뢰도 < 0.80인 단어가 15% 초과, 또는 숫자 신뢰도 < 0.90 | fail. 엔진이 신뢰도를 안 주면 unmeasured |
| 두 엔진 숫자 일치 | 겹치는 자리의 숫자를 두 엔진이 같게 읽었는지 | 엔진이 하나면 unverified(숫자 확정 불가) |
| 글자층 대조 | mixed 쪽에서 글자층과 OCR이 겹치는 숫자의 절반 넘게 다르면 | fail |
| 표 검산 | 합계·총계·소계 행 = 위 행의 합, 1인·2인… 행의 열이 오르다 한 번만 내려가는 자리 | fail / n/a |
| 목차 대조 | 정규화한 제목이 해당 쪽이나 다음 쪽에 있는지 | 항목별 |

- 판정: 관문이 모두 통과면 `pass`, 하나라도 fail이거나 숫자를 두 엔진으로 확인하지 못했으면(`require_two_engines`가 켜진 기본값) `hold`, 그림 속 글자를 못 읽었으면 `missing`.
- 같은 자리에 3쪽 이상 반복되는 머리말·쪽 번호는 본문에 남기되 관문에서 뺀다.
- 기호만 있는 줄, 한국어 문서에서 신뢰도 0.7 미만의 짧은 영문 조각, 보조 엔진이 아무것도 못 본 신뢰도 0.6 미만 줄은
  잡음으로 본문에서 빼고 `noise`에 남긴다(경고 표시).
- 글자층이 보이는 글자와 다른 자리에 있으면(예: 2쪽, 약 23pt 아래) 줄 대응으로 이동량을 구해 맞춘 뒤 대조한다.

## 7. 시험

```
python -X utf8 -W ignore::ResourceWarning -m unittest discover -s tests
```

- `tests/test_ocrkit.py`: 엔진 없이 돈다(가짜 엔진, 합성 PDF). 파서, 쪽 계획, 조립, 관문, 설정·해시, 작업, MCP 왕복,
  네트워크 호출 없음(AST 검사)까지.
- `tests/test_real_engines.py`: 있는 엔진만 실제로 돈다. Tesseract는 PATH, RapidOCR은 `OCRKIT_RAPIDOCR`(JSON 배열 명령),
  WinOCR은 Windows에서만.

## 8. 무엇을 어디서 확인했나

개발 환경(Linux, Python 3.14)에서 확인한 것과 그 PC에서만 확인할 수 있는 것을 나눈다.

| 항목 | 개발 환경 | 그 PC |
|---|---|---|
| 단위 시험(엔진 없음) 35개 | 통과 | 설치 뒤 다시 실행 필요 |
| Tesseract 어댑터 | 5.3.4(Linux, kor+eng)로 통과 | 5.5.5 Windows 실행 파일로 미확인 |
| RapidOCR 어댑터(JSON 줄 규약) | 규약 흉내 프로그램 + rapidocr 3.10.1 기본(중국어·영어) 모델로 통과 | RapidOCR-json 실행 파일과 한국어 모델로 미확인 |
| WinOCR, winpdf 렌더러(PowerShell WinRT) | 실행 불가(Windows 전용) | 미확인 |
| 해시 고정·검사 | 합성 파일로 통과 | 실제 승인 파일로 미확인 |
| 실제 사업안내 PDF | 아래 측정 | 미확인 |

실측은 `docs/measurements.md`에 있다. 한 문서의 결과를 다른 지침의 OCR 정확도로 일반화하지 않는다.
