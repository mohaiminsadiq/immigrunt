"""Find where a value appears in a source document, so a reviewer can check it at a glance.

The extraction step doesn't report positions, so this searches the document for the value after
the fact: the text layer of a PDF, or OCR for scans and photos. A value that was read correctly but
is written differently may not be found, in which case the page is still returned and the caller
says so. Very short values (like "F" for sex) are not searched, because they'd match everywhere.
"""

from __future__ import annotations

import base64
import hashlib
import re
import subprocess
import threading
from collections import OrderedDict
from datetime import date
from typing import Any

import numpy as np
import pymupdf

from .ingest import PYMUPDF_LOCK, Upload, _sniff_type, to_model_input
from .quick import _gray, tesseract_path

MAX_PDF_PAGES = 40
MAX_OCR_PAGES = 6
MAX_RETURNED_PAGES = 3
RENDER_DPI = 110
IMAGE_MAX_EDGE = 1500
OCR_MIN_EDGE = 1800  # small images OCR better when enlarged
OCR_MAX_EDGE = 2800
MIN_NEEDLE = 3

Word = tuple[float, float, float, float, str]  # x0, y0, x1, y1, text

# A reviewer steps through many fields on the same page, and OCR takes seconds. Recent results stay in
# memory only, and are gone when the server stops.
OCR_CACHE_PAGES = 12
_ocr_cache: OrderedDict[str, list[Word]] = OrderedDict()
_ocr_cache_lock = threading.Lock()


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.casefold())


def _date_forms(d: date) -> list[str]:
    month, abbr = f"{d:%B}", f"{d:%b}"
    return [f"{d:%m%d%Y}", f"{d.month}{d.day}{d.year}", f"{d:%Y%m%d}", f"{d:%m%d%y}", f"{month}{d.day}{d.year}",
            f"{abbr}{d.day}{d.year}", f"{month}{d:%d}{d.year}", f"{abbr}{d:%d}{d.year}", f"{d.day}{month}{d.year}",
            f"{d.day}{abbr}{d.year}", f"{d:%d}{abbr}{d.year}", f"{d:%d}{month}{d.year}", f"{d.month}{d.day}{d:%y}"]


def needles(value: Any) -> list[str]:
    """Normalized strings to look for, longest first."""
    out: set[str] = set()

    def walk(v: Any):
        if isinstance(v, dict):
            for item in v.values():
                walk(item)
        elif isinstance(v, list):
            for item in v:
                walk(item)
        elif isinstance(v, int) and not isinstance(v, bool):
            if abs(v) >= 100:
                out.add(str(v))
        elif isinstance(v, str):
            text = v.strip()
            try:
                out.update(_norm(f) for f in _date_forms(date.fromisoformat(text)))
                return
            except ValueError:
                pass
            n = _norm(text)
            if len(n) >= MIN_NEEDLE:
                out.add(n)
                if n.isdigit():  # A-Numbers are printed with or without a leading zero, and with an "A"
                    out.update((n.lstrip("0"), "a" + n, "a" + n.lstrip("0")))

    walk(value)
    return sorted((n for n in out if len(n) >= MIN_NEEDLE), key=len, reverse=True)


def find_boxes(words: list[Word], wanted: list[str]) -> list[tuple[float, float, float, float]]:
    """Runs of consecutive words whose letters and digits spell a needle, ignoring spacing and punctuation."""
    tokens = [_norm(w[4]) for w in words]
    boxes = []
    claimed = -1
    targets = set(wanted)
    longest = max(map(len, targets), default=0)
    for start, token in enumerate(tokens):
        if start <= claimed or not token:
            continue
        joined = ""
        best = None
        for end in range(start, min(start + 12, len(tokens))):
            joined += tokens[end]
            if len(joined) > longest:
                break
            if joined in targets:
                best = end
        if best is not None:
            boxes.extend(_line_boxes(words[start:best + 1]))
            claimed = best
    return boxes


def _line_boxes(run: list[Word]) -> list[tuple[float, float, float, float]]:
    """One box per line of text, so a match that wraps doesn't highlight the space between."""
    lines: list[list[Word]] = []
    for w in run:
        if lines and abs(lines[-1][-1][1] - w[1]) < (w[3] - w[1]) * 0.6:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [(min(w[0] for w in l), min(w[1] for w in l), max(w[2] for w in l), max(w[3] for w in l)) for l in lines]


def _resize(img: np.ndarray, max_edge: int) -> np.ndarray:
    if max(img.shape[:2]) <= max_edge:
        return img
    step = max(img.shape[:2]) // max_edge + 1
    return img[::step, ::step]


def _ocr_words(img: np.ndarray, exe: str) -> list[Word]:
    key = hashlib.sha256(img.tobytes()).hexdigest()
    with _ocr_cache_lock:
        if key in _ocr_cache:
            _ocr_cache.move_to_end(key)
            return _ocr_cache[key]
    words = _run_ocr(img, exe)
    with _ocr_cache_lock:
        _ocr_cache[key] = words
        while len(_ocr_cache) > OCR_CACHE_PAGES:
            _ocr_cache.popitem(last=False)
    return words


