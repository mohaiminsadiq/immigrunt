from datetime import date

import pytest

from app.consolidate import consolidate, empty_profile
from app.normalize import (
    canonical_address, canonical_country, canonical_date, canonical_state, canonicalize, dates_month_first,
    fix_swapped_dates, fix_swapped_name,
)
from app.schema import Address, DocumentExtraction, DocumentType as D, Name, Profile, Trip

from .fixtures import sample_profile


def ext(doc_type, machine_read=False, **fields):
    data = empty_profile().model_dump()
    data.update(fields)
    return DocumentExtraction(document_type=doc_type, summary="", profile=Profile.model_validate(data),
                              uncertain_fields=[], observations=[], machine_read=machine_read)


def name(family, given, middle=None):
    return {"family_name": family, "given_name": given, "middle_name": middle}


def address(**fields):
    return {**dict.fromkeys(Address.model_fields), **fields}


def merged_name(out):
    n = out["profile"].name
    return n.family_name, n.given_name, n.middle_name


def conflict_paths(out):
    return [c["path"] for c in out["conflicts"]]


# --- names: extraction differences are not conflicts ------------------------------

def test_swapped_name_is_outvoted_and_not_a_conflict():
    out = consolidate([
        ("stub.pdf", ext(D.PAY_STUB_OR_W2, name=name("Rivera", "Elena"))),
        ("lease.jpg", ext(D.LEASE_OR_UTILITY, name=name("Elena", "Rivera"))),  # the model swapped them
        ("letter.pdf", ext(D.EMPLOYMENT_LETTER, name=name("Rivera", "Elena"))),
    ])
    assert merged_name(out) == ("Rivera", "Elena", None)
    assert conflict_paths(out) == []


def test_machine_read_id_settles_a_swap_on_its_own():
    out = consolidate([
        ("a.pdf", ext(D.PAY_STUB_OR_W2, name=name("Elena", "Rivera"))),
        ("b.pdf", ext(D.LEASE_OR_UTILITY, name=name("Elena", "Rivera"))),
        ("p.png (MRZ)", ext(D.PASSPORT, machine_read=True, name=name("Rivera", "Elena"))),
    ])
    assert merged_name(out) == ("Rivera", "Elena", None) and conflict_paths(out) == []


def test_different_splits_of_the_same_name_merge():
    # The exact readings the 4B model gave for one person.
    out = consolidate([
        ("letter.pdf", ext(D.EMPLOYMENT_LETTER, name=name("Rivera", "Elena"))),
        ("intake.docx", ext(D.QUESTIONNAIRE, name=name("Rivera", "Elena Sofia"))),
        ("lease.jpg", ext(D.LEASE_OR_UTILITY, name=name("Rivera", "Elena"))),
        ("stub.pdf", ext(D.PAY_STUB_OR_W2, name=name("Rivera", "Elena S."))),
    ])
    assert conflict_paths(out) == []
    assert out["profile"].name.family_name == "Rivera"
    assert out["profile"].name.given_name.startswith("Elena")
    assert "S." not in (out["profile"].name.given_name or "") + (out["profile"].name.middle_name or "")


def test_explicit_middle_name_wins_over_a_given_name_with_two_words():
    out = consolidate([
        ("mrz", ext(D.PASSPORT, machine_read=True, name=name("Rivera", "Elena", "Sofia"))),
        ("intake.docx", ext(D.QUESTIONNAIRE, name=name("Rivera", "Elena Sofia"))),
    ])
    assert merged_name(out) == ("Rivera", "Elena", "Sofia") and conflict_paths(out) == []


def test_case_accents_and_hyphens_are_the_same_name():
    out = consolidate([
        ("gc.jpg", ext(D.GREEN_CARD, name=name("Rivera-Gomez", "José"))),
        ("stub.pdf", ext(D.PAY_STUB_OR_W2, name=name("RIVERA GOMEZ", "JOSE"))),
    ])
    assert merged_name(out) == ("Rivera-Gomez", "José", None) and conflict_paths(out) == []


