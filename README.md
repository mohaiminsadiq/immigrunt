# Immigrunt

AI assistant that fills US immigration forms from a client's documents. First form: **N-400** (Application for Naturalization, edition 01/20/25).

## Pipeline

```
upload ──► quick pass (~1 s) ──► review UI opens ◄── consolidate ◄── extract (local VLM, per doc, background)
           license barcode,          edit while the      ranks sources,   structured output into the
           passport/green card MRZ   model works         flags conflicts  canonical Profile schema
                                          │
                                          ▼
                                      validate ──► fill PDF (PyMuPDF, XFA removed)
```

The review form opens immediately. ID documents are read exactly in about a second, and the local model reads everything else one document at a time in the background. Values fill in as each document finishes. A field the user has edited is never overwritten: if a document disagrees with it, the field is flagged instead.

| Step | Where | Notes |
|---|---|---|
| Quick pass | `backend/app/quick.py` | No model. Decodes the PDF417 barcode on driver's licenses and state IDs (AAMVA: name, DOB, sex, height, weight, eyes, hair, address) with zxing-cpp, and reads the MRZ on passports and green cards with Tesseract, checked against the MRZ check digits. Exact when it succeeds; anything else is left to the model. |
| Ingest | `backend/app/ingest.py` | No separate OCR. PDF pages with a text layer are sent as text, and scanned pages are rendered to images (at most 6 per document). Photos are normalized and downscaled. `.docx` and `.txt` are converted to text. |
| Extract | `backend/app/extract.py` | One call per document to a local vision model through Ollama. Decoding is constrained to the `DocumentExtraction` JSON schema, the output is validated with Pydantic, and a failed attempt is retried once. Documents never leave the machine. |
| Schema | `backend/app/schema.py` | The `Profile` model doesn't depend on any one form. Every field is nullable, so the model has to say "unknown" explicitly. |
| Normalize | `backend/app/normalize.py` | Rewrites each document's values to one form (dates, countries, states, addresses, phone numbers) before comparing, and decides a person's name from all the documents: each word votes for family or given name, and machine-read IDs count most. A different split or a swap isn't a conflict; a different name is. |
| Consolidate | `backend/app/consolidate.py` | Plain Python. Picks the most authoritative source for each field (e.g. green card for the A-Number), records provenance, and reports any disagreement as a conflict for a human to resolve. |
| Form mapping | `backend/app/forms/n400.py` | A hand-verified map from `Profile` to PDF field. It covers overflow into Part 14 and only fills spouse items for eligibility 1.b/1.d. |
| Validation | `backend/app/forms/n400_validate.py` | Required fields, formats, the 3/5-year filing window, trips over 6 months or 1 year, gaps in the 5-year history. |
| Filing analysis | `backend/app/forms/n400_analysis.py` | Cross-checks the completed form the way an officer could: exact day counts for continuous residence and physical presence, refiling dates after a break, Parts 4, 7 and 8 against each other, marriage and spouse-citizenship timing, conditional residence, Selective Service by age, and more. Every finding cites its USCIS source, and our own heuristic thresholds are labelled as such. |
| Fill | `backend/app/pdf_fill.py` | Fills the AcroForm and removes the XFA packet so every viewer shows the values. |
| UI | `frontend/src` | React + Vite. Drag-and-drop upload, then a review screen that fills in as documents are read, with per-field sources, conflict pickers, an issue checklist, document progress (stop / retry / add more) and the PDF download. |

The server is stateless: uploads are processed in memory and never written to disk.

## Local model

Default: **Qwen3-VL 8B Instruct** (`qwen3-vl:8b-instruct-q4_K_M`, about 6 GB, Apache 2.0). It's a vision-language model that's strong at OCR and document understanding.

Benchmark: 4 synthetic client documents (Word questionnaire, text PDF, scanned PDF, phone photo), 36 checked fields, run on a 2019 laptop (i9-9980HK, 32 GB RAM, 4 GB GTX 1650):

