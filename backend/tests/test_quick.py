from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import extract, main, quick
from app.ingest import Upload
from app.schema import DocumentType

from .make_id_samples import AAMVA, OUT, td1_green_card, td3

TODAY = date(2026, 11, 3)
PASSPORT = td3("RIVERA GOMEZ", "ELENA SOFIA", "G12345678", "MEX", "880314", "F", "310520")
GREEN_CARD = td1_green_card("098765432", "880314", "F", "300611", "MEX", "RIVERA GOMEZ", "ELENA SOFIA")


def test_passport_mrz():
    r = quick.parse_mrz(PASSPORT, TODAY)
    p = r.profile
    assert r.document_type == DocumentType.PASSPORT
    assert (p.name.family_name, p.name.given_name, p.name.middle_name) == ("Rivera Gomez", "Elena", "Sofia")
    assert (p.date_of_birth, p.sex.value, p.passport_number, p.passport_expiration) == (
        "1988-03-14", "F", "G12345678", "2031-05-20")
    assert p.country_of_citizenship == "Mexico"
    assert r.uncertain_fields == ["name.middle_name"]


def test_mrz_repairs_ocr_digit_confusion_and_flags_bad_checks():
    l1, l2 = PASSPORT
    misread = l2[:13] + "88O314" + l2[19:]  # letter O for zero in the birth date
    assert quick.parse_mrz([l1, misread], TODAY).profile.date_of_birth == "1988-03-14"
    broken = l2[:13] + "880315" + l2[19:]  # wrong digit: check digit no longer matches
    r = quick.parse_mrz([l1, broken], TODAY)
    assert r.profile.date_of_birth is None  # not used, so it can't outrank a correct reading
    assert any("failed its check digit" in o for o in r.observations)
    shifted = quick.parse_mrz([l1, l2[1:] + "<"], TODAY)  # OCR lost a character, so every position moved
    assert shifted.profile.date_of_birth is None and shifted.profile.passport_expiration is None


def test_green_card_mrz():
    r = quick.parse_mrz(GREEN_CARD, TODAY)
    p = r.profile
    assert r.document_type == DocumentType.GREEN_CARD
    assert (p.a_number, p.country_of_birth, p.date_of_birth) == ("098765432", "Mexico", "1988-03-14")
    assert "a_number" in r.uncertain_fields  # verify against the USCIS# on the front


def test_find_mrz_in_noisy_ocr_output():
    lines = ["PASAPORTE", "RIVERAGOMEZ", PASSPORT[0][:30] + " " + PASSPORT[0][30:], PASSPORT[1]]
    assert quick.find_mrz(lines) == PASSPORT
    assert quick.find_mrz(["NOTHING HERE", "<<<"]) is None


def test_aamva_license():
    r = quick.parse_aamva(AAMVA)
    p = r.profile
    assert r.document_type == DocumentType.DRIVERS_LICENSE
    assert (p.name.family_name, p.name.given_name, p.name.middle_name) == ("Rivera Gomez", "Elena", "Sofia")
    assert (p.date_of_birth, p.sex.value, p.height_feet, p.height_inches, p.weight_lbs) == ("1988-03-14", "F", 5, 4, 140)
    assert (p.eye_color.value, p.hair_color.value) == ("brown", "black")
    a = p.physical_address
    assert (a.street, a.unit_type.value, a.unit_number, a.city, a.state, a.zip_code) == (
        "2215 Maple Ave", "APT", "4B", "Houston", "TX", "77019")


def test_aamva_legacy_name_and_canadian_dates():
    legacy = "@\n\x1e\rANSI 6360010102DL00390187\nDLDAARIVERA,ELENA,SOFIA\nDBB03141988\nDBC2\nDAU5-04\n"
    p = quick.parse_aamva(legacy).profile
    assert (p.name.family_name, p.name.given_name, p.name.middle_name, p.height_inches) == ("Rivera", "Elena", "Sofia", 4)
    canadian = "@\n\x1e\rANSI 636012030002DL00410100\nDLDCSRIVERA\nDACELENA\nDBB19880314\nDCGCAN\n"
    assert quick.parse_aamva(canadian).profile.date_of_birth == "1988-03-14"


def test_quick_extract_reads_license_barcode_image():
    f = OUT / "drivers_license_back.png"
    r = quick.quick_extract(Upload(f.name, "image/png", f.read_bytes()))
    assert r.document_type == DocumentType.DRIVERS_LICENSE and r.profile.weight_lbs == 140


