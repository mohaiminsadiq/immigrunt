"""HTTP API.

Stateless by design: uploaded documents are processed in memory and never
written to disk; the client holds the profile between steps.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import extract, quick
from .consolidate import consolidate, empty_profile
from .forms import n400, n400_analysis, n400_validate
from .ingest import UnsupportedFile, Upload
from .pdf_fill import fill_pdf
from .schema import DocumentExtraction, Profile

ROOT = Path(__file__).resolve().parents[2]
FORMS_DIR = ROOT / "forms"
FRONTEND_DIST = ROOT / "frontend" / "dist"
MAX_FILES = 20
MAX_FILE_BYTES = 30 * 1024 * 1024
DEMO_MODE = False  # set by tests.demo_server, whose extractions are canned sample data

app = FastAPI(title="Immigrunt")


class NamedExtraction(BaseModel):
    filename: str
    extraction: DocumentExtraction


class ConsolidateRequest(BaseModel):
    extractions: list[NamedExtraction]
    applicant_hint: str | None = None


class N400Request(BaseModel):
    profile: Profile
    answers: n400.N400Answers


@app.get("/api/status")
def get_status():
    return {"demo": DEMO_MODE}


@app.get("/api/forms")
def list_forms():
    return [{"id": n400.FORM_ID, "name": "N-400, Application for Naturalization", "edition": n400.EDITION}]


@app.get("/api/profile/empty")
def get_empty_profile():
    return {"profile": empty_profile(), "answers": n400.N400Answers()}


async def _read(f: UploadFile) -> Upload:
    data = await f.read()
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(400, f"{f.filename} is larger than {MAX_FILE_BYTES // 2**20} MB.")
    return Upload(f.filename or "document", f.content_type or "", data)


def _document_info(filename: str, result: DocumentExtraction | Exception) -> dict:
    if isinstance(result, Exception):
        message = str(result) if isinstance(result, (UnsupportedFile, extract.ExtractionError)) else (
            f"Could not process {filename} ({type(result).__name__}).")
        return {"filename": filename, "ok": False, "error": message}
    return {
        "filename": filename,
        "ok": True,
        "document_type": result.document_type.value,
        "summary": result.summary,
        "observations": result.observations,
        "uncertain_fields": result.uncertain_fields,
    }


@app.post("/api/extract")
async def extract_documents(files: list[UploadFile] = File(...), applicant_hint: str | None = Form(None)):
    """All documents in one request (blocks until the model has read every one)."""
    if len(files) > MAX_FILES:
        raise HTTPException(400, f"Upload at most {MAX_FILES} files at a time.")
    uploads = [await _read(f) for f in files]
    try:
        results = await extract.extract_all(uploads, applicant_hint or None)
    except extract.ModelUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    documents = [_document_info(u.filename, r) for u, r in zip(uploads, results)]
    ok = [(u.filename, r) for u, r in zip(uploads, results) if not isinstance(r, Exception)]
    return {"documents": documents, **consolidate(ok, applicant_hint or None)}


@app.post("/api/extract/quick")
async def extract_quick(file: UploadFile = File(...)):
    """License barcode / MRZ only: about a second. `extraction` is null when there is neither."""
    upload = await _read(file)
    try:
        result = await run_in_threadpool(quick.quick_extract, upload)
    except Exception:  # unreadable or unsupported files are reported by the model pass
        result = None
    if result is None:
        return {"document": None, "extraction": None}
    return {"document": _document_info(upload.filename, result), "extraction": result}


@app.post("/api/extract/document")
async def extract_one(request: Request, file: UploadFile = File(...), applicant_hint: str | None = Form(None)):
    """One document through the local model (minutes on a laptop). Cancelled if the client goes away
    (the UI's Stop button), which closes the Ollama request and frees the model for the next document."""
    upload = await _read(file)
    task = asyncio.ensure_future(extract.extract_all([upload], applicant_hint or None))
    while not task.done():
        await asyncio.wait({task}, timeout=1)
        if not task.done() and await request.is_disconnected():
            task.cancel()
            return Response(status_code=499)
    try:
        result = task.result()[0]
    except extract.ModelUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return {
        "document": _document_info(upload.filename, result),
        "extraction": None if isinstance(result, Exception) else result,
    }


@app.post("/api/consolidate")
def consolidate_extractions(req: ConsolidateRequest):
    """Merge per-document extractions (earlier entries win ties) into one profile."""
    return consolidate([(e.filename, e.extraction) for e in req.extractions], req.applicant_hint or None)


@app.post("/api/forms/n-400/validate")
def validate_n400(req: N400Request):
    return {"issues": n400_validate.validate(req.profile, req.answers)}


@app.post("/api/forms/n-400/analyze")
def analyze_n400(req: N400Request):
    """What an officer could find by cross-checking the completed form."""
    return n400_analysis.analyze(req.profile, req.answers)


@app.post("/api/forms/n-400/fill")
def fill_n400(req: N400Request):
    text, checks = n400.build_fields(req.profile, req.answers)
    pdf, missing = fill_pdf(FORMS_DIR / "n-400.pdf", text, checks)
    if missing:  # a mapping bug, not user error
        raise HTTPException(500, f"Form fields not found: {missing}")
    family = (req.profile.name.family_name or "applicant").replace(" ", "_")
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="N-400_{family}.pdf"'},
    )


if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        return FileResponse(FRONTEND_DIST / "index.html")
