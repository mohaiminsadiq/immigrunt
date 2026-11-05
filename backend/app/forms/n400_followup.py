"""Draft a plain-language message asking the client for what's still needed.

For a person to review and send: nothing here sends anything. Messages tend to travel by ordinary
email, so a draft names what's needed but never includes SSNs, A-Numbers or other values on file,
and never raises Part 9 topics, which are for a private conversation.
"""

from __future__ import annotations

from datetime import date

from ..schema import Profile
from ..travel import Crossing, compare
from . import n400_screening as screening
from .n400 import N400Answers
from .n400_analysis import HISTORY_YEARS, _parse, analyze
from .n400_evidence import PRIVATE_GROUP, checklist
from .n400_validate import validate

LABELS = {
    "name.family_name": "your last name",
    "name.given_name": "your first name",
    "name.middle_name": "your middle name",
    "a_number": "your A-Number (from your green card)",
    "ssn": "your Social Security number (please give this by phone, not by email)",
    "date_of_birth": "your date of birth",
    "date_became_permanent_resident": "the date you became a permanent resident (\"Resident Since\" on your green card)",
    "country_of_birth": "the country where you were born",
    "city_of_birth": "the city where you were born",
    "country_of_citizenship": "your country of citizenship",
    "physical_address": "your current home address",
    "physical_address_since": "the date you moved to your current address",
    "sex": "your sex as shown on your green card",
    "marital_status": "your current marital status",
    "times_married": "how many times you have been married",
    "daytime_phone": "a daytime phone number",
    "email": "your email address",
    "previous_addresses": "every place you have lived during the required period, with dates",
    "employment": "every job or school during the required period, with dates",
    "trips_outside_us": "every trip outside the U.S. over 24 hours, with dates and countries",
    "children": "details for each of your children",
    "spouse": "details about your spouse",
}
# Attorney decisions, not questions for the client.
_NOT_FOR_CLIENT = ("answers.",)


def _label(path: str) -> str:
    if path in LABELS:
        return LABELS[path]
    root = path.split(".")[0]
    if root in LABELS and root != path:
        return LABELS[root]
    words = path.replace("_", " ").replace(".", " ")
    return "".join(c for c in words if not c.isdigit()).strip().replace("  ", " ")


def build_message(profile: Profile, answers: N400Answers, documents: list[dict], crossings: list[Crossing],
                  to_confirm: list[str], today: date | None = None, overrides: dict[str, bool] | None = None) -> dict:
    today = today or date.today()
    needed, seen = [], set()
    for issue in validate(profile, answers, today):
        path = issue["path"]
        if issue["severity"] == "error" and not path.startswith(_NOT_FOR_CLIENT):
            label = _label(path)
            if label not in seen:
                seen.add(label)
                needed.append(label)

    confirm = sorted({_label(p) for p in to_confirm if not p.startswith(_NOT_FOR_CLIENT)} - seen)

    filing = _parse(answers.planned_filing_date) or today
    travel = compare(profile.trips_outside_us, crossings, filing, HISTORY_YEARS.get(answers.eligibility, 5))
    trips = [f"Did you travel outside the U.S. from {_us(r['left'])} to {_us(r['back'])}? U.S. travel records show this trip, "
             "but we don't have it on your list." for r in travel["rows"] if r["status"] == "missing"]
    trips += [f"Please check your passport for the trip from {_us(r['fix']['date_left_us'])} to {_us(r['fix']['date_returned_us'])}. "
              "The dates on your list are different from U.S. travel records." for r in travel["rows"] if r["status"] == "differs"]

    # Items triggered by Part 9 answers would reveal those answers, so they stay out of the message.
    wanted = [i for i in checklist(profile, answers, documents, today, overrides)["items"]
              if i["status"] == "missing" and i["group"] != PRIVATE_GROUP]
    required = [i["title"] for i in wanted if i["requirement"] == "required"]
    helpful = [i["title"] for i in wanted if i["requirement"] != "required"]
    questions = [q["client_question"] for q in analyze(profile, answers, today)["questions"] if q.get("client_question")]

    name = profile.name.given_name
    lines = [f"Dear {name}," if name else "Hello,", "",
             "We are preparing your application for citizenship (Form N-400). To keep it moving, we need the items below. "
             "Please reply when you can, and call us if anything isn't clear.", ""]

    def section(title: str, items: list[str]):
        if items:
            lines.extend([title, *(f"- {_sentence(i)}" for i in items), ""])

    section("Information we still need:", needed)
    section("Please confirm the following, because your documents don't all agree or were hard to read:", confirm)
    section("Your travel:", trips)
    section("Documents to send (copies are fine for now):", required)
    section("Helpful if you have them:", helpful)
    section("Questions for you:", questions)

    if screening.summary(answers.screening)["answered"] < screening.summary({})["total"]:
        lines.extend(["We also need to go over some background questions with you in private. Please call us to set a time. "
                      "Please don't send those answers by email.", ""])
    lines.extend(["Everything you share with us is confidential.", "", "Thank you,", "[Your name]", "[Firm name and phone number]"])
    return {
        "message": "\n".join(lines),
        "counts": {"information": len(needed), "confirm": len(confirm), "travel": len(trips),
                   "documents": len(required) + len(helpful), "questions": len(questions)},
    }


def _sentence(text: str) -> str:
    return text[0].upper() + text[1:] if text else text


def _us(iso: str | None) -> str:
    day = _parse(iso)
    return f"{day:%B} {day.day}, {day.year}" if day else "an unknown date"
