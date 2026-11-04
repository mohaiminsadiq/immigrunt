import asyncio
import io
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import extract, main
from app.consolidate import consolidate, empty_profile
from app.forms import n400
from app.forms.n400_validate import validate
from app.ingest import MAX_IMAGE_EDGE, MAX_IMAGES_PER_DOCUMENT, ModelInput, UnsupportedFile, Upload, to_model_input
from app.pdf_fill import fill_pdf
from app.schema import DocumentExtraction, DocumentType, Profile

from .fixtures import sample_answers, sample_profile

FORM = Path(__file__).resolve().parents[2] / "forms" / "n-400.pdf"


def extraction(doc_type: DocumentType, **profile_fields) -> DocumentExtraction:
    p = empty_profile().model_dump()
    p.update(profile_fields)
    return DocumentExtraction(document_type=doc_type, summary="", profile=Profile.model_validate(p),
                              uncertain_fields=[], observations=[])


def field_values(pdf: bytes) -> dict[str, str]:
    doc = pymupdf.open(stream=pdf)
    return {w.field_name.removeprefix("form1[0]."): w.field_value for page in doc for w in page.widgets()}


# --- form filling ------------------------------------------------------------

def test_every_mapped_field_exists_in_pdf():
    text, checks = n400.build_fields(sample_profile(), sample_answers(), today=date(2026, 11, 3))
    _, missing = fill_pdf(FORM, text, checks)
    assert missing == []


def test_fill_values_and_xfa_removed():
    text, checks = n400.build_fields(sample_profile(), sample_answers(), today=date(2026, 11, 3))
    pdf, _ = fill_pdf(FORM, text, checks)
    v = field_values(pdf)
    assert v["#subform[0].P2_Line1_FamilyName[0]"] == "Rivera"
    assert v["#subform[12].P2_Line1_FamilyName[1]"] == "Rivera"
    assert v["#subform[1].P2_Line8_DateOfBirth[0]"] == "04/12/1988"
    assert v["#subform[1].P2_Line7_Gender[1]"] == "F"  # Female box ticked
    assert v["#subform[1].P2_Line7_Gender[0]"] in ("", "Off")
    assert v["#subform[2].P4_Line1_State[0]"].strip() == "TX"
    assert v["#subform[2].P7_Line2_Race[4]"] == "W"
    assert [v[f"#subform[2].P7_Line4_Pounds{i}[0]"] for i in (1, 2, 3)] == ["1", "3", "5"]
    assert v["#subform[3].P10_Line4a_GivenName[0]"] == "Daniel"
    assert v["#subform[4].P7_EmployerName1[0]"] == "Lucas Rivera"
    assert all(v[k] == "012345678" for k in v if k.endswith(("Line1_AlienNumber[0]", "Line1_AlienNumber[5]")))
    doc = pymupdf.open(stream=pdf)
    acro = doc.xref_get_key(doc.pdf_catalog(), "AcroForm")[1].split()[0]
    assert doc.xref_get_key(int(acro), "XFA")[0] == "null"
    assert not doc.is_encrypted


def test_spouse_items_skipped_for_general_eligibility():
    answers = sample_answers().model_copy(update={"eligibility": n400.Eligibility.GENERAL})
    text, _ = n400.build_fields(sample_profile(), answers)
    assert "#subform[3].P10_Line4a_FamilyName[0]" not in text


def test_overflow_goes_to_part_14():
    p = sample_profile()
    trip = p.trips_outside_us[0]
    p.trips_outside_us = [trip] * 7
    text, _ = n400.build_fields(p, sample_answers())
    assert text["#subform[12].P11_Line3B[0]"] == "8"
    assert "Trip" in text["#subform[12].P11_Line3D[0]"]


def test_adult_children_excluded():
    p = sample_profile()
    p.children[0].date_of_birth = "2000-01-01"
    text, _ = n400.build_fields(p, sample_answers(), today=date(2026, 11, 3))
    assert text["#subform[4].P11_Line1_TotalChildren[0]"] == "0"


# --- consolidation -----------------------------------------------------------

def test_consolidate_prefers_authoritative_source_and_flags_conflict():
    docs = [
        ("resume.pdf", extraction(DocumentType.RESUME, date_of_birth="1988-04-21",
                                  email="e@example.com")),
        ("green_card.jpg", extraction(DocumentType.GREEN_CARD, date_of_birth="1988-04-12",
                                      a_number="012345678")),
    ]
    out = consolidate(docs)
    assert out["profile"].date_of_birth == "1988-04-12"
    assert out["profile"].email == "e@example.com"
    assert out["profile"].a_number == "012345678"
    [conflict] = out["conflicts"]
    assert conflict["path"] == "date_of_birth" and conflict["chosen_from"] == "green_card.jpg"
    assert out["provenance"]["a_number"][0]["filename"] == "green_card.jpg"


