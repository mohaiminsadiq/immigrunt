"""Per-document structured extraction with a local vision model (Ollama).

Each document is extracted independently into a `DocumentExtraction`, so every
value carries its source document. Consolidation across documents happens in
plain Python (see consolidate.py) where conflicts can be detected
deterministically instead of being silently resolved by the model.

The model runs locally through Ollama, so client documents never leave the
machine. Ollama constrains decoding to the JSON schema; the result is still
validated with Pydantic and retried once on failure.

Speed matters on laptops (generation can be ~1 token/s on CPU), so the model
only writes the fields a document actually contains; everything it omits is
filled in as null/empty before validation. The context window is sized per
document from two buckets, so text-only documents don't pay for image room.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import types
import typing

import httpx
import ollama
from pydantic import BaseModel, ValidationError

from .ingest import PYMUPDF_LOCK, ModelInput, Upload, to_model_input
from .normalize import MONTH_FIRST_DOCUMENTS, fix_swapped_dates, fix_swapped_name
from .schema import DocumentExtraction

MODEL = os.environ.get("IMMIGRUNT_MODEL", "qwen3-vl:8b-instruct-q4_K_M")
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
# Ollama's default context is small and truncates silently, so always set it. Two
# buckets: changing num_ctx reloads the model, so we avoid a different size per document.
NUM_CTX_TEXT = int(os.environ.get("IMMIGRUNT_NUM_CTX_TEXT", "8192"))
NUM_CTX = int(os.environ.get("IMMIGRUNT_NUM_CTX", "24576"))  # maximum, used for scans/photos
# A laptop runs one generation at a time; parallel requests only thrash memory.
MAX_CONCURRENCY = int(os.environ.get("IMMIGRUNT_CONCURRENCY", "1"))
REQUEST_TIMEOUT = 900  # seconds; CPU-only laptops can take minutes per document
MAX_ATTEMPTS = 2
# Small models can loop inside constrained JSON; fail fast instead of generating forever.
MAX_OUTPUT_TOKENS = 2048
MAX_NOTES = 6  # observations / uncertain_fields entries
MAX_NOTE_CHARS = 300


def _sparse_schema(schema: dict) -> dict:
    """The schema the model decodes against: every field optional except the
    document header, so unknown fields can simply be omitted (fill_defaults()
    restores them as null). Null stays allowed: forbidding it made small models
    invent placeholder values instead of admitting a field is unknown."""
    out = copy.deepcopy(schema)

    def strip(node):
        if isinstance(node, dict):
            node.pop("required", None)
            for v in node.values():
                strip(v)
        elif isinstance(node, list):
            for v in node:
                strip(v)

    strip(out)
    out["required"] = ["document_type", "summary", "profile"]
    for name in ("observations", "uncertain_fields"):
        out["properties"][name]["maxItems"] = MAX_NOTES
        out["properties"][name]["items"]["maxLength"] = MAX_NOTE_CHARS
    return out


SCHEMA = _sparse_schema(DocumentExtraction.model_json_schema())


def _unwrap_optional(ann):
    if typing.get_origin(ann) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return ann


def fill_defaults(cls: type[BaseModel], data: dict) -> dict:
    """Add null / [] for every field the model omitted, recursively."""
    out = dict(data)
    for name, field in cls.model_fields.items():
        if not field.is_required():
            continue
        ann = _unwrap_optional(field.annotation)
        value = out.get(name)
        if typing.get_origin(ann) is list:
            (item,) = typing.get_args(ann) or (None,)
            items = value if isinstance(value, list) else []
            if isinstance(item, type) and issubclass(item, BaseModel):
                items = [fill_defaults(item, v) for v in items if isinstance(v, dict)]
            out[name] = items
        elif isinstance(ann, type) and issubclass(ann, BaseModel):
            if isinstance(value, dict):
                out[name] = fill_defaults(ann, value)
            elif field.is_required() and typing.get_origin(field.annotation) not in (typing.Union, types.UnionType):
                out[name] = fill_defaults(ann, {})  # non-nullable nested model, e.g. Profile.name
            else:
                out[name] = None
        elif name not in out:
            out[name] = None
    return out


def parse_extraction(content: str) -> DocumentExtraction:
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    data.pop("machine_read", None)
    return DocumentExtraction.model_validate(fill_defaults(DocumentExtraction, data))


def context_size(doc: ModelInput) -> int:
    """Rough token estimate -> smallest bucket that fits."""
    needed = (len(SYSTEM_PROMPT) + len(doc.text)) // 3 + 1400 * len(doc.images) + 2500  # + output room
    return NUM_CTX_TEXT if needed <= NUM_CTX_TEXT else NUM_CTX

SYSTEM_PROMPT = """\
You are the document-intake assistant for a US immigration law practice. You read one \
client document at a time and transcribe the facts it contains about the applicant into \
a structured profile. A paralegal and an attorney review everything you produce before \
anything is filed, so accuracy and honesty about uncertainty matter more than completeness.

