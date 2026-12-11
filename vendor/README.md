# vendor/py: 순수 파이썬 라이브러리 원문

그 PC에는 파이썬 패키지를 설치할 수 없어서, PDF 글자층을 읽는 라이브러리의 원문을 넣었다.
`ocrkit/__init__.py`가 실행될 때 이 폴더를 import 경로 맨 앞에 더한다.

| 배포 이름 | 버전 | import 이름 | 쓰는 곳 |
|---|---|---|---|
| pdfminer.six | 20260107 | pdfminer | 글자층 글리프·좌표, 그림 객체, 책갈피 |
| charset-normalizer | 3.5.1 | charset_normalizer | pdfminer가 요구 |

출처: welfare-guideline-code-audit 저장소의 `vendor/py`(그 저장소의 `tools/vendor_py.py`가 만든 것)에서
두 라이브러리만 그대로 복사했다. 파일 61개의 SHA-256은 `py/VENDORED.json`이며 원래 저장소의 값과 모두 같다.

원문과 다른 곳(원래 저장소에서 바꾼 그대로):

- `pdfminer/pdfdocument.py`: 컴파일된 `cryptography`가 없으면 `pdfminer/_kit_aes.py`(순수 파이썬 AES-CBC)를 쓴다.
  암호화된 PDF를 열 때만 쓰인다.
- `pdfminer/cmapdb.py`: CMap을 `.json.gz`가 없으면 일반 `.json`에서 읽는다.
- `pdfminer/cmap/`: 한국어 가로쓰기 CMap(KSC*-H, UniKS*-H)과 Adobe-Korea1 유니코드 표만 JSON 텍스트로 넣었다.
  다른 CMap을 쓰는 글자는 `(cid:n)`으로 나오고, 이 키트는 그 글자를 U+FFFD로 세어 경고한다.

빠진 것: charset_normalizer의 mypyc 모듈(같은 기능의 파이썬 경로가 쓰인다).
라이선스: `py/LICENSES/` (MIT 계열).
