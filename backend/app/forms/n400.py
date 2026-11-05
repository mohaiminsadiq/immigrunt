"""Form N-400 (Edition 01/20/25): profile -> PDF field values, plus validation.

Field names were verified visually against the PDF (the embedded tooltips and
names are unreliable: e.g. the children table uses `P7_EmployerName*`, and the
"P4_Line1_*" block is the *physical* address, not mailing). Checkboxes are
addressed by their on-state value rather than widget index wherever the value
is unique within the group.

Part 9 (Additional Information / good moral character) is intentionally NOT
filled: those are sworn yes/no answers the applicant must give personally.
"""

from __future__ import annotations

import re
from datetime import date
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ..schema import Name, Profile, Race

FORM_ID = "n-400"
EDITION = "01/20/25"


class Eligibility(str, Enum):
    GENERAL = "A"  # LPR 5 years
    SPOUSE_OF_CITIZEN = "B"  # LPR 3 years, married to and living with USC
    VAWA = "C"
    SPOUSE_QUALIFIED_EMPLOYMENT = "D"
    MILITARY_HOSTILITIES = "E"
    MILITARY_ONE_YEAR = "F"
    OTHER = "G"


class N400Answers(BaseModel):
    """Form-specific choices that come from the applicant, not from documents."""

    model_config = ConfigDict(extra="forbid")

    eligibility: Eligibility | None = None
    eligibility_other_explanation: str | None = None
    parent_us_citizen_before_18: bool | None = None
    disability_exception: bool | None = None
    request_ssa_card: bool | None = None
    ssa_consent: bool | None = None
    legal_name_change: Name | None = None
    planned_filing_date: str | None = None  # for analysis only: when the form will be filed (default today)
    # Part 9 screening, by n400_screening item id. For attorney review only: never written to the PDF.
    screening: dict[str, Literal["yes", "no", "discuss"]] = {}


# --- PDF field helpers -------------------------------------------------------

# A "check" value targets the checkbox in group `base` whose on-state is `state`
# (or, for groups with duplicate states, the explicit widget index).
Check = tuple[str, str]  # (group base name, on-state or "#<index>")


def _date(iso: str | None) -> str | None:
    if not iso:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", iso.strip())
    return f"{m[2]}/{m[3]}/{m[1]}" if m else iso


def _digits(s: str | None) -> str | None:
    if not s:
        return None
    d = re.sub(r"\D", "", s)
    return d or None


def _table_country(c: str | None) -> str | None:
    """Table cells are narrow; abbreviate the common case."""
    if c and re.sub(r"[\W_]", "", c).casefold() in {"unitedstates", "unitedstatesofamerica", "us", "usa"}:
        return "USA"
    return c


def _yn(b: bool | None) -> str | None:
    return None if b is None else ("Y" if b else "N")


def _age_on(dob: str | None, today: date) -> int | None:
    try:
        d = date.fromisoformat(dob) if dob else None
    except ValueError:
        return None
    if not d:
        return None
    return today.year - d.year - ((today.month, today.day) < (d.month, d.day))


EYE = {"black": "BLK", "blue": "BLU", "brown": "BRO", "gray": "GRY", "green": "GRN", "hazel": "HAZ",
       "maroon": "MAR", "pink": "PNK", "unknown": "XXX"}
HAIR = {"bald": "BAL", "black": "BLK", "blond": "BLN", "brown": "BRO", "gray": "GRY", "red": "RED",
        "sandy": "SDY", "white": "WHI", "unknown": "XXX"}
MARITAL = {"single": "S", "married": "M", "divorced": "D", "widowed": "W", "separated": "E", "annulled": "A"}
RACE_INDEX = {Race.AMERICAN_INDIAN: 0, Race.ASIAN: 1, Race.BLACK: 2, Race.PACIFIC_ISLANDER: 3, Race.WHITE: 4}

S = "#subform"  # field-name prefix inside form1[0]


