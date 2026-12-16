"""Reopen delivered examples and check requested structure without running Office."""

import sys
import os
import hashlib
import json
from pathlib import Path
from docx import Document
from pptx import Presentation
from openpyxl import load_workbook
from pypdf import PdfReader

sys.path.insert(0, os.getcwd())
from mind.artifacts.builder import ArtifactSpec, validate_artifact
from mind.render import render

root = Path(__file__).parent
if not __debug__:
    raise RuntimeError("Enable assertions")
for result in json.loads((root / "results.json").read_text())["results"][:5]:
    fmt = result["expected"]
    path = root / ("example." + fmt)
    validate_artifact(fmt, path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result["sha256"]
assert "Переезд библиотеки" in (root / "example.txt").read_text(encoding="utf-8")
assert Document(root / "example.docx")._element.xml.count('w:type="page"') == 2
pages = PdfReader(root / "example.pdf").pages
assert len(pages) == 3 and all(page.extract_text().strip() for page in pages)
slides = Presentation(root / "example.pptx").slides
assert len(slides) == 8 and all(s.notes_slide.notes_text_frame.text for s in slides)
sheet = load_workbook(root / "example.xlsx").active
assert sheet["B4"].value == "=SUM(B2:B3)" and sheet["B2"].value + sheet["B3"].value == 7
budget = ArtifactSpec(
    "xlsx",
    "Учебный бюджет выставки",
    "ru",
    [],
    tables=[
        dict(
            headers=["Статья", "Сумма, ₽"],
            rows=[["Аренда", 12000], ["Материалы", 3700], ["Печать", 2300]],
            add_total=True,
        )
    ],
    sheet_name="Бюджет",
)
raw = render(budget)
path = root / "budget.xlsx"
path.write_bytes(raw)
validate_artifact("xlsx", path)
sheet = load_workbook(path).active
assert sheet["B5"].value == "=SUM(B2:B4)" and sum(sheet[f"B{i}"].value for i in [2, 3, 4]) == 18000
print("Five example hashes and structures verified. Synthetic budget total 18000.")
