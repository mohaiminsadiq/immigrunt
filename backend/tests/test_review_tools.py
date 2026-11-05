"""Part 9 screening, evidence checklist, filing planner, travel cross-check, client message, source locator."""

from datetime import date

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import locate, main
from app.consolidate import empty_profile
from app.forms import n400, n400_screening as screening
from app.forms.n400 import Eligibility, N400Answers
from app.forms.n400_analysis import analyze
from app.forms.n400_evidence import checklist
from app.forms.n400_followup import build_message
from app.forms.n400_planner import PlannedTrip, plan
from app.ingest import Upload
from app.pdf_fill import fill_pdf
from app.schema import Trip
from app.travel import Crossing, compare, parse_i94_text, quick_crossings, recorded_trips

from .fixtures import sample_answers, sample_profile
from .test_quick import OUT

TODAY = date(2026, 11, 3)
GENERAL = N400Answers(eligibility=Eligibility.GENERAL)


def trips(*pairs):
    return [Trip(date_left_us=l, date_returned_us=r, countries="Mexico") for l, r in pairs]


def i94(*rows):
    return [Crossing(date=d, type=t) for d, t in rows]


def titles(result):
    return [f["title"] for f in result["findings"]]


# --- Part 9 screening ---------------------------------------------------------------------------

def test_screening_flags_risky_answers_with_a_source_and_ignores_safe_ones():
    a = N400Answers(screening={"1": "yes", "15b": "yes", "3": "no", "17g": "discuss"})
    found = {f["path"]: f for f in analyze(empty_profile(), a, today=TODAY)["findings"] if f["category"] == "Part 9 screening"}
    assert set(found) == {"answers.screening.1", "answers.screening.15b", "answers.screening.17g"}
    assert found["answers.screening.1"]["severity"] == "critical"
    assert found["answers.screening.15b"]["severity"] == "risk"
    assert found["answers.screening.17g"]["severity"] == "verify"
    assert all(f["authority"]["url"].startswith("https://") for f in found.values())


def test_probation_is_risky_when_the_answer_is_no():
    assert [f["path"] for f in screening.findings({"16": "no"})] == ["answers.screening.16"]
    assert screening.findings({"16": "yes"}) == []


def test_screening_summary_counts_answers():
    assert screening.summary({"1": "no", "2": "yes"}) == {"total": len(screening.ITEMS), "answered": 2, "flagged": 1}


def test_screening_answers_are_never_written_to_the_pdf():
    every_yes = {item.id: "yes" for item in screening.ITEMS}
    plain = sample_answers()
    screened = plain.model_copy(update={"screening": every_yes})
    assert n400.build_fields(sample_profile(), plain) == n400.build_fields(sample_profile(), screened)

    def filled(answers):
        text, checks = n400.build_fields(sample_profile(), answers)
        pdf, missing = fill_pdf(main.FORMS_DIR / "n-400.pdf", text, checks)
        assert not missing
        return {w.field_name: w.field_value for page in pymupdf.open(stream=pdf, filetype="pdf") for w in page.widgets()}

    assert filled(plain) == filled(screened)


def test_ask_the_applicant_no_longer_repeats_the_screening():
    topics = [q["topic"] for q in analyze(empty_profile(), GENERAL, today=TODAY)["questions"]]
    assert not {"Taxes", "Voting", "False claims", "Arrests"} & set(topics)


# --- evidence checklist --------------------------------------------------------------------------

def _ids(p, a, docs=()):
    return {i["id"]: i for i in checklist(p, a, list(docs), today=TODAY)["items"]}


def test_marriage_basis_asks_for_marriage_evidence_and_sees_what_was_uploaded():
    items = _ids(sample_profile(), sample_answers(), [{"filename": "cert.pdf", "document_type": "marriage_certificate"}])
    assert items["marriage_certificate"]["status"] == "have"
    assert items["marriage_certificate"]["files"] == ["cert.pdf"]
    assert items["spouse_citizenship"]["status"] == "missing"
    assert items["marital_union"]["requirement"] == "required"
    assert "marriage_certificate" not in _ids(sample_profile(), GENERAL)


