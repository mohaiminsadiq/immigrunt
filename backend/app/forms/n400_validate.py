"""Deterministic checks on an N-400 profile before export.

Severity:
  error   - the form would be wrong or incomplete as filled
  warning - likely needs attention or attorney judgment
  info    - helpful context

Whether the answers hold up against the eligibility rules and each other is the job of
n400_analysis. These are aids for the reviewer, not legal conclusions.
"""

from __future__ import annotations

import re
from datetime import date

from ..schema import Address, Profile
from .n400 import Eligibility, N400Answers, overflow_count

US_STATES = set(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
    "ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY AS GU MP PR VI UM FM MH PW AA AE AP".split()
)


def _parse(d: str | None) -> date | None:
    try:
        return date.fromisoformat(d) if d else None
    except ValueError:
        return None


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # Feb 29
        return d.replace(year=d.year + years, day=28)


def validate(profile: Profile, answers: N400Answers, today: date | None = None) -> list[dict]:
    today = today or date.today()
    issues: list[dict] = []

    def add(severity: str, path: str, message: str):
        issues.append({"severity": severity, "path": path, "message": message})

    p = profile

    # Required core fields
    required = {
        "name.family_name": p.name.family_name,
        "name.given_name": p.name.given_name,
        "a_number": p.a_number,
        "date_of_birth": p.date_of_birth,
        "date_became_permanent_resident": p.date_became_permanent_resident,
        "country_of_birth": p.country_of_birth,
        "country_of_citizenship": p.country_of_citizenship,
        "physical_address": p.physical_address,
        "sex": p.sex,
        "marital_status": p.marital_status,
        "daytime_phone": p.daytime_phone,
    }
    for path, value in required.items():
        if value in (None, ""):
            add("error", path, "Required for Form N-400 but missing.")
    if answers.eligibility is None:
        add("error", "answers.eligibility", "Select the basis of eligibility (Part 1).")
    elif answers.eligibility == Eligibility.OTHER and not answers.eligibility_other_explanation:
        add("error", "answers.eligibility_other_explanation", "Explain the 'other' basis of eligibility.")
    if answers.eligibility in (Eligibility.SPOUSE_OF_CITIZEN, Eligibility.SPOUSE_QUALIFIED_EMPLOYMENT) and (
            not p.spouse or not p.spouse.name.family_name):
        add("error", "spouse", "Spouse information is required for this basis of eligibility.")
    elif p.spouse and answers.eligibility not in (None, Eligibility.SPOUSE_OF_CITIZEN, Eligibility.SPOUSE_QUALIFIED_EMPLOYMENT):
        add("info", "spouse", "Spouse details (items 4-8) are omitted: only required for eligibility 1.b / 1.d.")

    # Formats
    if p.a_number and not re.fullmatch(r"\d{8,9}", re.sub(r"\D", "", p.a_number)):
        add("error", "a_number", "A-Number must be 8 or 9 digits.")
    if p.ssn and len(re.sub(r"\D", "", p.ssn)) != 9:
        add("error", "ssn", "SSN must be 9 digits.")
    if p.uscis_online_account_number and len(re.sub(r"\D", "", p.uscis_online_account_number)) != 12:
        add("warning", "uscis_online_account_number", "USCIS online account numbers are 12 digits.")
    if p.weight_lbs is not None and not 30 <= p.weight_lbs <= 999:
        add("error", "weight_lbs", "Weight must be between 30 and 999 lbs.")
    if p.height_inches is not None and not 0 <= p.height_inches <= 11:
        add("error", "height_inches", "Inches must be 0-11.")

    def check_address(path: str, a: Address | None):
        if not a:
            return
        us = (a.country or "").strip().casefold() in {"", "united states", "usa", "us", "united states of america"}
        if us:
            if a.state and a.state.upper() not in US_STATES:
                add("error", f"{path}.state", f"'{a.state}' is not a valid 2-letter state code.")
            if a.zip_code and not re.fullmatch(r"\d{5}", a.zip_code):
                add("error", f"{path}.zip_code", "The form only accepts a 5-digit ZIP code.")
        if a.unit_number and not a.unit_type:
            add("warning", f"{path}.unit_type", "Unit number given without Apt/Ste/Flr type.")

    check_address("physical_address", p.physical_address)
    check_address("mailing_address", p.mailing_address)

    # Every date field must parse
    date_paths = {
        "date_of_birth": p.date_of_birth,
        "date_became_permanent_resident": p.date_became_permanent_resident,
        "physical_address_since": p.physical_address_since,
    }
    if p.spouse:
        date_paths |= {"spouse.date_of_birth": p.spouse.date_of_birth,
                       "spouse.date_of_marriage": p.spouse.date_of_marriage}
    for path, value in date_paths.items():
        if value and _parse(value) is None:
            add("error", path, f"'{value}' is not a valid date (YYYY-MM-DD).")
        elif (d := _parse(value)) and d > today:
            add("error", path, "Date is in the future.")

    if p.employment and p.employment[0].date_to:
        add("warning", "employment.0",
            "Row 1 of Part 7 is pre-printed 'PRESENT'. Add a current entry first "
            "(e.g. 'unemployed' or 'retired') if the most recent job has ended.")

    if p.marital_status and p.marital_status.value != "single" and not p.times_married:
        add("warning", "times_married", "Number of marriages is missing.")

    if (n := overflow_count(p)) > 4:
        add("error", "overflow", f"{n} entries need Part 14 (Additional Information) but the form has room "
                                 "for 4; attach a continuation sheet.")
    elif n:
        add("info", "overflow", f"{n} entr{'y' if n == 1 else 'ies'} will be written to Part 14 "
                                "(Additional Information).")

    add("warning", "part9",
        "Part 9 (good moral character, items 1-37) and Part 10 (fee reduction) are not filled automatically; "
        "the applicant must answer them personally.")
    return issues
