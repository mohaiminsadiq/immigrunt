"""HTTP API.

Stateless by design: uploaded documents are processed in memory and never
written to disk; the client holds the profile between steps.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import extract, locate, quick, travel
from .consolidate import consolidate, empty_profile
from .document_fields import document_fields
from .forms import n400, n400_analysis, n400_evidence, n400_followup, n400_planner, n400_screening, n400_validate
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
    crossings: list[travel.Crossing] = []


class UploadedDocument(BaseModel):
    filename: str
    document_type: str


class EvidenceRequest(N400Request):
    documents: list[UploadedDocument] = []
    overrides: dict[str, bool] = {}


class PlanRequest(N400Request):
    trip: n400_planner.PlannedTrip | None = None


class FollowUpRequest(EvidenceRequest):
    to_confirm: list[str] = []


class TranslateRequest(BaseModel):
    text: str
    language: str


TRANSLATION_LANGUAGES = ("Spanish", "Chinese (Simplified)", "Chinese (Traditional)", "Vietnamese", "Tagalog", "Arabic",
                         "French", "Haitian Creole", "Korean", "Russian", "Portuguese", "Hindi", "Urdu", "Bengali")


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
        "fields": document_fields(result),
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
    # An I-94 travel history in a text PDF or text file is picked up without any extra step.
    try:
        crossings = await run_in_threadpool(travel.quick_crossings, upload)
    except Exception:
        crossings = []
    extra = {"crossings": crossings} if crossings else {}
    if result is None:
        return {"document": None, "extraction": None, **extra}
    return {"document": _document_info(upload.filename, result), "extraction": result, **extra}


async def _unless_cancelled(request: Request, coroutine) -> asyncio.Future | None:
    """Run model work, and stop it if the client goes away. Returns the finished task, or None if cancelled."""
    task = asyncio.ensure_future(coroutine)
    while not task.done():
        await asyncio.wait({task}, timeout=1)
        if not task.done() and await request.is_disconnected():
            task.cancel()
            return None
    return task


@app.post("/api/extract/document")
async def extract_one(request: Request, file: UploadFile = File(...), applicant_hint: str | None = Form(None)):
    """One document through the local model (minutes on a laptop). Cancelled if the client goes away
    (the UI's Stop button), which closes the Ollama request and frees the model for the next document."""
    upload = await _read(file)
    task = await _unless_cancelled(request, extract.extract_all([upload], applicant_hint or None))
    if task is None:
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
    return n400_analysis.analyze(req.profile, req.answers, crossings=req.crossings)


@app.get("/api/forms/n-400/screening")
def screening_questions():
    """Part 9 screening questions. The answers are for attorney review and are never written to the PDF."""
    return {"questions": n400_screening.questions()}


@app.post("/api/forms/n-400/evidence")
def evidence_checklist(req: EvidenceRequest):
    return n400_evidence.checklist(req.profile, req.answers, [d.model_dump() for d in req.documents], overrides=req.overrides)


@app.post("/api/forms/n-400/plan")
def filing_plan(req: PlanRequest):
    return n400_planner.plan(req.profile, req.answers, req.trip)


@app.post("/api/forms/n-400/follow-up")
def follow_up(req: FollowUpRequest):
    """A draft for a person to review and send. Nothing is sent from here."""
    return n400_followup.build_message(
        req.profile, req.answers, [d.model_dump() for d in req.documents], req.crossings, req.to_confirm,
        overrides=req.overrides)


@app.post("/api/translate")
async def translate_text(request: Request, req: TranslateRequest):
    if req.language not in TRANSLATION_LANGUAGES:
        raise HTTPException(400, f"Unsupported language: {req.language}")
    if len(req.text) > 8000:
        raise HTTPException(400, "That message is too long to translate.")
    task = await _unless_cancelled(request, extract.translate(req.text, req.language))
    if task is None:
        return Response(status_code=499)
    try:
        return {"text": task.result(), "language": req.language}
    except extract.ModelUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except extract.ExtractionError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/translate/languages")
def translation_languages():
    return {"languages": TRANSLATION_LANGUAGES}


@app.post("/api/travel/history")
async def read_travel_history(file: UploadFile = File(...)):
    """Rows of a CBP I-94 travel history: PDF, text file, or a screenshot or scan through OCR."""
    upload = await _read(file)
    try:
        crossings = await run_in_threadpool(travel.read_crossings, upload)
    except UnsupportedFile as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"filename": upload.filename, "crossings": crossings}


@app.post("/api/travel/stamps")
async def read_passport_stamps(request: Request, file: UploadFile = File(...)):
    """Stamps read from passport pages by the local model (minutes on a laptop)."""
    upload = await _read(file)
    task = await _unless_cancelled(request, extract.read_stamps(upload))
    if task is None:
        return Response(status_code=499)
    try:
        stamps = task.result()
    except extract.ModelUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except (UnsupportedFile, extract.ExtractionError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"filename": upload.filename, "crossings": [
        travel.Crossing(date=s["date"], type="stamp", location=s["place"], source="passport_stamp")
        for s in stamps if travel._parse(s["date"])]}


@app.post("/api/documents/locate")
async def locate_value(file: UploadFile = File(...), value: str = Form(...)):
    """Where a value appears in a source document. `value` is JSON: a string, or a list or object of them."""
    upload = await _read(file)
    try:
        return await run_in_threadpool(locate.locate, upload, json.loads(value))
    except UnsupportedFile as exc:
        raise HTTPException(400, str(exc)) from exc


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
        # Assets have hashed names, but this page names them, so a stale copy would run an old build.
        return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache"})
