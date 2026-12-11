# local-ocr: 폐쇄망 PC의 PDF 지침 본문 추출·OCR (MCP)

PDF 지침을 쪽별 본문으로 만든다. 글자층이 있는 글자는 그대로 쓰고, 글자층이 없거나 글자가 그림인 부분만
PC 안의 OCR 엔진으로 읽는다. 쪽·영역·좌표·신뢰도·엔진을 남기고, 품질 관문(신뢰도, 두 엔진 숫자 일치,
글자층 대조, 표 검산, 목차 대조)으로 쪽마다 `pass`·`hold`·`missing`을 매긴다.

- **무설치 묶음**(Windows x64 zip 하나)에 파이썬, 라이브러리, PDF 렌더러(PDFium), 한국어 OCR 모델(PP-OCRv5),
  Visual C++ 런타임이 모두 들어 있다. 풀고 Qwen Code `settings.json`에 MCP만 연결하면 된다.
- 네트워크를 쓰지 않는다. 모델·사전은 묶음 안 파일만 쓰고, OCR 작업 프로세스는 소켓 연결 자체를 막는다.
- 결과 `pages.json`(스키마 `local-ocr/pages-1`)은 welfare-rule-audit 지침 장부의 쪽 입력이다. 같은 실행이
  `pages-2.json`(스키마 `local-ocr/pages-2`: 줄·숫자·표 칸·제목 수준·책갈피·쪽 관문)도 쓴다.
- 사내 반입·`settings.json` 연결 절차: `docs/IMPORT.md`.

판정은 이 도구가 하지 않는다. `pass`는 정해진 검사를 통과했다는 뜻이지 읽은 글자가 맞다는 보증이 아니다.
OCR은 완벽할 수 없다. 측정값은 `docs/measurements.md`에 있다.

## 0. 반입 조건 체크리스트