def _run_ocr(img: np.ndarray, exe: str) -> list[Word]:
    """Tesseract's word boxes, in the coordinates of `img`."""
    scale = 1
    if max(img.shape) < OCR_MIN_EDGE:
        scale = OCR_MIN_EDGE // max(img.shape) + 1
        img = np.repeat(np.repeat(img, scale, 0), scale, 1)
    step = 1
    if max(img.shape) > OCR_MAX_EDGE:
        step = max(img.shape) // OCR_MAX_EDGE + 1
        img = img[::step, ::step]
    head = f"P5\n{img.shape[1]} {img.shape[0]}\n255\n".encode()
    result = subprocess.run([exe, "stdin", "stdout", "--psm", "11", "tsv"], input=head + img.tobytes(),
                            capture_output=True, timeout=120)
    words: list[Word] = []
    k = step / scale
    for line in result.stdout.decode("utf-8", errors="ignore").splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) == 12 and cols[11].strip():
            x, y, w, h = (int(c) for c in cols[6:10])
            words.append((x * k, y * k, (x + w) * k, (y + h) * k, cols[11]))
    return words


def _jpeg(img: np.ndarray) -> str:
    with PYMUPDF_LOCK:
        pix = pymupdf.Pixmap(pymupdf.csGRAY, img.shape[1], img.shape[0], img.tobytes(), False)
        return base64.b64encode(pix.tobytes("jpeg", jpg_quality=80)).decode("ascii")


def _page_result(number: int, image: str, width: float, height: float, boxes: list) -> dict:
    return {"number": number, "image": image, "boxes": [
        {"x": b[0] / width, "y": b[1] / height, "w": (b[2] - b[0]) / width, "h": (b[3] - b[1]) / height} for b in boxes]}


def _locate_pdf(upload: Upload, wanted: list[str]) -> dict:
    with PYMUPDF_LOCK:
        doc = pymupdf.open(stream=upload.data, filetype="pdf")
        total = doc.page_count
        scanned = []
        hits = []
        for i in range(min(total, MAX_PDF_PAGES)):
            page = doc[i]
            words = [(w[0], w[1], w[2], w[3], w[4]) for w in page.get_text("words")]
            if words:
                boxes = find_boxes(words, wanted)
                if boxes:
                    hits.append((i, boxes, page.rect.width, page.rect.height))
            elif len(scanned) < MAX_OCR_PAGES:
                scanned.append(i)
        rendered = {i: _gray(doc[i].get_pixmap(dpi=200)) for i in scanned}

    exe = tesseract_path()
    method = "text" if hits else "ocr" if scanned and exe else "text"
    if exe:
        for i, img in rendered.items():
            if boxes := find_boxes(_ocr_words(img, exe), wanted):
                hits.append((i, boxes, img.shape[1], img.shape[0]))
                method = "ocr"
    hits.sort(key=lambda h: h[0])
    chosen = hits[:MAX_RETURNED_PAGES] or [(0, [], None, None)]
    pages = []
    with PYMUPDF_LOCK:
        for i, boxes, width, height in chosen:
            pix = doc[i].get_pixmap(dpi=RENDER_DPI)
            pages.append((i, boxes, width or pix.width, height or pix.height, base64.b64encode(pix.tobytes("jpeg", jpg_quality=80)).decode("ascii")))
    return {"kind": "pages", "method": method, "found": bool(hits), "page_count": total,
            "pages": [_page_result(i + 1, image, w, h, boxes) for i, boxes, w, h, image in pages]}


def _locate_image(upload: Upload, wanted: list[str]) -> dict:
    with PYMUPDF_LOCK:
        img = _gray(pymupdf.Pixmap(upload.data))
    exe = tesseract_path()
    boxes = find_boxes(_ocr_words(img, exe), wanted) if exe and wanted else []
    shown = _resize(img, IMAGE_MAX_EDGE)
    return {"kind": "pages", "method": "ocr", "found": bool(boxes), "page_count": 1,
            "pages": [_page_result(1, _jpeg(np.ascontiguousarray(shown)), img.shape[1], img.shape[0], boxes)]}


def _locate_text(upload: Upload, wanted: list[str]) -> dict:
    with PYMUPDF_LOCK:
        text = to_model_input(upload).text
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    found = {i for i, line in enumerate(lines) if any(n in _norm(line) for n in wanted)}
    keep = sorted({j for i in found for j in range(max(0, i - 2), min(len(lines), i + 3))}) or list(range(min(12, len(lines))))
    return {"kind": "text", "method": "text", "found": bool(found),
            "lines": [{"text": lines[i], "hit": i in found} for i in keep[:60]]}


def locate(upload: Upload, value: Any) -> dict:
    wanted = needles(value)
    kind = _sniff_type(upload)
    if kind == "application/pdf":
        return _locate_pdf(upload, wanted)
    if kind in ("docx", "text/plain"):
        return _locate_text(upload, wanted)
    return _locate_image(upload, wanted)