def test_shorter_surname_uses_the_fuller_name_and_keeps_the_variant_visible():
    out = consolidate([
        ("mrz", ext(D.PASSPORT, machine_read=True, name=name("Rivera Gomez", "Elena"))),
        ("stub.pdf", ext(D.PAY_STUB_OR_W2, name=name("Rivera", "Elena"))),
    ])
    assert out["profile"].name.family_name == "Rivera Gomez" and conflict_paths(out) == []
    assert {"Rivera Gomez", "Rivera"} == {s["value"] for s in out["provenance"]["name.family_name"]}


def test_a_genuinely_different_name_is_still_a_conflict():
    out = consolidate([
        ("gc.jpg", ext(D.GREEN_CARD, name=name("Rivera", "Elena"))),
        ("old_lease.pdf", ext(D.LEASE_OR_UTILITY, name=name("Morales", "Elena"))),
    ])
    assert out["profile"].name.family_name == "Rivera"
    assert conflict_paths(out) == ["name.family_name"]


def test_someone_else_on_the_document_is_still_a_conflict():
    out = consolidate([
        ("gc.jpg", ext(D.GREEN_CARD, name=name("Rivera", "Elena"))),
        ("lease.pdf", ext(D.LEASE_OR_UTILITY, name=name("Rivera", "Daniel"))),
    ])
    assert conflict_paths(out) == ["name.given_name"]


def test_the_applicants_name_hint_breaks_a_tie():
    docs = [("scan.pdf", ext(D.LEASE_OR_UTILITY, name=name("Elena", "Rivera")))]
    assert merged_name(consolidate(docs, "Elena Rivera")) == ("Rivera", "Elena", None)
    assert merged_name(consolidate(docs)) == ("Elena", "Rivera", None)  # nothing else to go on


def test_spouse_name_is_reconciled_too():
    spouse = {**empty_profile().model_dump()["spouse"]} if empty_profile().spouse else {}
    base = dict(date_of_birth=None, date_of_marriage=None, a_number=None, times_married=None, employer=None,
                is_us_citizen=None, citizen_by_birth=None, date_became_citizen=None, **spouse)
    out = consolidate([
        ("cert.pdf", ext(D.MARRIAGE_CERTIFICATE, spouse={**base, "name": name("Rivera", "Daniel")})),
        ("intake.docx", ext(D.QUESTIONNAIRE, spouse={**base, "name": name("Daniel", "Rivera")})),
    ])
    assert out["profile"].spouse.name.family_name == "Rivera" and conflict_paths(out) == []


def test_variants_of_the_current_name_are_not_other_names():
    out = consolidate([
        ("gc.jpg", ext(D.GREEN_CARD, name=name("Rivera", "Elena", "Sofia"),
                       other_names=[name("Rivera", "Elena S."), name("Morales", "Elena")])),
    ])
    assert [n.family_name for n in out["profile"].other_names] == ["Morales"]


def test_name_written_in_one_field():
    out = consolidate([("a.pdf", ext(D.PAY_STUB_OR_W2, name=name("RIVERA, ELENA", None)))])
    assert merged_name(out) == ("Rivera", "Elena", None)


# --- other fields -------------------------------------------------------------------

@pytest.mark.parametrize("a,b", [
    ("1988-04-12", "04/12/1988"), ("1988-04-12", "April 12, 1988"), ("1988-04-12", "12 Apr 1988"), ("1988-04-30", "30/04/1988"),
])
def test_date_formats_are_not_conflicts(a, b):
    out = consolidate([("gc", ext(D.GREEN_CARD, date_of_birth=a)), ("x", ext(D.RESUME, date_of_birth=b))])
    assert conflict_paths(out) == [] and out["profile"].date_of_birth == a


def test_a_day_month_order_that_could_go_either_way_is_flagged():
    assert canonical_date("04/05/1988") == ("1988-04-05", True)
    assert canonical_date("not a date") == ("not a date", False)
    out = consolidate([("x", ext(D.RESUME, date_of_birth="04/05/1988"))])
    assert out["profile"].date_of_birth == "1988-04-05"


@pytest.mark.parametrize("text,expected", [
    ("MEX", "Mexico"), ("mexico", "Mexico"), ("Mexican", "Mexico"), ("USA", "United States"), ("U.S.", "United States"),
    ("Viet Nam", "Vietnam"), ("VNM", "Vietnam"), ("Russian Federation", "Russia"), ("KOR", "South Korea"),
    ("Iran, Islamic Republic of", "Iran"), ("Atlantis", "Atlantis"),
])
def test_countries(text, expected):
    assert canonical_country(text) == expected