def build_fields(profile: Profile, answers: N400Answers, today: date | None = None) -> tuple[dict[str, str], list[Check]]:
    """Return (text/choice values keyed by field name, checkboxes to tick).

    Field names are relative to `form1[0].`. Values for every page's A-Number
    box are included.
    """
    today = today or date.today()
    text: dict[str, str | None] = {}
    checks: list[Check] = []
    overflow: list[tuple[str, str, str, str]] = []  # (page, part, item, text)

    def check(base: str, state: str | None):
        if state:
            checks.append((base, state))

    p = profile

    # A-Number appears in the header of most pages ("*" = every field with this name).
    text["*Line1_AlienNumber"] = _digits(p.a_number)

    # Part 1: eligibility
    if answers.eligibility:
        check(f"{S}[0].Part1_Eligibility", answers.eligibility.value)
    text[f"{S}[0].Part1Line5_OtherExplain[0]"] = answers.eligibility_other_explanation

    # Part 2: about you
    for suffix in ("[0]", "[1]"):  # [1] is the read-only copy on page 13
        sub = 0 if suffix == "[0]" else 12
        text[f"{S}[{sub}].P2_Line1_FamilyName{suffix}"] = p.name.family_name
        text[f"{S}[{sub}].P2_Line1_GivenName{suffix}"] = p.name.given_name
        text[f"{S}[{sub}].P2_Line1_MiddleName{suffix}"] = p.name.middle_name

    for i, other in enumerate(p.other_names[:2], start=1):
        text[f"{S}[0].Line2_FamilyName{i}[0]"] = other.family_name
        text[f"{S}[0].Line3_GivenName{i}[0]"] = other.given_name
        text[f"{S}[0].Line3_MiddleName{i}[0]"] = other.middle_name
    if len(p.other_names) > 2:
        overflow.append(("1", "2", "2", "Other names used: " + "; ".join(
            " ".join(filter(None, [n.given_name, n.middle_name, n.family_name])) for n in p.other_names[2:])))

    if answers.legal_name_change and any(answers.legal_name_change.model_dump().values()):
        check(f"{S}[1].P2_Line34_NameChange", "Y")
        text[f"{S}[1].Part2Line3_FamilyName[0]"] = answers.legal_name_change.family_name
        text[f"{S}[1].Part2Line4a_GivenName[0]"] = answers.legal_name_change.given_name
        text[f"{S}[1].Part2Line4a_MiddleName[0]"] = answers.legal_name_change.middle_name
    elif answers.legal_name_change is not None:
        check(f"{S}[1].P2_Line34_NameChange", "N")

    text[f"{S}[1].P2_Line6_USCISELISAcctNumber[0]"] = _digits(p.uscis_online_account_number)
    check(f"{S}[1].P2_Line7_Gender", p.sex.value if p.sex else None)
    text[f"{S}[1].P2_Line8_DateOfBirth[0]"] = _date(p.date_of_birth)
    text[f"{S}[1].P2_Line9_DateBecamePermanentResident[0]"] = _date(p.date_became_permanent_resident)
    text[f"{S}[1].P2_Line10_CountryOfBirth[0]"] = p.country_of_birth
    text[f"{S}[1].P2_Line11_CountryOfNationality[0]"] = p.country_of_citizenship
    check(f"{S}[1].P2_Line10_claimdisability", _yn(answers.parent_us_citizen_before_18))  # item 10
    check(f"{S}[1].P2_Line11_claimdisability", _yn(answers.disability_exception))  # item 11
    check(f"{S}[1].Line12a_Checkbox", _yn(answers.request_ssa_card))
    if answers.request_ssa_card:
        text[f"{S}[1].Line12b_SSN[0]"] = _digits(p.ssn)
        check(f"{S}[1].Line12\\.c_Checkbox", _yn(answers.ssa_consent))

    # Part 3: biographic
    check(f"{S}[2].P7_Line1_Ethnicity", _yn(p.hispanic_or_latino))
    for race in p.races:
        check(f"{S}[2].P7_Line2_Race", f"#{RACE_INDEX[race]}")
    if p.height_feet is not None:
        text[f"{S}[2].P7_Line3_HeightFeet[0]"] = str(p.height_feet)
        text[f"{S}[2].P7_Line3_HeightInches[0]"] = str(p.height_inches or 0)
    if p.weight_lbs is not None and 0 < p.weight_lbs < 1000:
        digits = f"{p.weight_lbs:03d}"
        for i, d in enumerate(digits, start=1):
            text[f"{S}[2].P7_Line4_Pounds{i}[0]"] = d
    check(f"{S}[2].P7_Line5_Eye", EYE.get(p.eye_color.value) if p.eye_color else None)
    check(f"{S}[2].P7_Line6_Hair", HAIR.get(p.hair_color.value) if p.hair_color else None)

    # Part 4: residence. Current physical address (page 3, "P4_Line1_*").
    if a := p.physical_address:
        text[f"{S}[2].P4_Line1_InCareOfName[0]"] = a.in_care_of
        text[f"{S}[2].P4_Line1_StreetName[0]"] = a.street
        check(f"{S}[2].P4_Line1_Unit", a.unit_type.value if a.unit_type else None)
        text[f"{S}[2].P4_Line1_Number[0]"] = a.unit_number
        text[f"{S}[2].P4_Line1_City[0]"] = a.city
        text[f"{S}[2].P4_Line1_State[0]"] = a.state
        text[f"{S}[2].P4_Line1_ZipCode[0]"] = a.zip_code
        text[f"{S}[2].P4_Line1_Province[0]"] = a.province
        text[f"{S}[2].P4_Line1_PostalCode[0]"] = a.postal_code
        text[f"{S}[2].P4_Line1_Country[0]"] = a.country
        text[f"{S}[2].P4_Line1_DatesofResidence[1]"] = _date(p.physical_address_since)  # [0] is "To" = PRESENT

    to_fields = {1: "P4_Line3_From1[1]", 2: "P4_Line3_To2[0]", 3: "P4_Line3_To3[0]"}
    for i, period in enumerate(p.previous_addresses[:3], start=1):
        a = period.address
        street = ", ".join(filter(None, [a.street, f"{a.unit_type.value} {a.unit_number}" if a.unit_type and a.unit_number else a.unit_number]))
        text[f"{S}[2].P4_Line3_PhysicalAddress{i}[0]"] = street or None
        text[f"{S}[2].P4_Line3_CityTown{i}[0]"] = a.city
        text[f"{S}[2].P4_Line3_State{i}[0]"] = a.state or a.province
        text[f"{S}[2].P4_Line3_ZipCode{i}[0]"] = a.zip_code or a.postal_code
        text[f"{S}[2].P4_Line3_Country{i}[0]"] = _table_country(a.country)
        text[f"{S}[2].P4_Line3_From{i}[0]"] = _date(period.date_from)
        text[f"{S}[2].{to_fields[i]}"] = _date(period.date_to)
    for period in p.previous_addresses[3:]:
        a = period.address
        overflow.append(("3", "4", "1", "Previous address: " + ", ".join(filter(None, [
            a.street, a.unit_number, a.city, a.state or a.province, a.zip_code or a.postal_code, a.country,
        ])) + f" (from {_date(period.date_from) or '?'} to {_date(period.date_to) or '?'})"))

    if p.physical_address is not None:
        check(f"{S}[2].Pt3_Line2a_Checkbox", "N" if p.mailing_address else "Y")
    if m := p.mailing_address:
        text[f"{S}[3].P5_Line1b_InCareOfName[0]"] = m.in_care_of
        text[f"{S}[3].P5_Line1b_StreetName[0]"] = m.street
        check(f"{S}[3].P5_Line1b_Unit", m.unit_type.value if m.unit_type else None)
        text[f"{S}[3].P5_Line1b_Number[0]"] = m.unit_number
        text[f"{S}[3].P5_Line1b_City[0]"] = m.city
        text[f"{S}[3].P4_Line1_State[1]"] = m.state
        text[f"{S}[3].P5_Line1b_ZipCode[0]"] = m.zip_code
        text[f"{S}[3].P5_Line1b_Province[0]"] = m.province
        text[f"{S}[3].P5_Line1b_PostalCode[0]"] = m.postal_code
        text[f"{S}[3].P5_Line1b_Country[0]"] = m.country

    # Part 5: marital history
    if p.marital_status:
        check(f"{S}[3].P10_Line1_MaritalStatus", MARITAL[p.marital_status.value])
    if p.times_married is not None:
        text[f"{S}[3].Part9Line3_TimesMarried[0]"] = str(p.times_married)
    # Items 4-8 are only answered when filing as the spouse of a US citizen (1.b / 1.d).
    spouse_based = answers.eligibility in (Eligibility.SPOUSE_OF_CITIZEN, Eligibility.SPOUSE_QUALIFIED_EMPLOYMENT)
    if spouse_based and (sp := p.spouse):
        text[f"{S}[3].P10_Line4a_FamilyName[0]"] = sp.name.family_name
        text[f"{S}[3].P10_Line4a_GivenName[0]"] = sp.name.given_name
        text[f"{S}[3].P10_Line4a_MiddleName[0]"] = sp.name.middle_name
        text[f"{S}[3].P10_Line4d_DateofBirth[0]"] = _date(sp.date_of_birth)
        text[f"{S}[3].P10_Line4e_DateEnterMarriage[0]"] = _date(sp.date_of_marriage)
        if sp.citizen_by_birth is not None:
            check(f"{S}[3].P10_Line5a_When", "B" if sp.citizen_by_birth else "O")
        if sp.citizen_by_birth is False:
            text[f"{S}[3].P10_Line5b_DateBecame[0]"] = _date(sp.date_became_citizen)
        text[f"{S}[4].#area[5].P7_Line6_ANumber[0]"] = _digits(sp.a_number)
        if sp.times_married is not None:
            text[f"{S}[4].P10_Line4g_Employer[0]"] = str(sp.times_married)  # item 7 (misnamed field)
        if answers.eligibility == Eligibility.SPOUSE_QUALIFIED_EMPLOYMENT:
            text[f"{S}[4].TextField1[0]"] = sp.employer

    # Part 6: children under 18
    minors = [c for c in p.children if (age := _age_on(c.date_of_birth, today)) is None or age < 18]
    if p.children:
        text[f"{S}[4].P11_Line1_TotalChildren[0]"] = str(len(minors))
    for i, c in enumerate(minors[:3], start=1):
        text[f"{S}[4].P7_EmployerName{i}[0]"] = c.full_name
        text[f"{S}[4].P7_From{i}[0]"] = _date(c.date_of_birth)
        text[f"{S}[4].P7_OccupationFieldStudy{i}[0]"] = c.residence
        text[f"{S}[4].P7_OccupationFieldStudy{i}[1]"] = c.relationship
    for c in minors[3:]:
        overflow.append(("5", "6", "2", f"Child: {c.full_name}, born {_date(c.date_of_birth) or '?'}, "
                                          f"{c.residence or '?'}, {c.relationship or '?'}"))

    # Part 7: employment and schools. Row 1's "To" is pre-printed PRESENT.
    to_fields = {2: "P7_To2[0]", 3: "P7_To3[0]"}
    for i, job in enumerate(p.employment[:3], start=1):
        text[f"{S}[4].P5_EmployerName{i}[0]"] = job.employer_or_school
        text[f"{S}[4].P7_City{i}[0]"] = job.city
        text[f"{S}[4].P7_State{i}[0]"] = job.state_or_province
        text[f"{S}[4].P7_ZipCode{i}[0]"] = job.zip_or_postal_code
        text[f"{S}[4].P7_Country{i}[0]"] = _table_country(job.country)
        text[f"{S}[4].P7_From{i}[1]"] = _date(job.date_from)
        if i in to_fields:
            text[f"{S}[4].{to_fields[i]}"] = _date(job.date_to)
        text[f"{S}[4].P7_OccupationFieldStudy{i}[2]"] = job.occupation_or_field_of_study
    for job in p.employment[3:]:
        overflow.append(("5", "7", "1", f"Employment/school: {job.employer_or_school}, "
                         f"{', '.join(filter(None, [job.city, job.state_or_province, job.country]))}, "
                         f"{_date(job.date_from) or '?'} to {_date(job.date_to) or '?'}, "
                         f"{job.occupation_or_field_of_study or ''}".rstrip(", ")))

    # Part 8: trips outside the US
    for i, trip in enumerate(p.trips_outside_us[:6], start=1):
        text[f"{S}[5].P8_Line1_DateLeft{i}[0]"] = _date(trip.date_left_us)
        text[f"{S}[5].P8_Line1_DateReturn{i}[0]"] = _date(trip.date_returned_us)
        countries_field = "P9_Line1_Countries1[0]" if i == 1 else f"P8_Line1_Countries{i}[0]"
        text[f"{S}[5].{countries_field}"] = trip.countries
    for trip in p.trips_outside_us[6:]:
        overflow.append(("6", "8", "1", f"Trip: left {_date(trip.date_left_us) or '?'}, returned "
                                          f"{_date(trip.date_returned_us) or '?'}, {trip.countries or '?'}"))

    # Part 11: applicant contact info (signature and date are left for wet/e-signing)
    text[f"{S}[10].P12_Line3_Telephone[0]"] = _digits(p.daytime_phone)
    text[f"{S}[10].P12_Line3_Mobile[0]"] = _digits(p.mobile_phone)
    text[f"{S}[10].P12_Line5_Email[0]"] = p.email

    # Part 14: additional information (four free-text lines: 3-6)
    for line, (page, part, item, body) in zip((3, 4, 5, 6), overflow):
        text[f"{S}[12].P11_Line{line}A[0]"] = page
        text[f"{S}[12].P11_Line{line}B[0]"] = part
        text[f"{S}[12].P11_Line{line}C[0]"] = item
        text[f"{S}[12].P11_Line{line}D[0]"] = body

    return {k: v for k, v in text.items() if v not in (None, "")}, checks


def overflow_count(profile: Profile) -> int:
    """Number of Part 14 entries the profile needs (the form has room for 4)."""
    p = profile
    return (
        (len(p.other_names) > 2) + max(0, len(p.previous_addresses) - 3) + max(0, len(p.employment) - 3)
        + max(0, len(p.trips_outside_us) - 6)
        + max(0, sum(1 for c in p.children if (a := _age_on(c.date_of_birth, date.today())) is None or a < 18) - 3)
    )