@pytest.mark.skipif(not quick.tesseract_path(), reason="Tesseract not installed")
@pytest.mark.parametrize("name,doc_type", [("passport.png", DocumentType.PASSPORT),
                                           ("green_card_back.png", DocumentType.GREEN_CARD)])
def test_quick_extract_ocrs_mrz_images(name, doc_type):
    f = OUT / name
    r = quick.quick_extract(Upload(f.name, "image/png", f.read_bytes()))
    assert r.document_type == doc_type and r.profile.date_of_birth == "1988-03-14"


def test_quick_extract_reads_mrz_from_pdf_text_layer_and_ignores_other_documents():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((40, 60), "Passport bio page (digital copy)\n" + "\n".join(PASSPORT), fontname="cour", fontsize=9)
    r = quick.quick_extract(Upload("passport.pdf", "application/pdf", doc.tobytes()))
    assert r.profile.passport_number == "G12345678"
    assert quick.quick_extract(Upload("notes.txt", "text/plain", b"no ids here")) is None


def test_api_quick_and_consolidate():
    client = TestClient(main.app)
    f = OUT / "drivers_license_back.png"
    r = client.post("/api/extract/quick", files={"file": (f.name, f.read_bytes(), "image/png")}).json()
    assert r["document"]["document_type"] == "drivers_license_or_state_id"
    none = client.post("/api/extract/quick", files={"file": ("a.txt", b"hello", "text/plain")}).json()
    assert none == {"document": None, "extraction": None}

    model_view = {**r["extraction"], "profile": {**r["extraction"]["profile"], "weight_lbs": 150}}
    merged = client.post("/api/consolidate", json={"extractions": [
        {"filename": "license.png (barcode)", "extraction": r["extraction"]},
        {"filename": "license.png", "extraction": model_view},
    ]}).json()
    assert merged["profile"]["weight_lbs"] == 140  # same document type: the earlier (instant) result wins
    assert [c["path"] for c in merged["conflicts"]] == ["weight_lbs"]


def test_api_extract_document(monkeypatch):
    async def fake_extract_all(uploads, hint):
        return [quick.parse_mrz(PASSPORT, TODAY)]

    monkeypatch.setattr(extract, "extract_all", fake_extract_all)
    r = TestClient(main.app).post("/api/extract/document", files={"file": ("p.jpg", b"x", "image/jpeg")}).json()
    assert r["document"]["ok"] and r["extraction"]["profile"]["passport_number"] == "G12345678"


def _on_letter_page(name: str) -> bytes:
    """A sample ID placed in the top corner of a white letter-size scan."""
    card = pymupdf.Pixmap((OUT / name).read_bytes())
    doc = pymupdf.open()
    page = doc.new_page(width=card.width * 1.5, height=card.width * 1.5 * 11 / 8.5)
    page.insert_image(pymupdf.Rect(40, 40, 40 + card.width, 40 + card.height), pixmap=card)
    return page.get_pixmap().tobytes("png")


@pytest.mark.parametrize("name,doc_type", [
    ("passport.png", DocumentType.PASSPORT), ("green_card_back.png", DocumentType.GREEN_CARD)])
def test_quick_extract_finds_mrz_on_a_card_placed_on_a_full_page_scan(name, doc_type):
    r = quick.quick_extract(Upload(name, "image/png", _on_letter_page(name)))
    assert r is not None and r.document_type == doc_type


def test_quick_extract_runs_in_parallel():
    names = ["drivers_license_back.png", "passport.png", "green_card_back.png"] * 2
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda n: quick.quick_extract(Upload(n, "image/png", (OUT / n).read_bytes())), names))
    assert [r.document_type for r in results] == [
        DocumentType.DRIVERS_LICENSE, DocumentType.PASSPORT, DocumentType.GREEN_CARD] * 2


def test_quick_extract_reads_a_strip_cropped_tightly_to_its_lines():
    if not quick.tesseract_path():
        pytest.skip("Tesseract is not installed")
    doc = pymupdf.open()
    page = doc.new_page(width=856, height=260)
    for i, line in enumerate(td1_green_card("012345678", "850403", "F", "261108", "NGA", "ADEYEMI", "KEMI")):
        page.insert_text((40, 60 + i * 60), line, fontsize=32, fontname="cour")
    r = quick.quick_extract(Upload("back.png", "image/png", page.get_pixmap(dpi=100).tobytes("png")))
    assert r is not None and r.document_type == DocumentType.GREEN_CARD

