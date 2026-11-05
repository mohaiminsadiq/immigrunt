"""What one document said, as labeled values for the reviewer: "First name: Elena".

This is that document's own reading, in canonical form, before it is merged with the others. It can
differ from the form, and that difference is what a reviewer needs to be able to see.
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Any

from .normalize import canonicalize
from .schema import Address, DocumentExtraction, Name


def _date(value: str | None) -> str | None:
    """Month in words, so day and month can't be misread. Text that isn't a date stays as it is."""
    try:
        d = date.fromisoformat(value or "")
    except ValueError:
        return value or None
    return f"{d:%B} {d.day}, {d.year}"


def _text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, Enum):
        return str(value.value).replace("_", " ")
    return str(value)


def _address(a: Address | None) -> str | None:
    if not a:
        return None
    unit = " ".join(_text(x) for x in (a.unit_type, a.unit_number) if x)
    region = " ".join(x for x in (a.state, a.zip_code or a.postal_code) if x)
    parts = (a.in_care_of and f"c/o {a.in_care_of}", a.street, unit, a.city, a.province, region, a.country)
    return ", ".join(p for p in parts if p) or None


def _full_name(n: Name | None) -> str | None:
    if not n:
        return None
    return " ".join(p for p in (n.given_name, n.middle_name, n.family_name) if p) or None


def _span(start: str | None, end: str | None, current: str = "present") -> str | None:
    if not start and not end:
        return None
    return f"{_date(start) or 'unknown'} to {_date(end) or current}"


def _joined(*parts: str | None) -> str | None:
    return ", ".join(p for p in parts if p) or None


def document_fields(extraction: DocumentExtraction) -> list[dict]:
    """Labeled values, in form order, leaving out whatever this document didn't state."""
    p = canonicalize(extraction).profile
    height = f"{p.height_feet} ft {p.height_inches or 0} in" if p.height_feet is not None else None
    rows: list[tuple[str, str | None]] = [
        ("First name", p.name.given_name),
        ("Middle name", p.name.middle_name),
        ("Last name", p.name.family_name),
    ]
    rows += [(f"Other name {i}", _full_name(n)) for i, n in enumerate(p.other_names, 1)]
    rows += [
        ("A-Number", p.a_number),
        ("USCIS account number", p.uscis_online_account_number),
        ("Social Security number", p.ssn),
        ("Date of birth", _date(p.date_of_birth)),
        ("Sex", _text(p.sex)),
        ("City of birth", p.city_of_birth),
        ("Country of birth", p.country_of_birth),
        ("Country of citizenship", p.country_of_citizenship),
        ("Resident since", _date(p.date_became_permanent_resident)),
        ("Passport number", p.passport_number),
        ("Passport expires", _date(p.passport_expiration)),
        ("Daytime phone", p.daytime_phone),
        ("Mobile phone", p.mobile_phone),
        ("Email", p.email),
        ("Current address", _address(p.physical_address)),
        ("Living there since", _date(p.physical_address_since)),
        ("Mailing address", _address(p.mailing_address)),
    ]
    rows += [(f"Previous address {i}", _joined(_address(a.address), _span(a.date_from, a.date_to)))
             for i, a in enumerate(p.previous_addresses, 1)]
    rows += [
        ("Hispanic or Latino", _text(p.hispanic_or_latino)),
        ("Race", ", ".join(_text(r) for r in p.races) or None),
        ("Height", height),
        ("Weight", f"{p.weight_lbs} lbs" if p.weight_lbs is not None else None),
        ("Eye color", _text(p.eye_color)),
        ("Hair color", _text(p.hair_color)),
        ("Marital status", _text(p.marital_status)),
        ("Times married", _text(p.times_married)),
    ]
    if s := p.spouse:
        rows += [
            ("Spouse's first name", s.name.given_name),
            ("Spouse's middle name", s.name.middle_name),
            ("Spouse's last name", s.name.family_name),
            ("Spouse's date of birth", _date(s.date_of_birth)),
            ("Date of marriage", _date(s.date_of_marriage)),
            ("Spouse's A-Number", s.a_number),
            ("Spouse's times married", _text(s.times_married)),
            ("Spouse's employer", s.employer),
            ("Spouse is a U.S. citizen", _text(s.is_us_citizen)),
            ("Spouse a citizen by birth", _text(s.citizen_by_birth)),
            ("Spouse became a citizen", _date(s.date_became_citizen)),
        ]
    rows += [(f"Child {i}", _joined(c.full_name, c.date_of_birth and f"born {_date(c.date_of_birth)}", c.relationship, c.residence))
             for i, c in enumerate(p.children, 1)]
    rows += [(f"Job or school {i}", _joined(
        j.employer_or_school, j.occupation_or_field_of_study, j.city, j.state_or_province, j.zip_or_postal_code, j.country,
        _span(j.date_from, j.date_to))) for i, j in enumerate(p.employment, 1)]
    rows += [(f"Trip {i}", _joined(_span(t.date_left_us, t.date_returned_us, "unknown"), t.countries))
             for i, t in enumerate(p.trips_outside_us, 1)]
    return [{"label": label, "value": value} for label, value in rows if value not in (None, "")]
