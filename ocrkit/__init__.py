"""ocrkit: local-only PDF text-layer extraction and OCR for welfare guideline documents.

Standard library plus the pure-Python pdfminer.six carried as text in vendor/py. OCR engines are
external programs placed after security approval (Tesseract, RapidOCR-json) or the Windows built-in
OCR reached through PowerShell. Nothing here opens a network connection.
"""
import sys
from pathlib import Path

__version__ = "0.1.0"

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor" / "py"
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))
