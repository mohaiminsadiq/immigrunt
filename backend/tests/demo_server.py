"""Run the app with the local model stubbed out, for UI work without Ollama.

    .venv/Scripts/python -m tests.demo_server

Every upload gets a canned extraction chosen by position (green card, driver's
license, résumé...) that ignores the file's contents, including a deliberate date-of-birth conflict.
"""

import uvicorn

from app import extract, main
from app.schema import DocumentType

from .fixtures import sample_profile
from .test_pipeline import extraction


def _canned(i: int, filename: str):
    full = sample_profile()
    kinds = [
        (DocumentType.GREEN_CARD, dict(
            name=full.name.model_dump(), a_number=full.a_number, date_of_birth=full.date_of_birth,
            sex="F", country_of_birth="Mexico", date_became_permanent_resident=full.date_became_permanent_resident)),
        (DocumentType.DRIVERS_LICENSE, dict(
            name=full.name.model_dump(), date_of_birth="1988-04-21",
            physical_address=full.physical_address.model_dump(), height_feet=5, height_inches=4,
            weight_lbs=135, eye_color="brown", hair_color="black")),
        (DocumentType.RESUME, dict(
            name=full.name.model_dump(), email=full.email, daytime_phone=full.daytime_phone,
            employment=[e.model_dump() for e in full.employment])),
        (DocumentType.MARRIAGE_CERTIFICATE, dict(
            marital_status="married", spouse=full.spouse.model_dump(),
            other_names=[n.model_dump() for n in full.other_names])),
    ]
    doc_type, fields = kinds[i % len(kinds)]
    ext = extraction(doc_type, **fields)
    ext.summary = f"Demo extraction for {filename}."
    if doc_type == DocumentType.DRIVERS_LICENSE:
        ext.uncertain_fields = ["weight_lbs"]
        ext.observations = ["License expires 04/12/2027."]
    return ext


async def fake_extract_all(uploads, applicant_hint=None):
    return [_canned(i, u.filename) for i, u in enumerate(uploads)]


extract.extract_all = fake_extract_all
main.DEMO_MODE = True  # the UI shows a banner: nothing here comes from the uploaded documents

if __name__ == "__main__":
    uvicorn.run(main.app, host="127.0.0.1", port=8000)