def test_consolidate_merges_lists_and_nested():
    job = {"employer_or_school": "Acme", "city": None, "state_or_province": None, "zip_or_postal_code": None,
           "country": None, "date_from": "2020-01-01", "date_to": None, "occupation_or_field_of_study": None}
    richer = {**job, "employer_or_school": "ACME", "city": "Austin"}
    spouse = sample_profile().spouse.model_dump()
    docs = [
        ("w2.pdf", extraction(DocumentType.PAY_STUB_OR_W2, employment=[job])),
        ("resume.docx", extraction(DocumentType.RESUME, employment=[richer])),
        ("marriage.pdf", extraction(DocumentType.MARRIAGE_CERTIFICATE, spouse=spouse)),
    ]
    out = consolidate(docs)
    assert len(out["profile"].employment) == 1
    assert out["profile"].employment[0].city == "Austin"
    assert out["profile"].spouse.name.given_name == "Daniel"
    assert out["conflicts"] == []


def test_consolidate_initial_agrees_with_full_name():
    docs = [
        ("pay_stub.pdf", extraction(DocumentType.PAY_STUB_OR_W2, name={
            "family_name": "Rivera", "given_name": "Elena", "middle_name": "S."})),
        ("intake.docx", extraction(DocumentType.QUESTIONNAIRE, name={
            "family_name": "Rivera", "given_name": "Elena", "middle_name": "Sofia"})),
    ]
    out = consolidate(docs)
    assert out["profile"].name.middle_name == "Sofia"
    assert out["conflicts"] == []


def test_consolidate_sorts_history_most_recent_first():
    def job(name, start):
        return {"employer_or_school": name, "city": None, "state_or_province": None, "zip_or_postal_code": None,
                "country": None, "date_from": start, "date_to": None, "occupation_or_field_of_study": None}
    docs = [
        ("letter.pdf", extraction(DocumentType.EMPLOYMENT_LETTER, employment=[job("Old", "2019-07-15")])),
        ("stub.pdf", extraction(DocumentType.PAY_STUB_OR_W2, employment=[job("New", "2022-09-01")])),
    ]
    assert [j.employer_or_school for j in consolidate(docs)["profile"].employment] == ["New", "Old"]


def test_consolidate_empty():
    out = consolidate([])
    assert out["profile"] == empty_profile()


# --- validation --------------------------------------------------------------

def test_validation_happy_path_has_no_errors():
    issues = validate(sample_profile(), sample_answers(), today=date(2026, 11, 3))
    assert [i for i in issues if i["severity"] == "error"] == []


def test_validation_catches_problems():
    p = sample_profile()
    p.a_number = "12345"
    p.date_became_permanent_resident = "2025-01-01"
    p.trips_outside_us[0].date_returned_us = "2024-09-01"  # ~8.5 months
    p.physical_address.state = "XX"
    issues = validate(p, sample_answers(), today=date(2026, 11, 3))
    by_path = {(i["path"], i["severity"]) for i in issues}
    assert ("a_number", "error") in by_path
    assert ("date_became_permanent_resident", "error") in by_path  # too early to file
    assert ("trips_outside_us.0", "warning") in by_path
    assert ("physical_address.state", "error") in by_path


# --- ingest ------------------------------------------------------------------

def test_ingest_image_is_normalized_and_downscaled():
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 5000, 3000), False)
    pix.clear_with(200)
    doc = to_model_input(Upload("scan.png", "image/png", pix.tobytes("png")))
    [img] = doc.images
    assert img[:2] == bytes([0xFF, 0xD8])  # JPEG magic
    out = pymupdf.Pixmap(img)
    assert max(out.width, out.height) <= MAX_IMAGE_EDGE


def test_ingest_docx():
    import docx
    d = docx.Document()
    d.add_paragraph("Name: Elena Rivera")
    buf = io.BytesIO()
    d.save(buf)
    doc = to_model_input(Upload("q.docx", "", buf.getvalue()))
    assert "Elena" in doc.text and not doc.images


def test_ingest_pdf_uses_text_layer_and_renders_scanned_pages():
    pdf = pymupdf.open()
    pdf.new_page().insert_textbox(pymupdf.Rect(72, 72, 540, 400), "Lease agreement for 1200 Barton Springs Rd. " * 10)
    pdf.new_page()  # blank page stands in for a scan
    doc = to_model_input(Upload("lease.pdf", "application/pdf", pdf.tobytes()))
    assert "--- Page 1 ---" in doc.text and "Barton Springs" in doc.text
    assert len(doc.images) == 1


def test_ingest_pdf_caps_scanned_pages():
    pdf = pymupdf.open()
    for _ in range(MAX_IMAGES_PER_DOCUMENT + 2):
        pdf.new_page()
    doc = to_model_input(Upload("scan.pdf", "application/pdf", pdf.tobytes()))
    assert len(doc.images) == MAX_IMAGES_PER_DOCUMENT
    assert "were not read" in doc.notes[0]


def test_ingest_rejects_unknown():
    with pytest.raises(UnsupportedFile):
        to_model_input(Upload("archive.zip", "application/zip", b"PK.."))


# --- extraction (Ollama stubbed) ----------------------------------------------

