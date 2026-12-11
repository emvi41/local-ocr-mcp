r"""폐쇄망 PC 실행기: py -3.14 C:\...\local-ocr-mcp\ocr.py --work <작업폴더> <명령> ...

설치가 필요 없다. 이 파일 옆의 ocrkit 폴더와 vendor\py를 경로에 넣고 실행한다.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["PYTHONPATH"] = HERE + os.pathsep + os.environ.get("PYTHONPATH", "")

from ocrkit.cli import main  # noqa: E402

main()