def test_reviewer_can_correct_the_automatic_match_and_the_message_follows():
    docs = [{"filename": "someone_else.pdf", "document_type": "marriage_certificate"}]
    wrong = checklist(sample_profile(), sample_answers(), docs, TODAY, {"marriage_certificate": False, "spouse_citizenship": True})
    items = {i["id"]: i for i in wrong["items"]}
    assert items["marriage_certificate"]["status"] == "missing" and items["marriage_certificate"]["overridden"]
    assert items["spouse_citizenship"]["status"] == "have"
    m = build_message(sample_profile(), sample_answers(), docs, [], [], TODAY, {"marriage_certificate": False})["message"]
    assert "Current marriage certificate" in m


def test_long_trip_asks_for_continuous_residence_evidence():
    p = empty_profile()
    p.trips_outside_us = trips(("2025-01-10", "2025-11-20"))
    items = _ids(p, GENERAL)
    assert {"trip_transcripts", "trip_housing_pay", "trip_bank_car", "trip_passport", "i94"} <= set(items)
    assert "n470" not in items
    p.trips_outside_us = trips(("2025-06-10", "2025-06-20"))
    assert "trip_transcripts" not in _ids(p, GENERAL)


def test_year_long_trip_asks_about_n470():
    p = empty_profile()
    p.trips_outside_us = trips(("2024-06-01", "2025-08-01"))
    assert "n470" in _ids(p, GENERAL)


def test_part9_answers_add_their_evidence():
    a = N400Answers(eligibility=Eligibility.GENERAL, screening={"15b": "yes", "3": "yes", "22": "yes"})
    assert {"criminal", "taxes", "selective_service"} <= set(_ids(empty_profile(), a))
    assert not {"criminal", "taxes"} & set(_ids(empty_profile(), GENERAL))


def test_child_living_apart_needs_support_evidence_and_disability_needs_n648():
    p = sample_profile()
    assert "support" not in _ids(p, GENERAL)
    p.children[0].residence = "lives with other parent"
    assert "support" in _ids(p, GENERAL)
    assert "n648" in _ids(p, N400Answers(eligibility=Eligibility.GENERAL, disability_exception=True))


# --- planner ----------------------------------------------------------------------------------------

def _resident(lpr="2015-01-01", *trip_pairs):
    p = empty_profile()
    p.date_became_permanent_resident = lpr
    p.trips_outside_us = trips(*trip_pairs)
    return p


def test_plan_needs_basis_and_resident_date():
    assert plan(empty_profile(), GENERAL, today=TODAY)["ready"] is False
    assert plan(_resident(), N400Answers(), today=TODAY)["ready"] is False
    assert plan(_resident(), N400Answers(eligibility=Eligibility.MILITARY_ONE_YEAR), today=TODAY)["ready"] is False


def test_long_resident_with_no_trips_can_file_today():
    r = plan(_resident(), GENERAL, today=TODAY)
    assert r["current"]["clean_date"] == TODAY.isoformat()
    assert r["current"]["rebuttal_date"] is None


def test_new_resident_waits_for_the_early_filing_date():
    # 5 years after 2024-06-01, less 90 days.
    r = plan(_resident("2024-06-01"), GENERAL, today=TODAY)
    assert r["current"]["clean_date"] == "2029-03-03"
    assert any("90-day" in reason for reason in r["current"]["reasons"])


def test_trip_over_180_days_delays_the_clean_date_but_not_the_rebuttal_date():
    r = plan(_resident("2015-01-01", ("2025-01-10", "2025-11-20")), GENERAL, today=TODAY)
    clean = date.fromisoformat(r["current"]["clean_date"])
    assert r["current"]["rebuttal_date"] == TODAY.isoformat()
    # 133 of the 313 days must have left the 5-year window (2025-01-11 + 132 days = 2025-05-23).
    assert clean == date(2030, 5, 24)


