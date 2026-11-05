"""Turn an uploaded file into model input: text plus page images.

No separate OCR step: the local vision model (Qwen3-VL) reads scans and phone
photos directly. PDF pages that have a real text layer are sent as text (much
cheaper for a local model); scanned pages are rendered to images. Word
documents and plain text are converted to text locally.
"""

from __future__ import annotations

import io
import threading
from dataclasses import dataclass, field

import pymupdf

MAX_IMAGE_EDGE = 1600  # px; vision tokens grow with pixels, which is slow on a laptop
MAX_IMAGES_PER_DOCUMENT = 6
PDF_RENDER_DPI = 150
MIN_TEXT_CHARS = 200  # a PDF page with less extractable text than this is treated as a scan
IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
PYMUPDF_LOCK = threading.Lock()  # PyMuPDF is not thread-safe, and requests are handled in parallel


class UnsupportedFile(ValueError):
    pass


@dataclass
class Upload:
    filename: str
    content_type: str
    data: bytes


@dataclass
class ModelInput:
    text: str = ""
    images: list[bytes] = field(default_factory=list)  # JPEG bytes
    notes: list[str] = field(default_factory=list)  # surfaced to the reviewer as observations


def _sniff_type(upload: Upload) -> str:
    name = upload.filename.lower()
    if upload.data[:5] == b"%PDF-" or name.endswith(".pdf"):
        return "application/pdf"
    if name.endswith(".docx"):
        return "docx"
    if name.endswith((".txt", ".md", ".csv")):
        return "text/plain"
    if name.endswith((".heic", ".heif", ".tif", ".tiff", ".bmp")):
        return "convert-image"
    if upload.content_type in IMAGE_TYPES:
        return upload.content_type
    for ext, mime in ((".jpg", "image/jpeg"), (".jpeg", "image/jpeg"), (".png", "image/png"),
                      (".webp", "image/webp"), (".gif", "image/gif")):
        if name.endswith(ext):
            return mime
    raise UnsupportedFile(f"Unsupported file type: {upload.filename}")


def _to_jpeg(pix: pymupdf.Pixmap) -> bytes:
    """Normalize a pixmap to an RGB JPEG no larger than MAX_IMAGE_EDGE."""
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if pix.colorspace and pix.colorspace.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    halvings = 0
    while max(pix.width, pix.height) >> halvings > MAX_IMAGE_EDGE:
        halvings += 1
    if halvings:
        pix.shrink(halvings)  # divides each dimension by 2**halvings
    return pix.tobytes("jpeg", jpg_quality=90)


def _image_input(data: bytes) -> bytes:
    return _to_jpeg(pymupdf.Pixmap(data))


def _pdf_input(data: bytes) -> ModelInput:
    out = ModelInput()
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # PyMuPDF raises generic errors for corrupt files
        raise UnsupportedFile(f"Could not open PDF: {exc}") from exc
    text_parts, skipped = [], []
    for page in doc:
        text = page.get_text().strip()
        if len(text) >= MIN_TEXT_CHARS:
            text_parts.append(f"--- Page {page.number + 1} ---\n{text}")
        elif len(out.images) < MAX_IMAGES_PER_DOCUMENT:
            scale = PDF_RENDER_DPI / 72
            out.images.append(_to_jpeg(page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))))
        else:
            skipped.append(page.number + 1)
    out.text = "\n\n".join(text_parts)
    if skipped:
        out.notes.append(f"Scanned pages {', '.join(map(str, skipped))} were not read (limit of "
                         f"{MAX_IMAGES_PER_DOCUMENT} scanned pages per document); upload them separately.")
    return out


def _docx_text(data: bytes) -> str:
    import docx

    doc = docx.Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(parts)


def to_model_input(upload: Upload) -> ModelInput:
    kind = _sniff_type(upload)
    if kind == "application/pdf":
        result = _pdf_input(upload.data)
    elif kind == "docx":
        result = ModelInput(text=_docx_text(upload.data))
    elif kind == "text/plain":
        result = ModelInput(text=upload.data.decode("utf-8", errors="replace"))
    else:
        try:
            result = ModelInput(images=[_image_input(upload.data)])
        except Exception as exc:  # PyMuPDF raises generic errors for unreadable images
            raise UnsupportedFile(f"Could not read image {upload.filename}: {exc}") from exc
    if not result.text.strip() and not result.images:
        raise UnsupportedFile(f"No readable content in {upload.filename}")
    return result