Rules:
- Record only what the document itself states or shows. Use null rather than guessing; \
never fill a field from general knowledge or from what is "typical". Use [] for lists \
with no entries.
- The applicant is the person applying for the immigration benefit. If the document \
concerns someone else (e.g. the spouse's passport, a child's birth certificate), put \
that person's facts in the matching profile section (spouse, children) and say so in \
observations.
- Dates: YYYY-MM-DD. If only month and year are given use day 01 and list the field in \
uncertain_fields.
- Numeric dates on US-issued documents (green cards, driver's licenses, USCIS notices, tax forms) are month first: \
"11/08/16" is 2016-11-08. A date with the month in words needs no interpreting: "03 APR 1985" is 1985-04-03.
- A-Number: 9 digits, digits only (pad 8-digit numbers with a leading zero). SSN: 9 \
digits only. US states: 2-letter USPS codes. Countries: full English names.
- Names: copy spelling exactly as printed, in normal capitalization (e.g. "GARCIA LOPEZ" \
-> "Garcia Lopez"). Do not merge or split family names.
- family_name is the last name or surname (labels: Last Name, Family Name, Surname, Apellidos). \
given_name is the first name (labels: First Name, Given Name, Nombres). middle_name is everything \
else. Trust the printed labels over word order. "Rivera, Elena S." means family_name "Rivera", \
given_name "Elena", middle_name "S.". With no labels and no comma, "Elena S. Rivera" means the same: \
first word given_name, last word family_name.
- Green cards: "Resident Since" is date_became_permanent_resident; "USCIS#" is the \
A-Number. Machine-readable zones (MRZ) are a good cross-check for passport data.
- Driver's licenses often state height, weight, eye and hair color; use them.
- document_type "employment_authorization_card" is only the USCIS EAD card (Form I-766). A letter from an employer is "employment_verification_letter".
- Employment, addresses and trips: list the most recent first.
- physical_address is where the applicant lives. Never put an employer's, school's or \
letter sender's address there; an employer's location belongs in employment.
- Put any field that was hard to read, partially obscured, or inferred in \
uncertain_fields using its dotted path (e.g. "spouse.date_of_birth", "date_of_birth").
- Use observations for things an attorney would want to know: expired documents, name \
or date discrepancies within the document, possible absences over 6 months, unreadable \
pages, etc. Keep them short and factual.

Respond with a single JSON object that matches this JSON Schema (field descriptions \
explain the expected formats):
""" + json.dumps(SCHEMA, separators=(",", ":"))


class ExtractionError(RuntimeError):
    pass


class ModelUnavailable(RuntimeError):
    """Ollama is not running or the model has not been pulled."""


def _user_message(filename: str, doc: ModelInput, applicant_hint: str | None) -> dict:
    parts = [f"Document file name: {filename}"]
    if applicant_hint:
        parts.append(f"The applicant's name is believed to be: {applicant_hint}.")
    if doc.images:
        parts.append(f"{len(doc.images)} page image(s) of the document are attached.")
    if doc.text:
        parts.append(f"Document text:\n<document>\n{doc.text}\n</document>")
    parts.append("Extract the applicant information from this document as JSON.")
    message: dict = {"role": "user", "content": "\n\n".join(parts)}
    if doc.images:
        message["images"] = doc.images
    return message


def make_client() -> ollama.AsyncClient:
    return ollama.AsyncClient(host=OLLAMA_HOST, timeout=REQUEST_TIMEOUT)


async def check_model(client: ollama.AsyncClient) -> None:
    try:
        await client.show(MODEL)
    except (httpx.ConnectError, ConnectionError) as exc:
        raise ModelUnavailable(
            f"Cannot reach Ollama at {OLLAMA_HOST}. Install it from https://ollama.com and make sure it is running."
        ) from exc
    except ollama.ResponseError as exc:
        if exc.status_code == 404:
            raise ModelUnavailable(f"Model '{MODEL}' is not installed. Run: ollama pull {MODEL}") from exc
        raise


def _ocr_text(upload: Upload) -> str:
    """Tesseract's reading of the pages, or nothing if it isn't available."""
    from .quick import _pages, tesseract_path
    from .travel import _ocr

    exe = tesseract_path()
    if not exe:
        return ""
    try:
        return "\n".join(_ocr(page, exe) for page in _pages(upload)[0])
    except Exception:  # only ever a cross-check, so it must not fail the document
        return ""


async def extract_document(
    client: ollama.AsyncClient, upload: Upload, applicant_hint: str | None = None
) -> DocumentExtraction:
    with PYMUPDF_LOCK:
        doc = to_model_input(upload)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, _user_message(upload.filename, doc, applicant_hint)]
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = await client.chat(
            model=MODEL,
            messages=messages,
            format=SCHEMA,
            options={"temperature": 0, "num_ctx": context_size(doc), "num_predict": MAX_OUTPUT_TOKENS},
            keep_alive="15m",
        )
        content = response.message.content or ""
        if response.done_reason == "length":
            error = "the output was cut off (too long or repetitive)"
        else:
            try:
                result = parse_extraction(content)
                if fix_swapped_name(result.profile, doc.text):
                    result.observations.append("Family and given name were corrected using the labels in the document.")
                source_text = doc.text
                if doc.images:  # scans and photos: read the page ourselves, which takes seconds
                    source_text += "\n" + await asyncio.to_thread(_ocr_text, upload)
                month_first = result.document_type in MONTH_FIRST_DOCUMENTS
                for path in fix_swapped_dates(result.profile, source_text, month_first):
                    result.observations.append(f"{path}: day and month corrected to match the date written in the document.")
                result.observations.extend(doc.notes)
                return result
            except ValidationError as exc:
                error = f"invalid output: {exc.errors()[0]['msg']} at {exc.errors()[0]['loc']}"
            except ValueError as exc:  # includes json.JSONDecodeError
                error = f"invalid JSON: {exc}"
        if attempt < MAX_ATTEMPTS:
            messages = messages + [
                {"role": "assistant", "content": content},
                {"role": "user", "content": f"That response was rejected ({error}). "
                                            "Reply again with one complete JSON object matching the schema."},
            ]
    raise ExtractionError(f"Extraction of {upload.filename} failed: {error}.")


async def extract_all(
    uploads: list[Upload], applicant_hint: str | None = None
) -> list[DocumentExtraction | Exception]:
    """Extract every upload. Per-file failures are returned, not raised, so one
    bad file does not sink the batch; an unavailable model raises ModelUnavailable."""
    client = make_client()
    await check_model(client)
    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    async def one(upload: Upload):
        async with sem:
            return await extract_document(client, upload, applicant_hint)

    return await asyncio.gather(*(one(u) for u in uploads), return_exceptions=True)


# --- smaller jobs for the same local model ------------------------------------------------------

class _Stamp(BaseModel):
    date: str | None
    place: str | None


class _Stamps(BaseModel):
    stamps: list[_Stamp]


_STAMP_PROMPT = """\
You read passport pages for a US immigration law practice. List every entry or exit stamp you can read, \
from any country. Give the date as YYYY-MM-DD and the place or country as printed. Use null for anything \
you can't read, and never guess a date. If there are no stamps, return an empty list. Respond with JSON."""


async def read_stamps(upload: Upload) -> list[dict]:
    """Stamps from passport pages. Handwriting and faded ink get misread, so callers treat these as leads."""
    client = make_client()
    await check_model(client)
    with PYMUPDF_LOCK:
        doc = to_model_input(upload)
    response = await client.chat(
        model=MODEL,
        messages=[{"role": "system", "content": _STAMP_PROMPT}, _user_message(upload.filename, doc, None)],
        format=_Stamps.model_json_schema(),
        options={"temperature": 0, "num_ctx": context_size(doc), "num_predict": MAX_OUTPUT_TOKENS},
        keep_alive="15m",
    )
    try:
        stamps = _Stamps.model_validate_json(response.message.content or "").stamps
    except ValidationError as exc:
        raise ExtractionError(f"Could not read stamps from {upload.filename}.") from exc
    return [{"date": s.date, "place": s.place} for s in stamps if s.date]


async def translate(text: str, language: str) -> str:
    """A draft translation for a person who reads the language to check."""
    client = make_client()
    await check_model(client)
    response = await client.chat(
        model=MODEL,
        messages=[
            {"role": "system", "content": f"Translate the user's message into {language} for a client of a US immigration law "
             "firm. Keep the meaning exact and the tone polite and simple. Keep names, dates, form numbers such as N-400, and "
             "anything in [square brackets] as they are. Keep the line breaks and bullet points. Reply with only the translation."},
            {"role": "user", "content": text},
        ],
        options={"temperature": 0, "num_ctx": NUM_CTX_TEXT, "num_predict": min(4000, len(text) * 2 + 200)},
        keep_alive="15m",
    )
    if response.done_reason == "length":  # a message cut off partway must not look complete
        raise ExtractionError("The translation was cut off. Try a shorter message.")
    return re.sub(r"<think>.*?</think>", "", response.message.content or "", flags=re.S).strip()