def test_planned_trip_changes_the_date_and_warns():
    p = _resident()
    r = plan(p, GENERAL, PlannedTrip(date_left_us="2027-01-01", date_returned_us="2027-12-01"), today=TODAY)
    # Filing before leaving is still possible, but filing afterwards has to wait for the trip to age out.
    assert r["with_trip"]["clean_date"] == TODAY.isoformat()
    assert r["with_trip"]["after_return_date"] > "2031"
    assert r["with_trip"]["rebuttal_after_return_date"] == "2027-12-02"
    assert any("presumed to break" in n["text"] for n in r["notes"])
    assert any("until the oath" in n["text"] for n in r["notes"])


def test_short_planned_trip_has_no_effect_and_trip_after_filing_is_noted():
    a = N400Answers(eligibility=Eligibility.GENERAL, planned_filing_date="2026-12-01")
    r = plan(_resident(), a, PlannedTrip(date_left_us="2027-02-01", date_returned_us="2027-02-15"), today=TODAY)
    assert r["with_trip"]["clean_date"] == r["current"]["clean_date"]
    assert any("after the planned filing date" in n["text"] for n in r["notes"])


def test_planned_filing_inside_the_trip_is_critical_and_bad_dates_are_reported():
    a = N400Answers(eligibility=Eligibility.GENERAL, planned_filing_date="2027-02-05")
    r = plan(_resident(), a, PlannedTrip(date_left_us="2027-02-01", date_returned_us="2027-02-15"), today=TODAY)
    assert any(n["severity"] == "critical" and "falls during" in n["text"] for n in r["notes"])
    r = plan(_resident(), GENERAL, PlannedTrip(date_left_us="2027-02-15", date_returned_us="2027-02-01"), today=TODAY)
    assert r["with_trip"] is None and "must be after" in r["notes"][0]["text"]


def test_marriage_basis_waits_for_three_years_of_marriage():
    p = sample_profile()
    p.spouse.date_of_marriage = "2025-06-01"
    r = plan(p, sample_answers(), today=TODAY)
    assert r["current"]["clean_date"] == "2028-06-01"
    assert "3 years of marriage" in r["current"]["reasons"]


def test_earliest_date_is_never_during_a_trip():
    r = plan(_resident("2015-01-01", ("2026-11-01", "2026-11-20")), GENERAL, today=TODAY)
    assert r["current"]["clean_date"] == "2026-11-21"


# --- I-94 parsing ------------------------------------------------------------------------------------

def test_parses_rows_on_one_line_or_cell_by_cell_and_sorts_oldest_first():
    one_line = "Row Date Type Location\n1 2024-01-05 Arrival DAL\n2 2023-12-20 Departure AUS\n"
    cells = "1\n2024-01-05\nArrival\nDAL - Dallas, TX\n2\n12/20/2023\nDeparture\nAUS\n"
    for text in (one_line, cells):
        rows = parse_i94_text(text)
        assert [(c.date, c.type) for c in rows] == [("2023-12-20", "departure"), ("2024-01-05", "arrival")]
    assert parse_i94_text(cells)[1].location == "DAL - Dallas, TX"


def test_parses_month_name_and_timestamp_dates_and_skips_bad_ones():
    rows = parse_i94_text("Jan 5, 2024 Arrival DAL\n20 December 2023 Departure AUS\n2022-03-01T00:00:00Z Arrival NYC\n13/45/2021 Arrival X\n")
    assert [c.date for c in rows] == ["2022-03-01", "2023-12-20", "2024-01-05"]


def test_quick_detection_needs_two_rows():
    assert quick_crossings(Upload("a.txt", "text/plain", b"Signed 2024-01-05 Arrival of goods")) == []
    assert len(quick_crossings(Upload("a.txt", "text/plain", b"2024-01-05 Arrival DAL\n2023-12-20 Departure AUS"))) == 2


