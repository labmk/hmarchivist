# HMArchive: one Python stage, no frontend build (server-rendered pages).
FROM docker.io/library/python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# The base image is rebuilt on its own schedule; take the distribution's fixes now.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
# Exact versions: a range resolves to whatever PyPI serves on build day.
# pip is a build tool; the app never runs it, so it leaves the image.
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps rapidocr==3.9.2 \
    && pip uninstall -y pip

# The OCR model (hmarchivist/ocr.py): PP-OCRv5 mobile detector, Eastern Slavic recogniser, line
# classifier, ~13 MB, from RapidOCR's v3.9.2 release and checked against the SHA256 that release
# lists, the files hmedia reads from /data/shared/hmedia-models. In the image, so the app never
# downloads one at run time.
RUN python - <<'PY'
import hashlib, os, urllib.request
base = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/"
files = {
    "det.onnx": ("PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx",
                 "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae"),
    "rec.onnx": ("PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile.onnx",
                 "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab"),
    "cls.onnx": ("PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
                 "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c"),
}
d = "/app/models/ppocrv5-eslav"
os.makedirs(d)
for name, (path, sha) in files.items():
    data = urllib.request.urlopen(base + path, timeout=120).read()
    got = hashlib.sha256(data).hexdigest()
    assert got == sha, f"{name}: {got} is not the pinned {sha}"
    open(os.path.join(d, name), "wb").write(data)
PY

COPY hmarchivist/ ./hmarchivist/
# The kit's validator, the one file: `classify` refuses a request exactly as HMC and contract-check do
# (hmarchivist/routing.py loads it by path). Re-copied by hand with the rest of vendor/hmkit.
COPY vendor/hmkit/tools/hmcontract.py ./vendor/hmkit/tools/hmcontract.py
COPY VERSION LICENSE THIRD-PARTY.md ./
# A broken source fails the build, not the pod.
RUN python -m compileall -q hmarchivist/ && python -c "import hmarchivist.routing, rapidocr, onnxruntime"

# onnxruntime's official builds report usage to Microsoft; read once, when the library loads.
ENV HMARCHIVIST_DATA=/data HMARCHIVIST_ARCHIVE=/archive ORT_DISABLE_TELEMETRY=1
VOLUME /data /archive
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "hmarchivist.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