class FakeOllama:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def chat(self, **kwargs):
        self.calls.append(kwargs)
        content, reason = self.replies.pop(0)
        return SimpleNamespace(message=SimpleNamespace(content=content), done_reason=reason)


def _good_json():
    return extraction(DocumentType.GREEN_CARD, a_number="012345678").model_dump_json()


def test_extract_document_sends_schema_images_and_context():
    client = FakeOllama([(_good_json(), "stop")])
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 60), False)
    result = asyncio.run(extract.extract_document(
        client, Upload("gc.png", "image/png", pix.tobytes("png")), "Elena Rivera"))
    assert result.profile.a_number == "012345678"
    [call] = client.calls
    assert call["model"] == extract.MODEL
    assert call["format"] == extract.SCHEMA
    # one photo fits the small bucket (~4k prompt tokens measured live)
    assert call["options"]["num_ctx"] == extract.NUM_CTX_TEXT and call["options"]["temperature"] == 0
    user = call["messages"][-1]
    assert len(user["images"]) == 1 and "Elena Rivera" in user["content"]


def test_extract_document_retries_invalid_output_then_fails():
    ok = FakeOllama([('{"document_type": "nope"}', "stop"), (_good_json(), "stop")])
    assert asyncio.run(extract.extract_document(ok, Upload("a.txt", "", b"hello"))).document_type.value == "green_card"
    assert ok.calls[1]["messages"][-1]["content"].startswith("That response was rejected")

    bad = FakeOllama([("{", "length"), ("{", "length")])
    with pytest.raises(extract.ExtractionError, match="cut off"):
        asyncio.run(extract.extract_document(bad, Upload("a.txt", "", b"hello")))


def test_sparse_output_is_filled_with_defaults():
    assert extract.SCHEMA["required"] == ["document_type", "summary", "profile"]
    assert "required" not in extract.SCHEMA["$defs"]["Profile"]
    sparse = {
        "document_type": "pay_stub_or_w2", "summary": "Pay stub",
        "profile": {"name": {"given_name": "Elena"}, "employment": [{"employer_or_school": "Acme"}],
                    "physical_address": {"city": "Austin"}},
    }
    result = extract.parse_extraction(json.dumps(sparse))
    p = result.profile
    assert p.name.given_name == "Elena" and p.name.family_name is None
    assert p.employment[0].employer_or_school == "Acme" and p.employment[0].date_from is None
    assert p.physical_address.city == "Austin" and p.mailing_address is None and p.spouse is None
    assert p.trips_outside_us == [] and result.observations == []


def test_context_size_buckets():
    assert extract.context_size(ModelInput(text="short pay stub")) == extract.NUM_CTX_TEXT
    assert extract.context_size(ModelInput(images=[b"x"] * 3)) == extract.NUM_CTX


def test_api_reports_missing_model(monkeypatch):
    async def unavailable(uploads, hint=None):
        raise extract.ModelUnavailable("Model 'x' is not installed. Run: ollama pull x")

    monkeypatch.setattr(extract, "extract_all", unavailable)
    r = TestClient(main.app).post("/api/extract", files=[("files", ("a.txt", b"x", "text/plain"))])
    assert r.status_code == 503 and "ollama pull" in r.json()["detail"]


# --- API ---------------------------------------------------------------------

def test_api_extract_and_fill(monkeypatch):
    async def fake_extract_all(uploads, hint=None):
        return [extraction(DocumentType.GREEN_CARD, a_number="012345678", name={
            "family_name": "Rivera", "given_name": "Elena", "middle_name": None}),
            extract.ExtractionError("The model declined to process b.png.")]

    monkeypatch.setattr(extract, "extract_all", fake_extract_all)
    client = TestClient(main.app)
    r = client.post("/api/extract", files=[("files", ("a.png", b"x", "image/png")),
                                           ("files", ("b.png", b"y", "image/png"))])
    assert r.status_code == 200
    body = r.json()
    assert [d["ok"] for d in body["documents"]] == [True, False]
    assert body["profile"]["a_number"] == "012345678"

    req = {"profile": sample_profile().model_dump(mode="json"), "answers": sample_answers().model_dump(mode="json")}
    r = client.post("/api/forms/n-400/validate", json=req)
    assert r.status_code == 200 and isinstance(r.json()["issues"], list)
    r = client.post("/api/forms/n-400/fill", json=req)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert "N-400_Rivera.pdf" in r.headers["content-disposition"]


def test_long_values_shrink_to_fit_narrow_cells():
    p = sample_profile()
    p.employment[0].employer_or_school = "Houston Methodist Hospital Research Institute"
    text, checks = n400.build_fields(p, sample_answers())
    pdf, _ = fill_pdf(FORM, text, checks)
    doc = pymupdf.open(stream=pdf)
    [w] = [w for w in doc[4].widgets() if w.field_name.endswith("P5_EmployerName1[0]")]
    assert w.field_value == "Houston Methodist Hospital Research Institute"
    assert 6 <= w.text_fontsize < 10
