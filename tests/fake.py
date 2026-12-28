"""An invented household archive and a stand-in model. Nothing here is anyone's real data: every
folder, counterparty and person is made up, and the tree is built fresh in each test's tmp dir.

A document's text says what it is in plain words, and the fake model reads exactly that back, so
a test proves the pipeline (PDF text layer → text.extract → filing → the tree) without a model.
"""
from __future__ import annotations

import re
from pathlib import Path

from fpdf import FPDF

TREE = {
    "Finanzen/Bank Musterbank": ["2026-01-03 Musterbank Kontoauszug Januar.pdf"],
    "Finanzen/Versicherung/Beispiel Versicherung": ["2025-12-01 Beispiel Versicherung Beitrag.pdf"],
    "Wohnen/Stadtwerke Musterstadt": ["2026-02-01 Stadtwerke Musterstadt Abschlag.pdf"],
    "Schule/Grundschule Am Park": [],
    "Gesundheit/Praxis Beispiel": ["2026-03-04 Praxis Beispiel Rechnung (Anna).pdf"],
}


def pdf(lines: list[str]) -> bytes:
    doc = FPDF()
    doc.add_page()
    doc.set_font("Helvetica", size=10)
    for line in lines * 3:   # a text layer above the reader's MIN_CHARS a page
        doc.cell(0, 6, line.encode("latin-1", "replace").decode("latin-1"), new_x="LMARGIN", new_y="NEXT")
    return bytes(doc.output())


def build(root: Path) -> None:
    for folder, files in TREE.items():
        d = root / folder
        d.mkdir(parents=True, exist_ok=True)
        for n in files:
            (d / n).write_bytes(pdf([f"Invented file {n}", "Nothing in it is real."]))
    (root / ".sync").mkdir(exist_ok=True)
    (root / ".sync" / "ID").write_bytes(b"sync's own file, never indexed")
    (root / "Finanzen" / "draft.pdf.!sync").write_bytes(b"half a file")


def letter(sender: str, subject: str, date: str, folder: str, person: str | None = None,
           confidence: float = 0.9, kind: str = "letter") -> bytes:
    """A document whose text tells the fake model how to answer."""
    return pdf([f"FROM: {sender}", f"SUBJECT: {subject}", f"DATE: {date}", f"FOLDER: {folder}",
                f"PERSON: {person or ''}", f"KIND: {kind}", f"SURE: {confidence}",
                "Sehr geehrte Damen und Herren, dies ist ein erfundenes Schreiben fuer einen Test."])


def model(value, prompt, images, use=None, job="", check=None) -> dict:
    """Stands in for models._generate: reads the fields the text carries."""
    text = prompt.split("The document's text:\n", 1)[-1]
    f = dict(re.findall(r"^([A-Z]+): ?(.*)$", text, re.M))
    top = prompt.split("The folders at the top of the tree:\n", 1)[1].split("\n\n", 1)[0].splitlines()
    deep = prompt.split("may fit this document:\n", 1)[1].split("\n\n", 1)[0].splitlines()
    folders = top + deep
    folder = f.get("FOLDER", "")
    new = None
    if folder not in folders:
        folder, new = None, f.get("FOLDER")
    return {"kind": f.get("KIND"), "title": f.get("SUBJECT"), "counterparty": f.get("FROM"),
            "date": f.get("DATE"), "person": f.get("PERSON") or None, "folder": folder, "new_folder": new,
            "summary": f"{f.get('SUBJECT')} from {f.get('FROM')}.", "language": "de",
            "confidence": float(f.get("SURE", 0))}