| Model | Correct fields | Time per document | Notes |
|---|---|---|---|
| `qwen3-vl:8b-instruct-q4_K_M` (default) | 35/36 | 6–12 min | The one miss (a middle initial) is now handled by consolidation |
| `qwen3-vl:4b-instruct-q4_K_M` | 31/36 | 2–5 min | Misses were omissions (phone, email, maiden name) and a name-split error flagged as a conflict |
| `qwen3-vl:2b-instruct-q4_K_M` | 21/36 | 2–3 min | **Not supported:** confused the employer's address with the home address and invented values |

Use 8B on machines that can run it: Apple Silicon or a GPU with 8 GB or more, where it takes well under a minute per document. On older or GPU-less laptops, set `IMMIGRUNT_MODEL=qwen3-vl:4b-instruct-q4_K_M`. 4B's errors were mostly blanks, which validation and review catch, rather than wrong values.

| Setting (env var) | Default | |
|---|---|---|
| `IMMIGRUNT_MODEL` | `qwen3-vl:8b-instruct-q4_K_M` | any Ollama vision model |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | |
| `IMMIGRUNT_NUM_CTX_TEXT` | `8192` | context for text documents and single photos |
| `IMMIGRUNT_NUM_CTX` | `24576` | context for multi-page scans; lower it to save memory |
| `IMMIGRUNT_CONCURRENCY` | `1` | raise only on a machine with a large GPU |
| `IMMIGRUNT_TESSERACT` | found on `PATH` or in `C:\Program Files\Tesseract-OCR` | Tesseract for MRZ reading; without it, passports and green cards go to the model only |

Speed depends almost entirely on how much of the model fits in GPU memory. Output is capped at 2,048 tokens, so a model stuck in a loop fails that document instead of running indefinitely.

Not filled on purpose: **Part 9** (good moral character), **Part 10** (fee reduction) and the signatures. These are sworn answers from the applicant.

## Run

```bash
# backend
cd backend
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # (bin/ on macOS/Linux)
# install Ollama (https://ollama.com), then:
ollama pull qwen3-vl:8b-instruct-q4_K_M
# optional, for passport / green card MRZ: install Tesseract OCR
#   Windows: winget install UB-Mannheim.TesseractOCR   macOS: brew install tesseract
.venv/Scripts/python -m uvicorn app.main:app --port 8000

# frontend (dev, proxies /api to :8000)
cd frontend && npm install && npm run dev
# or build it once and let the backend serve it at http://localhost:8000
npm run build
```

Demo without Ollama (for UI work only: uploads are ignored and every field is canned sample data, with a banner saying so):

```bash
cd backend && .venv/Scripts/python -m tests.demo_server
```

Tests: `cd backend && .venv/Scripts/python -m pytest`

## Review tools

Tabs on the review screen, all built on the same case data:

| Tab | What it does | Model? |
|---|---|---|
| Filing analysis | Cross-checks the form against USCIS rules, with sources | No |
| Evidence | Lists what to collect from this case's facts and the N-400 Instructions | No |
| Travel | Compares Part 8 with a CBP I-94 history. Passport stamps are optional leads | Stamps only |
| Filing date | Earliest filing date, and what a planned trip would do to it | No |
| Part 9 | Records the applicant's answers to show what they could mean. **Never written to the PDF** | No |
| Client message | A draft to edit and send yourself, without identifiers or Part 9 topics | Translation only |

Clicking a source next to a field opens the document with the value highlighted (`backend/app/locate.py`). It searches for the value after extraction, so a value written differently may not be found, and the viewer says so.

## Adding a form

Add `backend/app/forms/<form>.py` with a `build_fields(profile, answers)` mapping and a validator, then expose it in `main.py`. The `Profile` schema and the extraction step are shared across forms. When mapping a new USCIS PDF, render it with field names overlaid. Its tooltips and field names are often wrong (the N-400 children table uses fields named `P7_EmployerName*`).