def test_i94_text_pdf_is_detected_by_the_quick_route():
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 80), "Date Type Location\n2024-01-05 Arrival DAL\n2023-12-20 Departure AUS")
    r = TestClient(main.app).post("/api/extract/quick", files={"file": ("history.pdf", doc.tobytes(), "application/pdf")}).json()
    assert [c["type"] for c in r["crossings"]] == ["departure", "arrival"]


def test_i94_screenshot_is_read_through_ocr():
    pytest.importorskip("zxingcpp")
    from app.quick import tesseract_path
    if not tesseract_path():
        pytest.skip("Tesseract is not installed")
    doc = pymupdf.open()
    page = doc.new_page(width=700, height=240)
    page.insert_text((40, 60), "Date Type Location\n2024-01-05 Arrival DAL\n2023-12-20 Departure AUS", fontsize=16)
    png = page.get_pixmap(dpi=200).tobytes("png")
    r = TestClient(main.app).post("/api/travel/history", files={"file": ("shot.png", png, "image/png")}).json()
    assert [(c["date"], c["type"]) for c in r["crossings"]] == [("2023-12-20", "departure"), ("2024-01-05", "arrival")]


# --- trips against CBP -------------------------------------------------------------------------------

def _compare(listed, crossings):
    return compare(trips(*listed), crossings, TODAY, 5)


def _status(result):
    return [r["status"] for r in result["rows"]]


def test_pairs_departures_with_the_next_arrival():
    found = recorded_trips(i94(("2024-01-05", "arrival"), ("2023-12-20", "departure"), ("2025-03-01", "departure")))
    assert [(t.left, t.back) for t in found] == [(date(2023, 12, 20), date(2024, 1, 5)), (date(2025, 3, 1), None)]


def test_matching_trip_within_a_day_is_clean():
    r = _compare([("2023-12-20", "2024-01-05")], i94(("2023-12-21", "departure"), ("2024-01-05", "arrival")))
    assert _status(r) == ["match"] and r["findings"] == []


def test_trip_missing_from_the_form_is_a_risk_with_a_fix():
    r = _compare([], i94(("2023-12-20", "departure"), ("2024-01-05", "arrival")))
    assert r["findings"][0]["severity"] == "risk" and "isn't on the form" in r["findings"][0]["title"]
    assert r["rows"][0]["fix"] == {"date_left_us": "2023-12-20", "date_returned_us": "2024-01-05"}


def test_different_dates_are_flagged_by_size():
    near = _compare([("2023-12-20", "2024-01-05")], i94(("2023-12-20", "departure"), ("2024-01-08", "arrival")))
    assert near["findings"][0]["severity"] == "verify" and near["rows"][0]["status"] == "differs"
    far = _compare([("2023-12-20", "2024-01-05")], i94(("2023-12-20", "departure"), ("2024-02-05", "arrival")))
    assert far["findings"][0]["severity"] == "risk"
    assert far["rows"][0]["fix"]["date_returned_us"] == "2024-02-05"


def test_land_exit_with_a_matching_return_is_not_flagged():
    r = _compare([("2023-12-20", "2024-01-05")], i94(("2022-01-01", "arrival"), ("2024-01-05", "arrival")))
    assert r["findings"] == []
    assert _status(r) == ["first", "match"]


def test_unexplained_arrival_is_a_prompt_to_check():
    r = _compare([], i94(("2022-01-01", "arrival"), ("2024-01-05", "arrival")))
    assert [f["severity"] for f in r["findings"]] == ["verify"]
    assert "no departure" in r["findings"][0]["title"]


def test_listed_trip_with_no_record_only_prompts_and_day_trips_and_old_trips_are_ignored():
    r = _compare([("2023-12-20", "2024-01-05")], i94(("2023-01-01", "arrival"), ("2025-01-01", "departure"), ("2025-01-01", "arrival")))
    assert [(f["severity"], f["path"]) for f in r["findings"]] == [("verify", "trips_outside_us.0")]
    old = _compare([], i94(("2015-01-01", "departure"), ("2015-02-01", "arrival")))
    assert old["findings"] == []


