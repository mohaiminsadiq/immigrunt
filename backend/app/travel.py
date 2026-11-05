"""Check a form's trip list against CBP's I-94 travel history and passport stamps.

The I-94 history is a table of arrivals and departures (Date, Type, Location), newest first. It is
good evidence but not complete: land crossings in particular are often missing, so a missing
record is only ever a prompt to check. Passport stamps come from the local model and can be misread,
so they only ever produce "confirm this" findings.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

import numpy as np
from pydantic import BaseModel

from .ingest import Upload, _sniff_type
from .quick import _pages, tesseract_path

AUTHORITY = {"label": "CBP I-94 travel history", "url": "https://i94.cbp.dhs.gov/"}
MATCH_TOLERANCE_DAYS = 3  # how far apart two dates can be and still be the same trip
SAME_DATE_DAYS = 1  # time zones and late-night crossings can shift a date by one
OCR_MAX_EDGE = 2500


class Crossing(BaseModel):
    date: str  # YYYY-MM-DD
    type: Literal["arrival", "departure", "stamp"]
    location: str | None = None
    source: Literal["i94", "passport_stamp"] = "i94"


_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*"
_DATE = rf"(\d{{4}}-\d{{2}}-\d{{2}})(?:T[\d:.Z+-]*)?|(\d{{1,2}}/\d{{1,2}}/\d{{4}})|({_MONTH}\.?\s+\d{{1,2}},?\s+\d{{4}})|(\d{{1,2}}\s+{_MONTH}\.?,?\s+\d{{4}})"
_ROW = re.compile(rf"(?:{_DATE})\s*(Arrival|Departure)\b[ \t]*\n?[ \t]*([^\n]*)", re.I)


def _to_iso(iso: str | None, slash: str | None, words: str | None, dmy: str | None) -> str | None:
    try:
        if iso:
            return datetime.strptime(iso, "%Y-%m-%d").date().isoformat()
        if slash:
            return datetime.strptime(slash, "%m/%d/%Y").date().isoformat()
        text = (words or dmy or "").replace(",", " ").replace(".", " ")
        parts = text.split()
        month = next(p for p in parts if p[0].isalpha())[:3]
        day, year = [p for p in parts if p.isdigit()]
        return datetime.strptime(f"{month} {day} {year}", "%b %d %Y").date().isoformat()
    except (ValueError, StopIteration):
        return None


def parse_i94_text(text: str) -> list[Crossing]:
    """Rows of `date, Arrival|Departure, location`, one cell per line or all on one line."""
    crossings = []
    for m in _ROW.finditer(text):
        day = _to_iso(m.group(1), m.group(2), m.group(3), m.group(4))
        if not day:
            continue
        location = m.group(6).strip() or None
        if location and (re.fullmatch(r"\d{1,3}", location) or _ROW.match(location)):  # the next row's number
            location = None
        crossings.append(Crossing(date=day, type=m.group(5).lower(), location=location))
    return sorted(crossings, key=lambda c: c.date)


def _ocr(img: np.ndarray, exe: str) -> str:
    if max(img.shape) > OCR_MAX_EDGE:
        step = max(img.shape) // OCR_MAX_EDGE + 1
        img = img[::step, ::step]
    head = f"P5\n{img.shape[1]} {img.shape[0]}\n255\n".encode()
    result = subprocess.run([exe, "stdin", "stdout", "--psm", "6"], input=head + img.tobytes(), capture_output=True, timeout=60)
    return result.stdout.decode("utf-8", errors="ignore")


def read_crossings(upload: Upload) -> list[Crossing]:
    """From a text PDF, a text file, or a screenshot or scan (through OCR)."""
    if _sniff_type(upload) == "text/plain":
        return parse_i94_text(upload.data.decode("utf-8", errors="ignore"))
    pages, text = _pages(upload)
    found = parse_i94_text(text) if text else []
    if not found and pages and (exe := tesseract_path()):
        found = parse_i94_text("\n".join(_ocr(page, exe) for page in pages))
    return found


def quick_crossings(upload: Upload) -> list[Crossing]:
    """Text only, so it can run on every upload. Needs two rows, so a stray date doesn't count as a travel history."""
    kind = _sniff_type(upload)
    if kind == "text/plain":
        found = parse_i94_text(upload.data.decode("utf-8", errors="ignore"))
    elif kind == "application/pdf":
        found = parse_i94_text(_pages(upload)[1])
    else:
        return []
    return found if len(found) >= 2 else []


@dataclass
class Recorded:
    left: date | None
    back: date | None
    locations: str | None = None


def recorded_trips(crossings: list[Crossing]) -> list[Recorded]:
    """Pair each departure with the next arrival. An unpaired record stays open on one side."""
    trips: list[Recorded] = []
    departure: Crossing | None = None
    for c in sorted((x for x in crossings if x.type != "stamp"), key=lambda x: x.date):
        day = date.fromisoformat(c.date)
        if c.type == "departure":
            if departure:
                trips.append(Recorded(date.fromisoformat(departure.date), None, departure.location))
            departure = c
        else:
            if departure:
                trips.append(Recorded(date.fromisoformat(departure.date), day, c.location))
                departure = None
            else:
                trips.append(Recorded(None, day, c.location))
    if departure:
        trips.append(Recorded(date.fromisoformat(departure.date), None, departure.location))
    return trips