| 조건 | 어떻게 지키나 | 확인 방법 |
|---|---|---|
| 추가 설치·추가 반입 없음 | zip 하나에 `python\`(임베디드 파이썬 3.14 + 라이브러리), `app\`, `models\`가 다 있음. pip·설치 프로그램·관리자 권한을 쓰지 않음 | `doctor`의 `python`·`libs` |
| VC++ 런타임 | `msvcp140*.dll`·`vcruntime140*.dll`을 `python\`에 같이 넣음(앱 로컬). 시스템 재배포 패키지가 없어도 됨 | `doctor`의 `dlls`(모든 .pyd/.dll의 가져오기 DLL을 정적으로 대조), `vc_runtime`(실제로 읽힌 DLL 위치) |
| 모델·렌더러 포함 | 검출 PP-OCRv5, 한국어 인식 PP-OCRv5·PP-OCRv4 모델 3개(해시 고정), PDFium(pypdfium2) | `doctor`의 `models`·`engines` |
| 어느 폴더에 풀어도 동작 | 모든 경로가 묶음 기준 상대 경로(`{root}`), 파이썬 경로 파일(`._pth`)도 상대 경로 | CI가 `C:\오프라인 테스트\풀린 곳`에 풀어 시험 |
| 첫 실행에도 내려받기 0건 | 라이브러리의 자동 내려받기를 끄고, OCR 작업 프로세스의 소켓 연결을 막음. 모델이 없으면 내려받지 않고 오류 | `doctor`의 `ocr`(실제 OCR 한 쪽), CI는 프록시를 죽은 주소로 두고 실행 |
| 바뀐 파일 없음 | 모든 파일의 SHA-256 목록(`SHA256SUMS.txt`) | `doctor`의 `files` 또는 `package verify` |
| 보안 검토 자료 | `MANIFEST.json`(버전·출처·해시), `SHA256SUMS.txt`, `LICENSES\` | 묶음 최상위 |

## 1. 무설치 묶음 받기와 반입

1. GitHub Release에서 `local-ocr-<버전>-win-x64.zip`과 `.zip.sha256`을 받는다(빌드: `.github/workflows/portable.yml`,
   `tools/build_portable.py`. 바이너리·모델은 git에 없다).
2. 반입 전 zip 해시를 확인한다: `certutil -hashfile local-ocr-<버전>-win-x64.zip SHA256` 값이 `.sha256` 파일과 같아야 한다.
3. 보안팀 검토 자료: zip 안 `MANIFEST.json`(파이썬·휠·모델·런타임의 버전, 받은 곳, SHA-256), `SHA256SUMS.txt`(파일마다),
   `LICENSES\`(파이썬, 휠마다, 모델 Apache-2.0, VC++ 런타임 안내).

## 2. 풀고 점검

아무 폴더에나 푼다. 예: `C:\SSISFrameStudio\workspace\local-ocr`.

```
C:\SSISFrameStudio\workspace\local-ocr\ocr.cmd --work C:\SSISFrameStudio\workspace\ocr-work doctor
```

`"ok": true`면 끝이다. 각 줄(`files`, `python`, `libs`, `vc_runtime`, `dlls`, `models`, `engines`, `ocr`)의
`ok`가 false면 `detail`에 무엇이 빠졌는지 나온다. `ocr`은 묶음 안 시험 쪽(사업안내 이미지 쪽)을 실제로 읽어 CER을 보인다.
`--quick`은 실제 OCR을 건너뛴다.

## 3. Qwen Code에 MCP로 등록

사용자 설정 `%USERPROFILE%\.qwen\settings.json`(또는 작업 공간의 `.qwen\settings.json`)의 `mcpServers`에 더한다.
기존 항목은 그대로 둔다. `command`는 묶음 안 `python.exe`의 절대 경로다(`ocr.cmd`가 아니다: .cmd는 셸 없이 실행되지
않을 수 있다). `timeout`은 밀리초다.

```json
{
  "mcpServers": {
    "local-ocr": {
      "command": "C:\\SSISFrameStudio\\workspace\\local-ocr\\python\\python.exe",
      "args": ["-X", "utf8",
               "C:\\SSISFrameStudio\\workspace\\local-ocr\\app\\ocr.py",
               "--work", "C:\\SSISFrameStudio\\workspace\\ocr-work",
               "mcp"],
      "cwd": "C:\\SSISFrameStudio\\workspace\\local-ocr",
      "timeout": 600000
    }
  }
}
```

Qwen Code를 다시 열고 `/mcp`로 `local-ocr`가 연결됐는지 본 뒤, 처음 한 번 `ocr_doctor` 도구를 부른다.
스킬 `app\skills\local-ocr\SKILL.md`를 Qwen Code 스킬 폴더에 복사하면 Qwen이 쓰는 순서와 금지 사항을 읽는다.

MCP 도구: `ocr_doctor`, `ocr_engines`, `ocr_scan`, `ocr_run`(뒤에서 실행), `ocr_job_status`, `ocr_page`, `ocr_image`,
`ocr_gate`, `ocr_numbers`, `ocr_table_check`, `ocr_toc`, `ocr_bench`(뒤에서 실행).

## 3a. 엔진

| 엔진 | 설정 키 | 들어 있나 | 쓰임 |
|---|---|---|---|
| PP-OCRv5 한국어(ONNX) | `engines.ppocr` | 묶음에 포함(기본) | 본문. 검출 `ch_PP-OCRv5_det_mobile`, 인식 `korean_PP-OCRv5_rec_mobile` |
| PP-OCRv4 한국어(ONNX) | `engines.ppocr_num` | 묶음에 포함 | 두 엔진 숫자 확인용 두 번째 판독. 검출은 같고 인식 모델(`korean_PP-OCRv4_rec_mobile`)이 다르다 |
| Windows.Media.Ocr | `engines.winocr` | Windows 구성 요소 | 한국어 OCR 언어 기능이 깔린 PC에서만. 보조 |
| Tesseract | `engines.tesseract` | 없음(선택) | 보안팀이 따로 승인한 경우만. `exe`, `tessdata_dir` 지정 후 `engines pin` |
| RapidOCR-json | `engines.rapidocr` | 없음(선택) | 외부 실행 파일을 쓰는 예전 방식 |

서버 검출기(`ch_PP-OCRv5_det_server`)와 중국어 서버 인식기는 CI 측정에서 더 나빠 묶음에서 뺐다(`docs/measurements.md` §5).
쪽 그림은 `render.order` 순서(`pdfium` → `winpdf` → `command` → `embedded`)로 만든다. 묶음에서는 PDFium이 쓰인다.
모델 해시는 `models\models.lock.json`으로 자동 고정되며, 다르면 그 엔진을 쓰지 않는다.

## 3b. .md/.txt만 반입되는 PC (예전 방식)

zip을 들일 수 없으면 `python make_bundle.py`로 만든 `dist/local-ocr-bundle.txt`(소스 원문만)를 반입해
`py -3.14 local-ocr-bundle.txt install <폴더>`로 푼다. 이때는 OCR 엔진이 없으므로 Windows OCR이나 따로 승인된
Tesseract만 쓸 수 있다.

## 4. 명령

`OCR` = `C:\SSISFrameStudio\workspace\local-ocr\ocr.cmd --work C:\SSISFrameStudio\workspace\ocr-work`
(cp949 콘솔에서 한글이 깨지면 `--work …` 뒤에 `--ascii`).

| 명령 | 하는 일 |
|---|---|
| `doctor [--quick]` | 묶음 자체 점검(체크리스트 0절) |
| `package verify` | 모든 파일을 `SHA256SUMS.txt`와 대조 |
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
| `bench --pdf <PDF> [--gt <폴더>] [--degrade all] [--engines a,b]` | 글자층 쪽은 글자층과, 정답 파일이 있는 쪽은 줄마다 비교(CER, 숫자 재현율). `--degrade`는 나쁜 스캔 흉내 |
| `truth bench --pdf bench/synth/synth.pdf --truth bench/synth/truth.json --variants pdf,img300,skew3,low100` | 모든 줄·숫자·표 칸·제목을 아는 합성 지침과 그 스캔 흉내 사본(기울기·저해상도·잡음)으로 CER, 숫자 오류율, 표 칸 구조·글자 정확도, 제목 재현율·정밀도·수준 정확도 |
| `truth variant --pdf <PDF> --out <PDF> --kind skew3` | 스캔 흉내 사본 만들기(img300·scan200·scan150·low100·low75·skew1·skew3·skew5·dirty) |

## 5. 출력과 계약

`<work>/docs/<doc_id>/` 아래:

- `pages.json`: 지침 장부 입력(`schema/pages.schema.json`). 쪽마다 `text`, `source`(text_layer·ocr·mixed·empty·missing),
  `chars`(본문의 공백 아닌 글자 수), `measured_chars`(PDF 글자층에서 직접 센 글리프 수, 조립과 독립),
  `ocr_chars`, `quality.gate`(pass·hold·missing)와 `reasons`, `spans`(출처·엔진·bbox·신뢰도).
  `chars = measured_chars + ocr_chars`가 아니면 조립에서 글자가 빠지거나 겹친 것이다.
- `result.json`: 전체 결과(관문 세부, 정합 이동량, 잡음으로 뺀 줄).
- `pages/p0001.md` …, `index.md`: 사람이 읽는 쪽별 본문과 요약.

- `pages-2.json`: 설계 §8.1 쪽 계약(`schema/pages-2.schema.json`, 고정 예제 `schema/examples/`). pages-1의 칸에 더해
  쪽마다 `lines`(글·bbox·출처·신뢰도·여백/반복 표시), `numbers`(값·원문·bbox·신뢰도·두 판독 일치),
  `tables`(행·열·rowspan·colspan·머리 행·칸 bbox·칸 신뢰도), `headings`(글·수준·근거: 책갈피/번호 체계/글꼴),
  `gate`(결과·사유·관문별 상태), 문서에 `bookmarks`(제목·쪽·수준).

좌표는 pt, 쪽 CropBox 왼쪽 위가 원점이다. 쪽 번호는 PDF 쪽(인쇄 쪽 아님)이다.

### 5a. 표와 쪽 그림 다듬기

- 표: 글자층 쪽은 PDF의 선(테두리·얇은 막대·음영)으로, 그림 쪽은 그림의 가로·세로 선으로 격자를 찾아 병합 칸까지
  나눈다. 그림에서 찾은 격자는 2행 이상만 표로 본다(설정 `tables.raster_min_rows`, 기본 2; 1행 격자는 글자 획·밑줄이
  우연히 만난 것이 대부분). 그림 표의 칸은 칸마다 잘라 한 장에 쌓아 다시 읽고(설정 `tables.reread`: `suspect` 기본, `all`, `none`),
  칸 숫자는 두 번째 판독과 대조한다(관문 `cells`). 표 안의 OCR 글은 칸 단위 구간으로 바뀐다.
- 쪽 그림(설정 `preprocess`): 기울기 보정(`deskew`, ±8° 안, 0.15° 미만은 그대로), 원본 그림이 200dpi 미만이면 300dpi로
  3차 보간으로 확대(`lowres_dpi`, `target_dpi`, `interpolation`=cubic·lanczos·linear, `sharpen`=0). 결과 좌표는 원래 쪽 좌표로 되돌려 적는다.

## 6. 품질 관문

| 관문 | 기준(설정 `gates`) | 결과 |
|---|---|---|
| 신뢰도 | 단어 신뢰도 < 0.80인 단어가 15% 초과, 또는 숫자 신뢰도 < 0.90(두 판독이 숫자를 같게 읽은 줄은 제외, `confirmed_low_conf_ok`) | fail. 엔진이 신뢰도를 안 주면 unmeasured |
| 두 엔진 숫자 일치 | 겹치는 자리의 숫자를 두 엔진이 같게 읽었는지. 확인 판독이 소수점·쉼표만 빠뜨린 경우(4.17↔417)는 숫자가 같으면 일치로 보고 `digits_only`로 표시(`separator_from_primary`), 글머리 ○를 0으로 읽은 경우(2025↔02025)도 일치(`zero_bullet_ok`) | 엔진이 하나면 unverified(숫자 확정 불가) |
| 읽지 않은 글자 | 단어 상자 밖에 남은 잉크(표 선 제외) 중 그 쪽 글자 크기의 줄 조각(가로 2글자 이상). 확인 판독은 첫 판독의 상자를 다시 읽으므로 검출이 놓친 줄은 이 관문만 잡는다(`check_coverage`, 세부값 `coverage`) | fail |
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
- `tests/test_quality.py`: 기울기 보정·확대·좌표 되돌림, 표 격자(벡터·그림)·병합 칸·칸 시트·칸 숫자 관문, 채점기.
- `tests/test_contract.py`: pages-2를 스키마(jsonschema가 있으면)와 계약 항목으로 검사하고 `schema/examples/`의 고정 예제와
  같은지 본다(의도한 변경이면 `python tests/test_contract.py --write`로 다시 만든다).
- `tests/test_real_engines.py`: 있는 엔진만 실제로 돈다. Tesseract는 PATH, RapidOCR은 `OCRKIT_RAPIDOCR`(JSON 배열 명령),
  WinOCR은 Windows에서만.

## 8. 무엇을 어디서 확인했나

개발 환경(Linux, Python 3.14)에서 확인한 것과 그 PC에서만 확인할 수 있는 것을 나눈다.

| 항목 | 개발 환경 | 그 PC |
|---|---|---|
| 시험 89개(개발 환경에 없는 RapidOCR 명령·WinOCR이 필요한 3개는 건너뜀) | 86개 통과 | Windows CI에서 묶음과 같은 고정 라이브러리로 실행(`portable.yml` build 작업) |
| Tesseract 어댑터 | 5.3.4(Linux, kor+eng)로 통과 | 5.5.5 Windows 실행 파일로 미확인 |
| RapidOCR 어댑터(JSON 줄 규약) | 규약 흉내 프로그램 + rapidocr 3.10.1 기본(중국어·영어) 모델로 통과 | RapidOCR-json 실행 파일과 한국어 모델로 미확인 |
| WinOCR, winpdf 렌더러(PowerShell WinRT) | 실행 불가(Windows 전용) | 미확인 |
| 해시 고정·검사 | 합성 파일로 통과 | 실제 승인 파일로 미확인 |
| 실제 사업안내 PDF | 아래 측정 | 미확인 |

실측은 `docs/measurements.md`에 있다. 한 문서의 결과를 다른 지침의 OCR 정확도로 일반화하지 않는다.