def test_stamp_outside_every_trip_is_only_a_prompt():
    stamp = [Crossing(date="2024-06-01", type="stamp", location="MEXICO", source="passport_stamp")]
    r = _compare([("2023-12-20", "2024-01-05")], stamp)
    assert [f["severity"] for f in r["findings"]] == ["verify"] and "MEXICO" in r["findings"][0]["detail"]
    assert _compare([("2024-05-30", "2024-06-05")], stamp)["findings"] == []


def test_analysis_includes_travel_findings_only_when_there_is_a_history():
    p = empty_profile()
    assert analyze(p, GENERAL, today=TODAY)["travel"] is None
    r = analyze(p, GENERAL, today=TODAY, crossings=i94(("2023-12-20", "departure"), ("2024-01-05", "arrival")))
    assert any("isn't on the form" in t for t in titles(r))


# --- client message --------------------------------------------------------------------------------------

def test_message_asks_for_what_is_missing_and_uses_plain_language():
    m = build_message(empty_profile(), GENERAL, [], [], [], TODAY)["message"]
    assert "Information we still need:" in m
    assert "- Your date of birth" in m and "[Your name]" in m
    assert "answers." not in m and "date_of_birth" not in m


def test_message_never_contains_identifiers_or_part9_topics():
    p = sample_profile()
    a = sample_answers().model_copy(update={"screening": {"15b": "yes", "1": "yes"}})
    m = build_message(p, a, [], [], ["a_number", "ssn", "date_of_birth"], TODAY)["message"]
    for secret in (p.a_number, p.ssn, p.date_of_birth, "1234"):
        assert secret not in m
    assert "in private" in m


def test_message_never_reveals_part9_answers_through_requested_documents():
    every_yes = {item.id: "yes" for item in screening.ITEMS}
    p = sample_profile()
    a = sample_answers()
    without = build_message(p, a, [], [], [], TODAY)["message"]
    with_answers = build_message(p, a.model_copy(update={"screening": every_yes}), [], [], [], TODAY)["message"]
    assert with_answers == without.replace(
        "We also need to go over some background questions with you in private. Please call us to set a time. "
        "Please don't send those answers by email.\n\n", "")
    for word in ("arrest", "probation", "sentence", "removal", "selective service", "overdue", "vote", "child or spousal support"):
        assert word not in with_answers.lower()


def test_support_is_only_private_when_the_part9_answer_is_the_reason():
    p = sample_profile()
    assert _ids(p, N400Answers(screening={"17g": "yes"}))["support"]["group"] == "Part 9"
    p.children[0].residence = "lives with other parent"
    assert _ids(p, N400Answers(screening={"17g": "yes"}))["support"]["group"] == "Dependents"


def test_a_passport_id_page_does_not_count_as_stamp_pages():
    p = empty_profile()
    p.trips_outside_us = trips(("2025-01-10", "2025-11-20"))
    id_page = [{"filename": "passport.png", "document_type": "passport"}]
    assert _ids(p, GENERAL, id_page)["trip_passport"]["status"] == "missing"
    stamps = [{"filename": "stamps.png", "document_type": "passport_stamps"}]
    assert _ids(p, GENERAL, stamps)["trip_passport"]["status"] == "have"


def test_message_lists_travel_documents_and_questions_from_the_case():
    p = sample_profile()
    p.trips_outside_us = []
    crossings = i94(("2024-05-01", "departure"), ("2024-05-20", "arrival"))
    m = build_message(p, sample_answers(), [], crossings, [], TODAY)
    assert "from May 1, 2024 to May 20, 2024" in m["message"]
    assert "Current marriage certificate" in m["message"]
    assert "lived together" in m["message"]
    assert m["counts"]["travel"] == 1


def test_message_drops_documents_already_received_and_private_note_when_screened():
    every = {item.id: "no" for item in screening.ITEMS}
    a = sample_answers().model_copy(update={"screening": every})
    m = build_message(sample_profile(), a, [{"filename": "c.pdf", "document_type": "marriage_certificate"}], [], [], TODAY)["message"]
    assert "Current marriage certificate" not in m and "in private" not in m