def test_state_names():
    assert canonical_state("Texas") == "TX" and canonical_state("TEXAS") == "TX" and canonical_state("tx") == "TX"


def test_identifier_and_contact_formats_are_not_conflicts():
    out = consolidate([
        ("gc", ext(D.GREEN_CARD, a_number="A12345678", ssn="123456789", daytime_phone="+1 512 555 0142",
                   email="E@Example.com", country_of_citizenship="MEX")),
        ("x", ext(D.QUESTIONNAIRE, a_number="012-345-678", ssn="123-45-6789", daytime_phone="(512) 555-0142",
                  email="e@example.com", country_of_citizenship="Mexican")),
    ])
    assert conflict_paths(out) == []
    assert out["profile"].a_number == "012345678" and out["profile"].daytime_phone == "(512) 555-0142"


def test_street_forms_and_units_are_the_same_address():
    a = canonical_address(Address(**address(street="1200 BARTON SPRINGS ROAD, APT 4B", city="AUSTIN", state="Texas",
                                            zip_code="78704-1234")))
    assert (a.street, a.unit_type.value, a.unit_number, a.city, a.state, a.zip_code, a.country) == (
        "1200 Barton Springs Rd", "APT", "4B", "Austin", "TX", "78704", "United States")
    assert canonical_address(Address(**address(street="10 North Main Street"))).street == "10 N Main St"
    assert canonical_address(Address(**address(street="10 North Street"))).street == "10 North St"


def test_partial_addresses_merge_instead_of_conflicting():
    out = consolidate([
        ("q", ext(D.QUESTIONNAIRE, physical_address=address(street="1200 Barton Springs Rd", unit_type="APT",
                                                            unit_number="4B", city="Austin", state="TX", zip_code="78704"))),
        ("stub", ext(D.PAY_STUB_OR_W2, physical_address=address(street="1200 Barton Springs Road", city="Austin",
                                                                state="Texas", country="USA"))),
    ])
    assert conflict_paths(out) == []
    a = out["profile"].physical_address
    assert (a.unit_number, a.zip_code, a.country) == ("4B", "78704", "United States")


def test_a_different_address_is_still_a_conflict():
    out = consolidate([
        ("q", ext(D.QUESTIONNAIRE, physical_address=address(street="1200 Barton Springs Rd", city="Austin", state="TX"))),
        ("stub", ext(D.PAY_STUB_OR_W2, physical_address=address(street="88 Elm St", city="Houston", state="TX"))),
    ])
    assert conflict_paths(out) == ["physical_address"]


def test_real_disagreements_still_conflict():
    out = consolidate([("gc", ext(D.GREEN_CARD, date_of_birth="1988-04-12")),
                       ("x", ext(D.RESUME, date_of_birth="1988-04-21"))])
    assert conflict_paths(out) == ["date_of_birth"]


def test_employer_legal_suffix_does_not_duplicate_a_job():
    job = dict.fromkeys(("city", "state_or_province", "zip_or_postal_code", "country", "date_to",
                         "occupation_or_field_of_study"))
    out = consolidate([
        ("a", ext(D.PAY_STUB_OR_W2, employment=[{**job, "employer_or_school": "ACME HEALTH LLC", "date_from": "2020-01-01"}])),
        ("b", ext(D.RESUME, employment=[{**job, "employer_or_school": "Acme Health", "date_from": "01/01/2020"}])),
    ])
    assert len(out["profile"].employment) == 1


def test_reconciling_does_not_change_the_input():
    e = ext(D.PAY_STUB_OR_W2, name=name("RIVERA", "ELENA"), date_of_birth="04/12/1988")
    consolidate([("a", e)])
    assert e.profile.name.family_name == "RIVERA" and e.profile.date_of_birth == "04/12/1988"


# --- swaps the document's own text settles -------------------------------------------

@pytest.mark.parametrize("text", [
    "Last Name: Rivera\nFirst Name: Elena", "Family name  Rivera", "Given Name: Elena",
    "Surname: RIVERA", "Apellidos: Rivera", "Employee: Rivera, Elena",
])
def test_labels_in_the_text_correct_a_swap(text):
    p = ext(D.QUESTIONNAIRE, name=name("Elena", "Rivera")).profile
    assert fix_swapped_name(p, text) and (p.name.family_name, p.name.given_name) == ("Rivera", "Elena")