def _parse(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _mdy(d: date | None) -> str:
    return f"{d:%m/%d/%Y}" if d else "unknown"


def _matches(r: Recorded, left: date, back: date) -> bool:
    tol = timedelta(days=MATCH_TOLERANCE_DAYS)
    if r.left and r.back:
        return r.left <= back + tol and left - tol <= r.back
    day = r.left or r.back
    return bool(day) and left - tol <= day <= back + tol


def compare(trips: list, crossings: list[Crossing], filing: date, history_years: int) -> dict:
    """trips: objects with date_left_us / date_returned_us. Only the form's required period is checked."""
    window_start = date(filing.year - history_years, filing.month, min(filing.day, 28))
    listed = [(i, _parse(t.date_left_us), _parse(t.date_returned_us)) for i, t in enumerate(trips)]
    listed = [(i, l, b) for i, l, b in listed if l and b]
    i94 = [c for c in crossings if c.type != "stamp"]
    stamps = [c for c in crossings if c.type == "stamp"]
    days = sorted(date.fromisoformat(c.date) for c in i94)
    findings: list[dict] = []
    rows: list[dict] = []
    used: set[int] = set()

    def add(severity: str, path: str, title: str, detail: str, action: str):
        findings.append({"severity": severity, "category": "Travel history", "path": path, "title": title, "detail": detail,
                         "action": action, "authority": AUTHORITY})

    for r in recorded_trips(i94):
        last = r.back or r.left
        if (r.left and r.back and r.left == r.back) or (last and last < window_start):
            continue  # day trips aren't listed on the form, and older trips aren't asked for
        match = next((x for x in listed if _matches(r, x[1], x[2])), None)
        row = {"left": r.left.isoformat() if r.left else None, "back": r.back.isoformat() if r.back else None,
               "location": r.locations, "trip_index": match[0] if match else None, "status": "match", "fix": None}
        rows.append(row)
        if match:
            index, left, back = match
            used.add(index)
            off = max(abs((r.left - left).days) if r.left else 0, abs((r.back - back).days) if r.back else 0)
            if off > SAME_DATE_DAYS:
                row["status"] = "differs"
                row["fix"] = {"date_left_us": (r.left or left).isoformat(), "date_returned_us": (r.back or back).isoformat()}
                add("risk" if off >= 7 else "verify", f"trips_outside_us.{index}",
                    f"Trip {index + 1}: dates differ from CBP by {off} days",
                    f"The form says {_mdy(left)} to {_mdy(back)}. CBP shows {_mdy(r.left)} to {_mdy(r.back)}.",
                    "Confirm with the passport and correct whichever is wrong.")
            continue
        if r.left and r.back:
            row["status"] = "missing"
            row["fix"] = {"date_left_us": r.left.isoformat(), "date_returned_us": r.back.isoformat()}
            add("risk", "trips_outside_us", f"CBP shows a trip that isn't on the form: {_mdy(r.left)} to {_mdy(r.back)}",
                f"Part 8 asks for every trip over 24 hours in the last {history_years} years. Leaving one out can look like "
                "a false statement, and it changes the day count.", "Ask the applicant, then add it to Part 8.")
        elif r.back and days and r.back == days[0]:
            row["status"] = "first"  # the applicant's first recorded entry: nothing before it to pair with
        else:
            row["status"] = "open"
            side = f"an arrival on {_mdy(r.back)} with no departure" if r.back else f"a departure on {_mdy(r.left)} with no return"
            add("verify", "trips_outside_us", f"CBP shows {side}",
                "Land crossings are often not recorded, so the other date may simply be missing. There may still be a trip "
                "that isn't on the form.", "Ask the applicant when this trip started and ended.")

    if days:
        for index, left, back in listed:
            if index not in used and days[0] <= back and left <= days[-1] + timedelta(days=30) and back >= window_start:
                add("verify", f"trips_outside_us.{index}", f"Trip {index + 1} isn't in the CBP history",
                    f"The form lists {_mdy(left)} to {_mdy(back)}, and CBP has no record of it. Land travel is often missing "
                    "from the history, so this may be fine.", "Keep other proof of the trip, such as passport stamps.")

    tol = timedelta(days=MATCH_TOLERANCE_DAYS)
    stamp_rows = []
    for s in stamps:
        day = _parse(s.date)
        if not day or day < window_start:
            continue
        hit = next((i for i, l, b in listed if l - tol <= day <= b + tol), None)
        stamp_rows.append({"date": s.date, "location": s.location, "trip_index": hit})
        if hit is None:
            add("verify", "trips_outside_us", f"Passport stamp on {_mdy(day)} isn't within a listed trip",
                f"Read from a passport page{f' ({s.location})' if s.location else ''}. Stamps can be misread, so check the "
                "passport itself.", "Confirm the stamp, then add the trip if it's real.")

    return {
        "from": days[0].isoformat() if days else None,
        "to": days[-1].isoformat() if days else None,
        "rows": rows,
        "stamps": stamp_rows,
        "findings": findings,
    }