# --- finding values in documents -----------------------------------------------------------------------------

def test_needles_cover_date_formats_and_skip_short_values():
    wanted = locate.needles("1988-03-14")
    for form in ("03141988", "3141988", "19880314", "march141988", "mar141988", "14mar1988"):
        assert form in wanted
    assert locate.needles("F") == []
    assert locate.needles(5) == []
    assert "012345678" in locate.needles("012345678") and "a12345678" in locate.needles("012345678")
    address = locate.needles({"street": "1200 Barton Springs Rd", "city": "Austin", "unit_number": "4B"})
    assert "1200bartonspringsrd" in address and "austin" in address and "4b" not in address


def test_find_boxes_spans_words_and_ignores_punctuation():
    words = [(0, 0, 10, 10, "Name:"), (12, 0, 30, 10, "RIVERA,"), (32, 0, 50, 10, "Elena"), (0, 20, 30, 30, "04/12/1988")]
    assert locate.find_boxes(words, ["riveraelena"]) == [(12, 0, 50, 10)]
    assert locate.find_boxes(words, locate.needles("1988-04-12")) == [(0, 20, 30, 30)]
    assert locate.find_boxes(words, ["nothere"]) == []


def _text_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Cover page")
    doc.new_page().insert_text((72, 200), "Employee: Elena Rivera\nHire date: 09/01/2022")
    return doc.tobytes()


def test_locates_a_value_on_the_right_pdf_page_with_a_relative_box():
    r = locate.locate(Upload("a.pdf", "application/pdf", _text_pdf()), "Elena Rivera")
    assert r["found"] and r["method"] == "text"
    page = r["pages"][0]
    assert page["number"] == 2 and page["image"]
    box = page["boxes"][0]
    assert 0 < box["x"] < 1 and 0 < box["y"] < 1 and box["w"] > 0


def test_not_found_still_returns_the_first_page_to_look_at():
    r = locate.locate(Upload("a.pdf", "application/pdf", _text_pdf()), "Nobody Here")
    assert r["found"] is False and r["pages"][0]["number"] == 1 and r["pages"][0]["boxes"] == []


def test_locates_a_value_in_a_photo_through_ocr():
    from app.quick import tesseract_path
    if not tesseract_path():
        pytest.skip("Tesseract is not installed")
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=300)
    page.insert_text((40, 150), "Hire date: 09/01/2022", fontsize=22)
    r = locate.locate(Upload("p.png", "image/png", page.get_pixmap(dpi=150).tobytes("png")), "2022-09-01")
    assert r["found"] and r["method"] == "ocr"
    assert 0 < r["pages"][0]["boxes"][0]["x"] < 1


def test_ocr_runs_once_per_page_and_the_cache_is_bounded(monkeypatch):
    import numpy as np
    calls = []

    def fake(img, exe):
        calls.append(1)
        return [(0, 0, 10, 10, "word")]

    monkeypatch.setattr(locate, "_run_ocr", fake)
    locate._ocr_cache.clear()
    page = np.zeros((5, 5), dtype=np.uint8)
    assert locate._ocr_words(page, "x") == locate._ocr_words(page, "x")
    assert len(calls) == 1
    for i in range(locate.OCR_CACHE_PAGES + 5):
        locate._ocr_words(np.full((5, 5), i, dtype=np.uint8), "x")
    assert len(locate._ocr_cache) == locate.OCR_CACHE_PAGES
    locate._ocr_cache.clear()


def test_locates_a_value_in_a_text_file_and_marks_the_line():
    r = locate.locate(Upload("n.txt", "text/plain", b"Intake notes\nEmail: elena@example.com\nOther"), "elena@example.com")
    assert r["kind"] == "text" and r["found"]
    assert [l["text"] for l in r["lines"] if l["hit"]] == ["Email: elena@example.com"]