@pytest.mark.parametrize("text", ["Last Name: Rivera", "Elena Rivera lives here", "", "Rivera, Elena"])
def test_a_correct_name_is_left_alone(text):
    p = ext(D.QUESTIONNAIRE, name=name("Rivera", "Elena")).profile
    assert not fix_swapped_name(p, text) and p.name.family_name == "Rivera"


def test_name_model_round_trip():
    assert Name(family_name="A", given_name="B", middle_name=None).family_name == "A"


def _reconciled(*names):
    from app.normalize import Reading, reconcile_names
    from app.schema import DocumentType, Name

    readings = [Reading(f"d{i}", DocumentType.OTHER, False, Name(family_name=f, given_name=g, middle_name=m))
                for i, (f, g, m) in enumerate(names)]
    name = reconcile_names(readings)[0]
    return name.family_name, name.given_name, name.middle_name


def test_one_middle_name_written_twice_in_a_document_is_not_doubled():
    for names in (
        [("Rivera", "Elena Sofia", "Sofia")],
        [("Rivera", "Elena", "Sofia Sofia")],
        [("Rivera", "Elena S.", "Sofia")],
        [("Rivera", "Elena", "S."), ("Rivera", "Elena S.", None), ("Rivera", "Elena Sofia", "Sofia")],
        [("Rivera", "Elena S.", "Sofia"), ("Rivera", "Elena", "Sofia")],
    ):
        assert _reconciled(*names) == ("Rivera", "Elena", "Sofia"), names


def test_real_repeated_names_and_initials_survive():
    assert _reconciled(("Garcia Garcia", "Ana", None)) == ("Garcia Garcia", "Ana", None)
    assert _reconciled(("Smith", "John", "J.")) == ("Smith", "John", "J.")
    assert _reconciled(("Smith", "John J.", None)) == ("Smith", "John", "J.")
    assert _reconciled(("Thomas", "Thomas", None)) == ("Thomas", "Thomas", None)
    assert _reconciled(("Lopez", "Maria Maria", None)) == ("Lopez", "Maria Maria", None)
    assert _reconciled(("Nguyen", "An", "Thi Hoa")) == ("Nguyen", "An", "Thi Hoa")
    assert _reconciled(("Rivera", "Elena", "S. Sofia")) == ("Rivera", "Elena", "S. Sofia")  # may be two middle names


def test_sources_still_line_up_after_removing_a_repeat():
    from app.normalize import Reading, reconcile_names
    from app.schema import DocumentType, Name

    readings = [Reading("a", DocumentType.OTHER, False, Name(family_name="Rivera", given_name="Elena S.", middle_name="Sofia")),
                Reading("b", DocumentType.OTHER, False, Name(family_name="Rivera", given_name="Elena", middle_name="Sofia"))]
    _, covered, per_field = reconcile_names(readings)
    assert covered == {0, 1}
    assert [e["filename"] for e in per_field["middle_name"]] == ["a", "b"]
    assert all(e["value"] == "Sofia" for e in per_field["middle_name"])


@pytest.mark.parametrize("text", [
    "3 April 1988", "03 April 1988", "3rd April 1988", "April 3, 1988", "April 3rd, 1988", "Apr 3 1988", "APR 03 1988",
    "03 APR 1988", "03APR1988", "03-APR-1988", "03/APR/1988", "3 de abril de 1988", "03 ABR 1988", "03 AVR/APR 1988",
    "03 APR/ABR 1988", "1988 April 3", "1988-Apr-03", "03 APR 88", "3 April, 1988", "Apr. 3, 1988", "3 avril 1988",
])
def test_month_in_words_can_never_swap(text):
    assert canonical_date(text) == ("1988-04-03", False)


def test_more_word_date_forms_and_things_that_are_not_dates():
    assert canonical_date("3 Sept 1988")[0] == "1988-09-03"
    assert canonical_date("Sept 3, 1988")[0] == "1988-09-03"
    assert canonical_date("12 décembre 2001")[0] == "2001-12-12"
    assert canonical_date("31 April 1988") == ("31 April 1988", False)  # no such day
    assert canonical_date("3 Banana 1988") == ("3 Banana 1988", False)
    assert canonical_date("April 1988") == ("April 1988", False)
    assert canonical_date("04/03/1988") == ("1988-04-03", True)  # numbers alone stay flagged


