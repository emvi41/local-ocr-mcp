Windows x64 무설치 묶음. 풀고 `ocr.cmd --work <작업 폴더> doctor`로 점검한 뒤, README 3절의 `settings.json` 예시대로
Qwen Code에 MCP로 연결한다. 추가 설치·추가 반입은 없다.

- 안에 든 것: Python 3.14 임베디드, 휠(`MANIFEST.json`의 `wheels`), PP-OCRv5 ONNX 모델 4개, PDFium, Visual C++ 런타임(앱 로컬)
- 보안 검토: `MANIFEST.json`, `SHA256SUMS.txt`(이 릴리스에도 따로 첨부), zip 안 `LICENSES\`
- 측정값과 한계: `docs/measurements.md`. OCR은 완벽하지 않으며 `hold` 쪽은 사람이 그림을 보고 확인한다.