def test_locate_route_takes_json_and_rejects_unknown_types():
    client = TestClient(main.app)
    ok = client.post("/api/documents/locate", files={"file": ("a.pdf", _text_pdf(), "application/pdf")}, data={"value": '"Elena Rivera"'})
    assert ok.json()["found"]
    bad = client.post("/api/documents/locate", files={"file": ("a.zzz", b"x", "application/x")}, data={"value": '"x"'})
    assert bad.status_code == 400


# --- routes ------------------------------------------------------------------------------------------------------

def test_routes_accept_the_new_request_shapes():
    client = TestClient(main.app)
    body = {"profile": empty_profile().model_dump(mode="json"), "answers": GENERAL.model_dump(mode="json")}
    assert client.get("/api/forms/n-400/screening").json()["questions"][0]["id"] == "1"
    assert "items" in client.post("/api/forms/n-400/evidence", json={**body, "documents": []}).json()
    assert client.post("/api/forms/n-400/plan", json={**body, "trip": None}).json()["ready"] is False
    assert "message" in client.post("/api/forms/n-400/follow-up", json={**body, "documents": [], "to_confirm": []}).json()
    crossing = {"date": "2024-01-05", "type": "arrival"}
    assert client.post("/api/forms/n-400/analyze", json={**body, "crossings": [crossing]}).json()["travel"]["from"] == "2024-01-05"
    assert client.post("/api/translate", json={"text": "hi", "language": "Klingon"}).status_code == 400


def test_cut_off_translation_is_an_error_and_thinking_is_removed(monkeypatch):
    from types import SimpleNamespace

    from app import extract

    replies = iter([("Hola", "length"), ("<think>hmm</think>\nHola", "stop")])

    class Client:
        async def chat(self, **kwargs):
            content, reason = next(replies)
            return SimpleNamespace(message=SimpleNamespace(content=content), done_reason=reason)

    async def available(client):
        return None

    monkeypatch.setattr(extract, "make_client", Client)
    monkeypatch.setattr(extract, "check_model", available)
    client = TestClient(main.app)
    body = {"text": "Hello", "language": "Spanish"}
    assert client.post("/api/translate", json=body).status_code == 502
    assert client.post("/api/translate", json=body).json()["text"] == "Hola"


def _fake_model(monkeypatch, content):
    import json as _json
    from types import SimpleNamespace

    from app import extract

    class Client:
        async def chat(self, **kwargs):
            return SimpleNamespace(message=SimpleNamespace(content=_json.dumps(content)), done_reason="stop")

    return extract, Client()


MODEL_ANSWER = {"document_type": "other", "summary": "x", "uncertain_fields": [], "observations": [],
                "profile": {"name": {}, "date_of_birth": "1985-04-03"}}


def test_a_model_swap_is_corrected_from_a_text_document(monkeypatch):
    import asyncio
    extract, client = _fake_model(monkeypatch, MODEL_ANSWER)
    r = asyncio.run(extract.extract_document(client, Upload("a.txt", "text/plain", b"Date of birth: 04 MAR 1985")))
    assert r.profile.date_of_birth == "1985-03-04"
    assert any("day and month corrected" in o for o in r.observations)


def test_a_model_swap_is_corrected_from_a_photo_through_ocr(monkeypatch):
    import asyncio

    from app.quick import tesseract_path
    if not tesseract_path():
        pytest.skip("Tesseract is not installed")
    doc = pymupdf.open()
    page = doc.new_page(width=620, height=300)
    page.insert_text((30, 90), "Date of Birth: 04 MAR 1985", fontsize=16)
    png = page.get_pixmap(dpi=150).tobytes("png")
    extract, client = _fake_model(monkeypatch, MODEL_ANSWER)
    r = asyncio.run(extract.extract_document(client, Upload("card.png", "image/png", png)))
    assert r.profile.date_of_birth == "1985-03-04"


