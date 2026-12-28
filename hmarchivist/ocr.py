"""Text out of a scan on this server, purpose `ocr` (backend `onnx`, model `ppocrv5-eslav`).

A scan or a photographed letter went to `vision.extract`, which the `full` tier points at a cloud
model: every family scan left the house, and a local vision model is slower than OCR plus the text
model. With `ocr` set, the first pages are read here and the text goes to `text.extract` like a PDF's
text layer; `vision.extract` reads only what OCR could not (a photo with no words).

PP-OCRv5 through RapidOCR, the engine hmedia runs (Apache-2.0, onnxruntime, no service). Measured on
a synthetic German letter at 150 dpi (2026-11-27): 99 % of the characters, 3.9 s with the load; ß read
as B, which filing does not mind. The three model files are in the image at `MODELS/<model>/`, fetched
at build by hash from RapidOCR's pinned release, never at run time: RapidOCR downloads a missing model
by default, which here would be a hang on a pod without a route out. A missing file is OCR off with
the reason logged, and the scan goes to `vision.extract` as before.

`rapidocr` is imported inside the loader, so the app and the tests run without it.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

log = logging.getLogger("hmarchivist.ocr")

MODELS = Path(os.environ.get("HMARCHIVIST_MODELS", "/app/models"))
KNOWN = ("ppocrv5-eslav",)     # the model ids this app can run
FILES = ("det.onnx", "rec.onnx", "cls.onnx")

OCR_THREADS = 2                # see _load
_lock = threading.Lock()       # one engine, loaded once
_run = threading.Lock()        # one read at a time: a page peaks at a few hundred MB
_engines: dict[str, object] = {}
_failed: dict[str, str] = {}


class Off(Exception):
    """OCR cannot run: the purpose is off, the model unknown or its files missing."""


def _load(model: str):
    from rapidocr import LangRec, RapidOCR
    d = MODELS / model
    missing = [f for f in FILES if not (d / f).is_file()]
    if missing:
        raise Off(f"{model}: {', '.join(missing)} missing in {d}")
    return RapidOCR(params={"Det.model_path": str(d / "det.onnx"), "Rec.model_path": str(d / "rec.onnx"),
                            "Cls.model_path": str(d / "cls.onnx"), "Rec.lang_type": LangRec.ESLAV,
                            # onnxruntime sizes its pool from the host's cores, not the container's
                            # CPUs: on the server it took every core and the pages waited (operator,
                            # 2026-11-29: "Rules taking a lot of time to load"). hmedia's same cap.
                            "EngineConfig.onnxruntime.intra_op_num_threads": OCR_THREADS,
                            "EngineConfig.onnxruntime.inter_op_num_threads": 1})


def engine(value: dict):
    """The engine for a purpose value; raises Off with the reason."""
    if value.get("backend") != "onnx":
        raise Off("ocr is off")
    model = value.get("model") or ""
    if model not in KNOWN:
        raise Off(f"ocr model {model!r} is not one this app runs")
    with _lock:
        if model in _failed:
            raise Off(_failed[model])
        if model not in _engines:
            try:
                _engines[model] = _load(model)
            except Off as e:
                _failed[model] = str(e)
                log.warning("ocr off: %s", e)
                raise
            except Exception as e:   # an import or onnxruntime error: OCR off, never the reading
                _failed[model] = f"{model}: {type(e).__name__}"
                log.warning("ocr off: %s", e)
                raise Off(_failed[model]) from e
        return _engines[model]


def text(value: dict, pages: list[bytes]) -> str:
    """The pages' text, top to bottom, a form feed between pages. Raises Off."""
    eng = engine(value)
    out = []
    for p in pages:
        with _run:
            r = eng(p)
        out.append("\n".join(getattr(r, "txts", None) or ()))
    return "\n\f\n".join(out)