def _with_dates(**fields):
    p = empty_profile()
    for k, v in fields.items():
        setattr(p, k, v)
    return p


def test_swapped_dates_are_corrected_from_the_document():
    p = _with_dates(date_of_birth="1988-03-04", date_became_permanent_resident="2019-06-07")
    assert fix_swapped_dates(p, "Date of birth: 3 April 1988. Resident since 07 JUN 2019.") == ["date_of_birth"]
    assert p.date_of_birth == "1988-04-03" and p.date_became_permanent_resident == "2019-06-07"


def test_swap_written_with_slashes_and_in_nested_fields():
    p = sample_profile()
    p.date_of_birth = "03/04/1988"
    p.spouse.date_of_marriage = "2018-05-10"
    p.trips_outside_us = [Trip(date_left_us="2024-09-01", date_returned_us=None, countries=None)]
    p.previous_addresses[0].date_from = "2019-03-06"
    text = "born 3 April 1988, married October 5, 2018, left 9 January 2024, moved 3 June 2019"
    changed = fix_swapped_dates(p, text)
    assert p.date_of_birth == "1988-04-03" and p.spouse.date_of_marriage == "2018-10-05"
    assert p.trips_outside_us[0].date_left_us == "2024-01-09" and p.previous_addresses[0].date_from == "2019-06-03"
    assert set(changed) == {"date_of_birth", "spouse.date_of_marriage", "trips_outside_us.0.date_left_us",
                            "previous_addresses.0.date_from"}


def test_dates_are_left_alone_when_the_document_supports_them_or_says_nothing():
    both = _with_dates(date_of_birth="1988-03-04")
    assert fix_swapped_dates(both, "3 April 1988 and also 4 March 1988") == [] and both.date_of_birth == "1988-03-04"
    silent = _with_dates(date_of_birth="1988-03-04")
    assert fix_swapped_dates(silent, "Date of birth: 04/03/1988") == [] and silent.date_of_birth == "1988-03-04"
    unrelated = _with_dates(date_of_birth="1988-03-04")
    assert fix_swapped_dates(unrelated, "Issued 9 May 2020") == [] and unrelated.date_of_birth == "1988-03-04"
    same = _with_dates(date_of_birth="1988-04-04")
    assert fix_swapped_dates(same, "4 April 1988") == []
    not_swappable = _with_dates(date_of_birth="1988-04-13")
    assert fix_swapped_dates(not_swappable, "13 April 1988") == []


def test_numeric_dates_correct_a_swap_only_on_month_first_documents():
    card = "Date of Birth 03 APR 1985  Resident Since: 11/08/16  Card Expires: 11/08/26"
    p = _with_dates(date_of_birth="1985-04-03", date_became_permanent_resident="2016-08-11")
    assert fix_swapped_dates(p, card, month_first=True) == ["date_became_permanent_resident"]
    assert p.date_became_permanent_resident == "2016-11-08" and p.date_of_birth == "1985-04-03"

    foreign = _with_dates(date_became_permanent_resident="2016-08-11")
    assert fix_swapped_dates(foreign, card) == []  # a passport's numbers may really be day first
    assert foreign.date_became_permanent_resident == "2016-08-11"


def test_month_first_dates_are_read_in_every_common_form():
    assert dates_month_first("04/03/1985 11-08-2016 11/08/16 12.25.2020") == {
        date(1985, 4, 3), date(2016, 11, 8), date(2020, 12, 25)}
    assert dates_month_first("13/40/2020 4/3 2020 1/2/3/2020 04/03-1985") == set()


def test_month_first_card_is_not_flagged_as_ambiguous_but_a_passport_is():
    card = ext(D.GREEN_CARD, date_became_permanent_resident="11/08/16")
    merged = consolidate([("card.png", card)])
    assert merged["profile"].date_became_permanent_resident == "2016-11-08"
    assert "date_became_permanent_resident" not in canonicalize(card).uncertain_fields
    passport = ext(D.PASSPORT, date_of_birth="04/03/1985")
    assert "date_of_birth" in canonicalize(passport).uncertain_fields