def test_a_correct_model_date_is_kept_and_a_missing_ocr_cannot_break_extraction(monkeypatch):
    import asyncio
    extract, client = _fake_model(monkeypatch, MODEL_ANSWER)
    keep = asyncio.run(extract.extract_document(client, Upload("a.txt", "text/plain", b"Born 3 April 1985")))
    assert keep.profile.date_of_birth == "1985-04-03" and not keep.observations
    monkeypatch.setattr("app.quick.tesseract_path", lambda: None)
    doc = pymupdf.open()
    png = doc.new_page(width=200, height=100).get_pixmap().tobytes("png")
    r = asyncio.run(extract.extract_document(client, Upload("blank.png", "image/png", png)))
    assert r.profile.date_of_birth == "1985-04-03"


def test_the_page_is_never_served_stale():
    if not main.FRONTEND_DIST.exists():
        pytest.skip("frontend is not built")
    assert TestClient(main.app).get("/").headers["cache-control"] == "no-cache"


def test_a_model_swap_of_a_numeric_date_on_a_green_card_is_corrected(monkeypatch):
    import asyncio
    answer = {"document_type": "green_card", "summary": "x", "uncertain_fields": [], "observations": [],
              "profile": {"name": {}, "date_became_permanent_resident": "2016-08-11"}}
    extract, client = _fake_model(monkeypatch, answer)
    r = asyncio.run(extract.extract_document(client, Upload("c.txt", "text/plain", b"Resident Since: 11/08/16")))
    assert r.profile.date_became_permanent_resident == "2016-11-08"
    answer["document_type"] = "passport"
    extract, client = _fake_model(monkeypatch, answer)
    r = asyncio.run(extract.extract_document(client, Upload("c.txt", "text/plain", b"Issued: 11/08/16")))
    assert r.profile.date_became_permanent_resident == "2016-08-11"


def test_a_document_lists_what_it_said_with_explicit_labels():
    from app.document_fields import document_fields
    from app.schema import DocumentExtraction, DocumentType

    p = sample_profile()
    p.date_of_birth = "04/03/1985"
    p.height_inches = 0
    ext = DocumentExtraction(document_type=DocumentType.GREEN_CARD, summary="", profile=p, uncertain_fields=[], observations=[])
    fields = {f["label"]: f["value"] for f in document_fields(ext)}
    assert fields["First name"] == "Elena" and fields["Last name"] == "Rivera" and fields["Middle name"] == "Sofia"
    assert fields["Date of birth"] == "April 3, 1985"  # normalized, month in words
    assert fields["Other name 1"] == "Elena Morales"
    assert fields["Current address"] == "1200 Barton Springs Rd, APT 4B, Austin, TX 78704, United States"
    assert fields["Spouse's first name"] == "Daniel" and fields["Spouse is a U.S. citizen"] == "Yes"
    assert fields["Height"] == "5 ft 0 in" and fields["Marital status"] == "married"
    assert fields["Trip 1"] == "December 20, 2023 to January 5, 2024, Mexico"
    assert fields["Job or school 1"].startswith("Acme Health, Registered Nurse") and fields["Job or school 1"].endswith("to present")
    assert "date_of_birth" not in fields and "name.given_name" not in fields


def test_a_document_only_lists_what_it_stated():
    from app.document_fields import document_fields
    from app.schema import DocumentExtraction, DocumentType, Name

    p = empty_profile()
    p.name = Name(family_name="Rivera", given_name=None, middle_name=None)
    ext = DocumentExtraction(document_type=DocumentType.OTHER, summary="", profile=p, uncertain_fields=[], observations=[])
    assert document_fields(ext) == [{"label": "Last name", "value": "Rivera"}]
    p.name = Name(family_name=None, given_name=None, middle_name=None)
    assert document_fields(ext) == []


def test_routes_return_labeled_fields_for_a_document():
    f = OUT / "drivers_license_back.png"
    r = TestClient(main.app).post("/api/extract/quick", files={"file": (f.name, f.read_bytes(), "image/png")}).json()
    labels = {x["label"] for x in r["document"]["fields"]}
    assert {"First name", "Last name", "Date of birth", "Current address"} <= labels

