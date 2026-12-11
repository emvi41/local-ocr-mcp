# 사내 반입·연결 절차 (폐쇄망 Windows 11 PC, Qwen Code)

이 절차는 CI `settings` 작업이 그대로 따라 한다: zip을 `C:\SSISFrameStudio\workspace`에 풀고, 다른 항목이 이미 있는
`settings.json`에 아래 항목만 더하고, 네트워크를 끊은 채(죽은 프록시) PATH에 파이썬이 없는 상태에서 그 항목으로만
서버를 띄워 `ocr_run` → `ocr_job_status` → `pages.json`·`pages-2.json`까지 확인한다(`tools/mcp_settings_check.py`).

## 1. 반입할 것

| 파일 | 크기·성격 | 반입 필요 |
|---|---|---|
| `local-ocr-<버전>-win-x64.zip` | 실행 파일·모델이 든 무설치 묶음(CI 빌드 약 127MB, 2026-12-11. 정확한 크기·해시는 함께 받는 .sha256과 SHA256SUMS) | 필수. 보안팀 승인 대상 |
| `local-ocr-<버전>-win-x64.zip.sha256` | 텍스트(해시 한 줄) | 필수(무결성 확인) |
| `SHA256SUMS.txt`, `MANIFEST.json` | 텍스트. zip 안에도 같은 것이 있음 | 보안 검토용(선택) |

그 밖에 추가로 들일 것은 없다. 파이썬·라이브러리·PDF 렌더러·OCR 모델 3개·VC++ 런타임이 zip 안에 있고, 설치 프로그램·pip·
관리자 권한·인터넷을 쓰지 않는다. Qwen Code용 스킬(`app\skills\local-ocr\SKILL.md`)도 zip 안에 있다.

보안팀 검토 자료(zip 최상위): `MANIFEST.json`(파이썬·휠·모델·런타임의 버전, 받은 곳, SHA-256), `SHA256SUMS.txt`(파일마다),
`LICENSES\`. 모델은 PaddleOCR PP-OCRv5/PP-OCRv4(Apache-2.0, RapidAI ONNX 변환본, 해시 고정).

## 2. 확인하고 풀기

```
certutil -hashfile local-ocr-<버전>-win-x64.zip SHA256
```

출력 해시가 `.zip.sha256` 파일의 값과 같아야 한다. 아무 폴더에나 풀 수 있다(경로에 공백·한글 가능). 예:
`C:\SSISFrameStudio\workspace\local-ocr`.

```
C:\SSISFrameStudio\workspace\local-ocr\ocr.cmd --work C:\SSISFrameStudio\workspace\ocr-work doctor
```

`"ok": true`면 된다. 2분 제한 안에 끝난다(Windows CI에서 실제 OCR 한 쪽 포함 14초, 2026-12-11).

## 3. settings.json에 더할 항목

`%USERPROFILE%\.qwen\settings.json`(또는 작업 공간 `.qwen\settings.json`)의 `mcpServers` 안에 아래 `"local-ocr"` 항목만
더한다. 이미 있는 항목(`oracle19c-mcp`, `ssis-api`, `gitlab` 등)과 다른 설정은 건드리지 않는다. `mcpServers`가 없으면
그 칸을 새로 만든다. 경로 세 군데는 실제로 푼 곳에 맞춘다(JSON이라 `\`는 `\\`로 쓴다).

```json
"local-ocr": {
  "command": "C:\\SSISFrameStudio\\workspace\\local-ocr\\python\\python.exe",
  "args": ["-X", "utf8",
           "C:\\SSISFrameStudio\\workspace\\local-ocr\\app\\ocr.py",
           "--work", "C:\\SSISFrameStudio\\workspace\\ocr-work",
           "mcp"],
  "cwd": "C:\\SSISFrameStudio\\workspace\\local-ocr",
  "timeout": 600000
}
```

- `command`는 묶음 안 `python.exe`다. `ocr.cmd`나 PC의 `py`가 아니다(.cmd는 셸 없이 실행되지 않을 수 있고, PC의
  Python 3.14.3에는 OCR 라이브러리가 없다).
- `--work` 폴더는 없으면 만든다. 결과·캐시·작업 기록이 여기 쌓인다.
- `timeout`(밀리초)은 도구 한 번 호출의 한도다. 긴 문서는 `ocr_run`이 기본으로 뒤에서 실행되고 작업 ID를 바로
  돌려주므로 2분 제한에 걸리지 않는다.

## 4. 연결 확인

1. Qwen Code를 다시 연다. `/mcp`에 `local-ocr`가 연결됨으로 보이고 도구 12개(`ocr_doctor` … `ocr_bench`)가 나온다.
2. `ocr_doctor`를 한 번 부른다(`ok: true`).
3. 지침 PDF 하나로 `ocr_run`(작업 ID) → `ocr_job_status`(`wait` 100초씩)를 `done`까지 부른다.
4. 결과 폴더 `<work>\docs\<doc_id>\`에 `pages.json`(local-ocr/pages-1), `pages-2.json`(local-ocr/pages-2), `result.json`,
   `index.md`, `pages\p0001.md`…가 생긴다. `hold`·`missing` 쪽은 `index.md`의 사유를 보고 사람이 그림을 확인한다.

## 5. 결과를 welfare-rule-audit에 넘기기

| 파일 | 스키마 | 받는 쪽 |
|---|---|---|
| `pages.json` | `schema/pages.schema.json` (`local-ocr/pages-1`) | 현재 welfare-rule-audit `rulekit/guideline.py`가 받는 형식(바뀌지 않음) |
| `pages-2.json` | `schema/pages-2.schema.json` (`local-ocr/pages-2`) | 설계 §8.1·§14의 쪽 계약(줄·숫자 두 판독 일치·표 칸·제목 수준·책갈피·쪽 관문). 받는 쪽 구현은 welfare-rule-audit 몫이며 아직 없음 |

고정 예제: `schema/examples/pages-2-text-layer.json`(글자층 쪽), `schema/examples/pages-2-ocr.json`(OCR 쪽, 두 판독 불일치 → hold).

## 6. 문제가 생기면

| 증상 | 확인 |
|---|---|
| `/mcp`에 안 보임 | `settings.json` 문법(쉼표·`\\`), `command` 경로가 실제 `python.exe`인지 |
| `doctor`의 `dlls`·`vc_runtime` 실패 | 풀 때 파일이 빠졌는지: `ocr.cmd --work W package verify` |
| 모든 쪽 `hold` | 두 번째 판독(`ppocr_num`) 모델이 있는지(`ocr_engines`). 하나뿐이면 숫자를 확정하지 않는 것이 기본값 |
| 한글이 깨져 보임 | 명령 창에서만 그렇다면 `--work …` 뒤에 `--ascii` |
