"""Pre-filing analysis: what a USCIS officer could find by cross-checking a completed N-400.

`n400_validate` asks whether the form is filled in correctly. This module asks whether the
answers, taken together, hold up: day counts against the statutory thresholds, one part of
the form against another, and dates against each other.

Severity:
  critical - likely rejection or denial unless fixed or explained
  risk     - an officer is likely to question this; prepare evidence
  verify   - possibly fine; confirm with the applicant
  info     - useful context

Every rule cites its source. Where a threshold is our own heuristic and not a USCIS number,
the finding says so. These are aids for the reviewing attorney, not legal conclusions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from ..schema import Address, Profile
from ..travel import Crossing, compare
from . import n400_screening
from .n400 import Eligibility as E, N400Answers
from .n400_validate import _add_years, _parse

_PM = "https://www.uscis.gov/policy-manual/volume-12-"
_INSTR = ("N-400 Instructions (01/20/25)", "https://www.uscis.gov/sites/default/files/document/forms/n-400instr.pdf")
CONTINUOUS = ("12 USCIS-PM D.3", _PM + "part-d-chapter-3")
PRESENCE = ("12 USCIS-PM D.4", _PM + "part-d-chapter-4")
EARLY = ("12 USCIS-PM D.6", _PM + "part-d-chapter-6")
LPR = ("12 USCIS-PM D.2", _PM + "part-d-chapter-2")
ATTACHMENT = ("12 USCIS-PM D.7", _PM + "part-d-chapter-7")
UNION = ("12 USCIS-PM G.2", _PM + "part-g-chapter-2")
SPOUSE = ("12 USCIS-PM G.3", _PM + "part-g-chapter-3")
CONDITIONAL_BARS = ("12 USCIS-PM F.5", _PM + "part-f-chapter-5")
GMC_MEMO = ("USCIS PM-602-0188 (Aug. 15, 2025)",
            "https://www.uscis.gov/sites/default/files/document/policy-alerts/08.15.2025-Restoring_a_Good_Moral_"
            "Character_Evaluation_Standard_for_Aliens_Applying_for_Naturalization-Policy_Memorandum_FINAL.pdf")
VOTING = ("USCIS PA-2025-20 (Aug. 29, 2025)",
          "https://www.uscis.gov/sites/default/files/document/policy-manual-updates/20250829-VoterRegistrationGMC.pdf")

# Statutory period (years) and physical presence (days) by basis of eligibility.
# Other bases have service-based or waived rules, so day counts are not computed for them.
REQUIREMENTS = {E.GENERAL: (5, 913), E.SPOUSE_OF_CITIZEN: (3, 548), E.VAWA: (3, 548)}
# Years of address, job and trip history that Parts 4, 7 and 8 ask for. D and E: current location only.
HISTORY_YEARS = {E.GENERAL: 5, E.SPOUSE_OF_CITIZEN: 3, E.VAWA: 3, E.MILITARY_ONE_YEAR: 5, E.OTHER: 5}

EARLY_FILING_DAYS = 90
PRESUMPTION_DAYS = 180  # an absence of MORE than this is presumed to break continuous residence
BREAK_DAYS = 365  # an absence of this or more breaks it outright

# Our own heuristics, labelled as such in the findings. USCIS publishes no number for these.
NEAR_LIMIT_DAYS = 150
THIN_PRESENCE_MARGIN = 30
HIGH_ABROAD_SHARE = 0.4
GAP_TOLERANCE = 31  # days; history is often known only to the month
SMALL_GAP = 7

ZIP_FIRST_DIGIT = {
    "0": "CT MA ME NH NJ NY RI VT PR VI AE", "1": "DE NY PA", "2": "DC MD NC SC VA WV", "3": "AL FL GA MS TN AA",
    "4": "IN KY MI OH", "5": "IA MN MT ND SD WI", "6": "IL KS MO NE", "7": "AR LA OK TX",
    "8": "AZ CO ID NM NV UT WY", "9": "AK AS CA GU HI OR WA AP MP FM MH PW",
}


@dataclass(frozen=True)
class Absence:
    index: int
    left: date
    back: date

    @property
    def first_day_abroad(self) -> date:  # departure and return days count as present in the US
        return self.left + timedelta(days=1)

    @property
    def last_day_abroad(self) -> date:
        return self.back - timedelta(days=1)

    @property
    def days(self) -> int:
        return max(0, (self.back - self.left).days - 1)


def _overlap(a_start: date, a_end: date, b_start: date, b_end: date) -> int:
    """Days shared by two inclusive date ranges."""
    return max(0, (min(a_end, b_end) - max(a_start, b_start)).days + 1)


def _is_us(a: Address | None) -> bool:
    return not a or (a.country or "").strip().casefold() in {"", "united states", "usa", "us", "united states of america"}


def _mdy(d: date) -> str:
    return f"{d:%m/%d/%Y}"


def _add_months(d: date, months: int) -> date:
    total = d.month - 1 + months
    year, month = d.year + total // 12, total % 12 + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return d


def days_abroad(absences: list[Absence], start: date, end: date) -> int:
    """Whole days outside the US within [start, end], counting overlapping trips once."""
    total, covered_to = 0, start - timedelta(days=1)
    for a in sorted(absences, key=lambda a: a.first_day_abroad):
        first = max(a.first_day_abroad, covered_to + timedelta(days=1), start)
        last = min(a.last_day_abroad, end)
        if first <= last:
            total += (last - first).days + 1
            covered_to = last
    return total


def presence_in_period(absences: list[Absence], filing: date, years: int, lpr: date) -> tuple[int, int]:
    """(days present, days abroad) in the statutory period before `filing`. Time before LPR status is not counted."""
    start = max(_add_years(filing, -years), lpr)
    end = filing - timedelta(days=1)
    if end < start:
        return 0, 0
    abroad = days_abroad(absences, start, end)
    return (end - start).days + 1 - abroad, abroad


def earliest_presence_date(absences: list[Absence], filing: date, years: int, required: int, lpr: date) -> date | None:
    """First date on or after `filing` when the physical presence requirement would be met."""
    for offset in range(0, 366 * (years + 1)):
        day = filing + timedelta(days=offset)
        if presence_in_period(absences, day, years, lpr)[0] >= required:
            return day
    return None


def refiling_date(absence: Absence, years: int, limit: int) -> date:
    """First filing date on which at most `limit` days of this absence remain in the statutory period.

    12 USCIS-PM D.3 example: left 01/01/2010, back 01/02/2011, 5-year rule: 01/03/2015 with rebuttal
    (limit 364), 07/06/2015 with no presumption at all (limit 180).
    """
    return _add_years(absence.last_day_abroad - timedelta(days=limit - 1), years)


def absences_from(p: Profile) -> list[Absence]:
    """The listed trips with usable dates."""
    out = []
    for i, t in enumerate(p.trips_outside_us):
        left, back = _parse(t.date_left_us), _parse(t.date_returned_us)
        if left and back and back >= left:
            out.append(Absence(i, left, back))
    return out


def _state_residence_start(p: Profile) -> date | None:
    """Since when the applicant has lived in their current state, following earlier addresses back."""
    since = _parse(p.physical_address_since)
    state = (p.physical_address.state or "").upper() if p.physical_address else ""
    if not (since and state and _is_us(p.physical_address)):
        return None
    start = since
    earlier = [(ap.address, _parse(ap.date_from), _parse(ap.date_to)) for ap in p.previous_addresses]
    for addr, s, e in sorted(earlier, key=lambda x: x[2] or date.min, reverse=True):
        if addr and (addr.state or "").upper() == state and s and e and (start - e).days <= GAP_TOLERANCE:
            start = min(start, s)
    return start


def analyze(profile: Profile, answers: N400Answers, today: date | None = None, crossings: list[Crossing] | None = None) -> dict:
    p, a = profile, answers
    filing = _parse(a.planned_filing_date) or today or date.today()
    findings: list[dict] = []

    def add(severity: str, category: str, path: str, title: str, detail: str, action: str | None = None,
            authority: tuple[str, str] | None = None):
        findings.append({
            "severity": severity, "category": category, "path": path, "title": title, "detail": detail,
            "action": action, "authority": {"label": authority[0], "url": authority[1]} if authority else None,
        })

    dob = _parse(p.date_of_birth)
    lpr = _parse(p.date_became_permanent_resident)
    married_on = _parse(p.spouse.date_of_marriage) if p.spouse else None
    basis = a.eligibility
    years, required = REQUIREMENTS.get(basis, (None, None))
    history_years = HISTORY_YEARS.get(basis, 5)
    history_start = _add_years(filing, -history_years)

    # --- trips -----------------------------------------------------------------------
    absences: list[Absence] = []
    for i, t in enumerate(p.trips_outside_us):
        left, back = _parse(t.date_left_us), _parse(t.date_returned_us)
        path = f"trips_outside_us.{i}"
        if not left or not back:
            add("critical", "Time outside the US", path, f"Trip {i + 1} has no {'return' if left else 'departure'} date",
                "Day counts for continuous residence and physical presence can't be trusted until it does.",
                "Get the exact dates from the passport stamps or the CBP I-94 travel history.", _INSTR)
        elif back < left:
            add("critical", "Time outside the US", path, f"Trip {i + 1} returns before it departs",
                f"Left {_mdy(left)}, returned {_mdy(back)}.", "Correct the dates.")
        else:
            absences.append(Absence(i, left, back))
            if back > filing:
                add("verify", "Time outside the US", path, f"Trip {i + 1} ends after the filing date",
                    f"Returns {_mdy(back)}; filing {_mdy(filing)}. Residence must continue through the oath.")
            if lpr and left < lpr < back:
                add("verify", "Time outside the US", path, f"Trip {i + 1} spans the date of becoming a resident",
                    f"Resident since {_mdy(lpr)} falls inside a trip ({_mdy(left)} to {_mdy(back)}). Someone admitted "
                    "as an immigrant becomes a resident on arrival, so one of these dates may be wrong.",
                    "Compare with the green card and the passport admission stamp.")
    ordered = sorted(absences, key=lambda x: x.left)
    for first, second in zip(ordered, ordered[1:]):
        if second.left < first.back:
            add("risk", "Time outside the US", f"trips_outside_us.{second.index}",
                f"Trips {first.index + 1} and {second.index + 1} overlap",
                f"{_mdy(first.left)} to {_mdy(first.back)} and {_mdy(second.left)} to {_mdy(second.back)}. "
                "USCIS compares trip dates with CBP records.", "Correct against the I-94 travel history.")
    if not p.trips_outside_us and history_years and basis not in (E.SPOUSE_QUALIFIED_EMPLOYMENT, E.MILITARY_HOSTILITIES):
        add("verify", "Time outside the US", "trips_outside_us", "No trips listed",
            f"Part 8 needs every trip in the last {history_years} years, including short ones. USCIS can compare "
            "the answer with CBP records.", "Confirm with the applicant and check the CBP I-94 travel history.", _INSTR)
    for i, t in enumerate(p.trips_outside_us):
        if not (t.countries or "").strip():
            add("verify", "Time outside the US", f"trips_outside_us.{i}", f"Trip {i + 1} lists no countries",
                "Part 8 asks which countries were visited.", None, _INSTR)

    # --- filing timing -----------------------------------------------------------------
    if dob and _add_years(dob, 18) > filing:
        add("critical", "Filing timing", "date_of_birth", "Applicant is under 18 on the filing date",
            f"Turns 18 on {_mdy(_add_years(dob, 18))}.", "Wait, or check derived citizenship through a parent.", _INSTR)
    if dob and lpr and lpr < dob:
        add("critical", "Filing timing", "date_became_permanent_resident", "Resident date is before the date of birth",
            f"Born {_mdy(dob)}, resident since {_mdy(lpr)}.", "Correct against the green card.")

    earliest_lpr = None
    if lpr and years:
        earliest_lpr = _add_years(lpr, years) - timedelta(days=EARLY_FILING_DAYS)
        if filing < earliest_lpr:
            add("critical", "Filing timing", "date_became_permanent_resident", "Filing too early",
                f"Under the {years}-year rule the earliest filing date is {_mdy(earliest_lpr)} ({years} years after "
                f"{_mdy(lpr)}, minus the {EARLY_FILING_DAYS}-day early filing window). USCIS rejects or denies "
                "earlier filings.", f"File on or after {_mdy(earliest_lpr)}.", EARLY)
        elif filing < _add_years(lpr, years):
            add("info", "Filing timing", "date_became_permanent_resident", "Using the 90-day early filing window",
                f"The applicant can't be naturalized until {_mdy(_add_years(lpr, years))}, and every other requirement "
                "must already be met on the filing date.", None, _INSTR)

    # --- long trips while the basis or resident date is unknown -------------------------
    # The exact window can't be worked out yet, so warn now and let the rules below take over.
    # Without a basis, assume the 5-year rule: it can over-warn, but can't miss a trip in the period.
    # A basis with no day-count rule (D to G) stays silent, as it does once everything is filled in.
    if not (years and lpr) and (basis is None or years):
        start = _add_years(filing, -(years or 5))
        if lpr:
            start = max(start, lpr)
        missing = " and ".join(name for name, value in (("basis of eligibility", basis), ("resident date", lpr)) if not value)
        for ab in absences:
            within = _overlap(ab.first_day_abroad, ab.last_day_abroad, start, filing - timedelta(days=1))
            if within > PRESUMPTION_DAYS:
                effect = ("breaks" if within >= BREAK_DAYS else "is presumed to break") + " continuous residence"
                add("risk", "Continuous residence", f"trips_outside_us.{ab.index}",
                    f"Trip {ab.index + 1}: {within} days abroad {effect} (provisional)",
                    f"An absence of more than 180 days is presumed to break continuous residence, and one of a year "
                    f"or more breaks it. This is provisional until you enter the {missing}, and the result may "
                    "change after that.", f"Enter the {missing} to get the exact result.", CONTINUOUS)

    # --- continuous residence ----------------------------------------------------------
    if years and lpr:
        period_start = _add_years(filing, -years)
        period_end = filing - timedelta(days=1)
        rebut_after, clear_after = ("4 years and 1 day", "about 4 years and 6 months") if years == 5 else (
            "2 years and 1 day", "about 2 years and 6 months")
        for ab in absences:
            path = f"trips_outside_us.{ab.index}"
            start = max(period_start, lpr)
            within = _overlap(ab.first_day_abroad, ab.last_day_abroad, start, period_end)
            if within >= BREAK_DAYS:
                add("critical", "Continuous residence", path,
                    f"Trip {ab.index + 1}: {ab.days} days abroad breaks continuous residence",
                    f"An absence of 1 year or more ends continuous residence, and USCIS must deny unless Form N-470 "
                    f"was approved. Without one, the applicant needs at least {rebut_after} after returning: "
                    f"{_mdy(refiling_date(ab, years, BREAK_DAYS - 1))} if they can rebut the presumption, or "
                    f"{_mdy(refiling_date(ab, years, PRESUMPTION_DAYS))} ({clear_after}) if they can't.",
                    "Check for an approved N-470. Otherwise move the filing date.", CONTINUOUS)
            elif within > PRESUMPTION_DAYS:
                add("critical", "Continuous residence", path,
                    f"Trip {ab.index + 1}: {within} days abroad is presumed to break continuous residence",
                    "An absence of more than 180 days is presumed to break continuity, whatever the reason. The "
                    "applicant must rebut it with evidence or wait. If it can't be rebutted, the earliest date without "
                    f"a presumption is {_mdy(refiling_date(ab, years, PRESUMPTION_DAYS))}.",
                    "Gather IRS transcripts, rent or mortgage records, pay statements, bank records, car registration "
                    "and insurance, and show that family stayed in the US and no job was taken abroad.", CONTINUOUS)
            elif NEAR_LIMIT_DAYS <= within:
                add("verify", "Continuous residence", path,
                    f"Trip {ab.index + 1}: {within} days abroad is close to the 180-day limit",
                    "One wrong date could push this over the presumption. The 150-day flag is our own heuristic, "
                    "not a USCIS number.", "Confirm both dates against passport stamps and the I-94 history.", CONTINUOUS)
        near = [ab for ab in absences if NEAR_LIMIT_DAYS <= _overlap(
            ab.first_day_abroad, ab.last_day_abroad, max(period_start, lpr), period_end) <= PRESUMPTION_DAYS]
        if len(near) >= 2:
            add("risk", "Continuous residence", "trips_outside_us",
                f"{len(near)} long trips just under the 6-month limit",
                "Officers also review repeated absences of under 6 months each, and the pattern can still break "
                "continuous residence. The count is our own heuristic.",
                "Prepare evidence of a maintained US home, job and family ties.", CONTINUOUS)
        for ab in absences:
            older = _overlap(ab.first_day_abroad, ab.last_day_abroad, lpr, period_start - timedelta(days=1))
            if ab.days >= BREAK_DAYS and older > 0 and ab.last_day_abroad < period_start:
                add("risk", "Continuous residence", f"trips_outside_us.{ab.index}",
                    f"Trip {ab.index + 1}: {ab.days} days abroad, before the statutory period",
                    "It no longer breaks continuous residence, but USCIS reviews the whole time since becoming a "
                    "resident and may ask whether residence was abandoned.",
                    "Prepare evidence of the intent to return and of continued US ties.", LPR)

    # --- physical presence ---------------------------------------------------------------
    present = abroad = None
    if years and lpr:
        present, abroad = presence_in_period(absences, filing, years, lpr)
        if filing >= (earliest_lpr or filing):
            if present < required:
                when = earliest_presence_date(absences, filing, years, required, lpr)
                add("critical", "Physical presence", "trips_outside_us",
                    f"Only {present} of the {required} required days in the US",
                    f"Over the {years} years before {_mdy(filing)}, the applicant was abroad for {abroad} days. "
                    "Departure and return days count as days in the US."
                    + (f" At the listed trips, the requirement is first met on {_mdy(when)}." if when else ""),
                    "Check the trip dates. Otherwise move the filing date.", PRESENCE)
            elif present - required < THIN_PRESENCE_MARGIN:
                add("risk", "Physical presence", "trips_outside_us",
                    f"Only {present - required} days above the physical presence minimum",
                    f"{present} days in the US against {required} required. A trip that was left off could tip this "
                    "over. The 30-day margin is our own heuristic.", "Confirm every trip against the I-94 history.",
                    PRESENCE)
            period_days = present + abroad
            if present >= required and period_days and abroad / period_days >= HIGH_ABROAD_SHARE:
                add("risk", "Physical presence", "trips_outside_us",
                    f"{round(100 * abroad / period_days)}% of the statutory period was spent abroad",
                    "The day count passes, but extended or frequent absences invite questions about whether a US home "
                    "was kept and residence abandoned. The 40% flag is our own heuristic.",
                    "Prepare evidence of US residence and ties.", LPR)

    # --- addresses -------------------------------------------------------------------------
    since = _parse(p.physical_address_since)
    periods: list[tuple[str, Address | None, date | None, date | None]] = [
        ("physical_address_since", p.physical_address, since, None)]
    for i, ap in enumerate(p.previous_addresses):
        periods.append((f"previous_addresses.{i}", ap.address, _parse(ap.date_from), _parse(ap.date_to)))

    tracks_history = basis not in (E.SPOUSE_QUALIFIED_EMPLOYMENT, E.MILITARY_HOSTILITIES)
    if tracks_history:
        if p.physical_address and not since:
            add("risk", "Address history", "physical_address_since", "Current address has no start date",
                "Gaps and the 3-month residence rule can't be checked without it.", None, _INSTR)
        for path, _, start, end in periods[1:]:
            if not start:
                add("risk", "Address history", path, "Previous address has no start date", "Part 4 needs dates for "
                    f"every address in the last {history_years} years.", None, _INSTR)
            elif not end:
                add("risk", "Address history", path, "Previous address has no end date",
                    "It reads as if the applicant still lives there, overlapping the current address.", None, _INSTR)
            elif end < start:
                add("critical", "Address history", path, "Address ends before it starts",
                    f"{_mdy(start)} to {_mdy(end)}.", "Correct the dates.")
        spans = sorted((s, e or filing, path) for path, _, s, e in periods if s and (e is None or e >= s))
        if spans:
            if spans[0][0] > history_start + timedelta(days=GAP_TOLERANCE):
                add("critical", "Address history", "previous_addresses",
                    f"Address history starts {_mdy(spans[0][0])}, short of the {history_years} years required",
                    f"Part 4 must cover {_mdy(history_start)} to the filing date, so "
                    f"{(spans[0][0] - history_start).days} days are unaccounted for. Unexplained time invites questions "
                    "about where the applicant was living.", "Add the earlier addresses.", _INSTR)
            reach, reach_path = spans[0][1], spans[0][2]
            for start, end, path in spans[1:]:
                gap = (start - reach).days - 1
                if gap > SMALL_GAP and start > history_start:
                    add("risk" if gap > GAP_TOLERANCE else "verify", "Address history", path,
                        f"{gap}-day gap in address history",
                        f"Nothing is listed from {_mdy(reach + timedelta(days=1))} to {_mdy(start - timedelta(days=1))}. "
                        "Part 4 asks for every location, and officers use it to test continuous residence.",
                        "Add where the applicant lived, including staying with family or abroad.", _INSTR)
                elif (overlap := (min(reach, end) - start).days + 1) > GAP_TOLERANCE:
                    add("risk", "Address history", path, f"Two addresses overlap by {overlap} days",
                        f"Both this address and the one at {reach_path.replace('_', ' ')} cover the same dates, but "
                        "residence means one principal dwelling.", "Correct the dates, or explain the overlap.", CONTINUOUS)
                if end > reach:
                    reach, reach_path = end, path

    # Foreign address that the trip list doesn't account for
    for path, addr, start, end in periods:
        if not addr or _is_us(addr) or not start:
            continue
        end = end or filing
        lo = max(start, history_start, lpr or start)
        if lo > end:
            continue
        span = (end - lo).days + 1
        uncovered = span - days_abroad(absences, lo, end)
        if uncovered > GAP_TOLERANCE:
            add("critical" if uncovered > PRESUMPTION_DAYS else "risk", "Address vs. trips", path,
                f"Address in {addr.country}, but {uncovered} of those days aren't covered by a trip",
                f"Part 4 shows a home abroad from {_mdy(lo)} to {_mdy(end)}, while Part 8 shows the applicant in the "
                "US for much of that time. Either the trips are incomplete or the address is wrong. An officer "
                "will read this as an undisclosed absence.",
                "Reconcile Parts 4 and 8. A real absence of this length also needs the continuous residence analysis.",
                CONTINUOUS)
    if p.physical_address and not _is_us(p.physical_address) and basis in REQUIREMENTS:
        add("critical", "Address vs. trips", "physical_address", "Current address is outside the US",
            "The applicant must reside in the US and in the filing state or district for 3 months before filing.",
            None, EARLY)

    # 3-month residence in the state
    start = _state_residence_start(p) if basis in REQUIREMENTS else None
    if start:
        state = (p.physical_address.state or "").upper()
        ready = _add_months(start, 3)
        if ready > filing:
            add("critical", "Address history", "physical_address_since",
                f"Under 3 months in {state} on the filing date",
                f"Living in {state} since {_mdy(start)} satisfies the 3-month rule on {_mdy(ready)}. A USCIS district can "
                "span states, and students may file where they attend school.",
                f"File on or after {_mdy(ready)}, or confirm that the earlier address is in the same district.", EARLY)

    # ZIP code against state
    for path, addr in (("physical_address", p.physical_address), ("mailing_address", p.mailing_address)):
        if addr and _is_us(addr) and addr.state and re.fullmatch(r"\d{5}", addr.zip_code or ""):
            if addr.state.upper() not in ZIP_FIRST_DIGIT[addr.zip_code[0]].split():
                add("risk", "Identity and details", f"{path}.zip_code", f"ZIP code {addr.zip_code} doesn't match {addr.state.upper()}",
                    "The address decides which field office has jurisdiction and where notices go.", "Correct the address.")

    # --- employment ------------------------------------------------------------------------
    if tracks_history:
        if not p.employment:
            add("critical", "Employment history", "employment", "No employment or school listed",
                f"Part 7 covers the last {history_years} years. Time without work must still be listed, for example "
                "as unemployed, retired or homemaker.", None, _INSTR)
        jobs = [(f"employment.{i}", j, _parse(j.date_from), _parse(j.date_to)) for i, j in enumerate(p.employment)]
        for path, j, start, end in jobs:
            if start and end and end < start:
                add("critical", "Employment history", path, "Job ends before it starts", f"{_mdy(start)} to {_mdy(end)}.",
                    "Correct the dates.")
            if not start and j.employer_or_school:
                add("risk", "Employment history", path, f"{j.employer_or_school} has no start date", "Part 7 needs dates.",
                    None, _INSTR)
            if start and dob and _add_years(dob, 14) > start:
                add("verify", "Employment history", path, "Job starts before the applicant turned 14",
                    f"Born {_mdy(dob)}, started {_mdy(start)}.", "Check both dates.")
        spans = sorted((s, e or filing, path) for path, _, s, e in jobs if s and (e is None or e >= s))
        if spans:
            if spans[0][0] > history_start + timedelta(days=GAP_TOLERANCE):
                add("risk", "Employment history", "employment",
                    f"Employment history starts {_mdy(spans[0][0])}, short of the {history_years} years required",
                    f"Part 7 must cover {_mdy(history_start)} onward, including school and time without work.",
                    "Add the earlier period.", _INSTR)
            reach = spans[0][1]
            for start, end, path in spans[1:]:
                gap = (start - reach).days - 1
                if gap > GAP_TOLERANCE and start > history_start:
                    add("risk", "Employment history", path, f"{gap}-day gap in employment history",
                        f"Nothing is listed from {_mdy(reach + timedelta(days=1))} to {_mdy(start - timedelta(days=1))}. "
                        "Officers often ask what the applicant did during gaps, and if the applicant was abroad.",
                        "List the period, for example as unemployed, or add the job.", _INSTR)
                reach = max(reach, end)
            if reach < filing - timedelta(days=GAP_TOLERANCE):
                add("risk", "Employment history", "employment.0", f"Nothing listed since {_mdy(reach)}",
                    "The most recent job has ended and nothing follows it.",
                    "Add a current entry, for example unemployed or retired.", _INSTR)

        for path, j, start, end in jobs:
            if not start:
                continue
            end = end or filing
            lo = max(start, history_start, lpr or start)
            if lo > end:
                continue
            foreign = (j.country or "").strip().casefold() not in {"", "united states", "usa", "us", "united states of america"}
            if foreign:
                uncovered = (end - lo).days + 1 - days_abroad(absences, lo, end)
                if uncovered > GAP_TOLERANCE:
                    add("risk", "Employment vs. trips", path,
                        f"Job in {j.country}, but {uncovered} of those days aren't covered by a trip",
                        "Part 7 shows work abroad while Part 8 shows the applicant in the US. Remote work for a foreign "
                        "employer is possible, but an officer will ask.",
                        "Reconcile Parts 7 and 8, and note remote work in Part 14.", CONTINUOUS)
                for ab in absences:
                    if ab.days > PRESUMPTION_DAYS and _overlap(ab.first_day_abroad, ab.last_day_abroad, lo, end):
                        add("risk", "Employment vs. trips", f"trips_outside_us.{ab.index}",
                            f"Job abroad during the long trip {ab.index + 1}",
                            f"Working abroad at {j.employer_or_school or 'this job'} undercuts rebutting the 6-month "
                            "presumption: USCIS looks at whether the applicant kept US work and took no job abroad.",
                            "Check whether N-470 applies (qualifying US employer abroad).", CONTINUOUS)
            elif re.fullmatch(r"[A-Za-z]{2}", j.state_or_province or ""):
                for addr_path, addr, s, e in periods:
                    if addr and _is_us(addr) and s and re.fullmatch(r"[A-Za-z]{2}", addr.state or "") \
                            and addr.state.upper() != j.state_or_province.upper() \
                            and _overlap(lo, end, s, e or filing) >= PRESUMPTION_DAYS:
                        add("verify", "Employment vs. address", path,
                            f"Worked in {j.state_or_province.upper()} while living in {addr.state.upper()}",
                            f"{j.employer_or_school or 'This job'} and {addr_path.replace('_', ' ')} overlap by "
                            f"{_overlap(lo, end, s, e or filing)} days. Remote work or a move may explain it; if so, "
                            "check that the actual dwelling is the one listed. The 180-day flag is our own heuristic.",
                            "Confirm where the applicant actually lived.", CONTINUOUS)
                        break

    # --- marriage -----------------------------------------------------------------------------
    status = p.marital_status.value if p.marital_status else None
    sp = p.spouse
    has_spouse = bool(sp and (sp.name.family_name or sp.date_of_marriage))
    if status == "single" and (has_spouse or (p.times_married or 0) > 0):
        add("critical", "Marriage", "marital_status", "Marked single, but a marriage is listed",
            "Marital status conflicts with Part 5. Single means never married.", "Correct whichever is wrong.", _INSTR)
    if status == "married" and p.times_married == 0:
        add("critical", "Marriage", "times_married", "Married, but 0 marriages listed", "The two answers conflict.",
            "Correct the count.", _INSTR)
    if status in ("divorced", "widowed", "annulled") and p.times_married == 0:
        add("critical", "Marriage", "times_married", f"Marked {status}, but 0 marriages listed", "The two answers conflict.",
            "Correct the count.", _INSTR)
    if (p.times_married or 0) >= 2 or (sp and (sp.times_married or 0) >= 2):
        add("verify", "Marriage", "times_married", "Prior marriages must be shown to have ended",
            "An undissolved earlier marriage makes the current one, and any benefit based on it, invalid.",
            "Collect divorce decrees, annulments or death certificates for both spouses' prior marriages.", _INSTR)
    if sp and married_on:
        sp_dob = _parse(sp.date_of_birth)
        if dob and married_on < _add_years(dob, 16):
            add("verify", "Marriage", "spouse.date_of_marriage", "Applicant was under 16 at the marriage date",
                f"Born {_mdy(dob)}, married {_mdy(married_on)}.", "Check both dates.")
        if sp_dob and married_on < _add_years(sp_dob, 16):
            add("verify", "Marriage", "spouse.date_of_marriage", "Spouse was under 16 at the marriage date",
                f"Spouse born {_mdy(sp_dob)}, married {_mdy(married_on)}.", "Check both dates.")
        if lpr and married_on <= lpr and (lpr - married_on).days < 730:
            add("risk", "Marriage", "date_became_permanent_resident",
                "Resident within 2 years of marrying: may be conditional",
                f"Married {_mdy(married_on)}, resident since {_mdy(lpr)}. If the green card came through this marriage "
                "and the category is CR-1, CR-6 or similar, the applicant is generally not eligible until the "
                "conditions are removed.", "Check the category on the green card and for an approved I-751.", LPR)
    if sp and sp.a_number and p.a_number and re.sub(r"\D", "", sp.a_number) == re.sub(r"\D", "", p.a_number):
        add("critical", "Marriage", "spouse.a_number", "Spouse has the applicant's A-Number",
            "A-Numbers are unique to each person.", "Correct the spouse's number.")
    if sp and sp.citizen_by_birth and sp.date_became_citizen:
        add("verify", "Marriage", "spouse.date_became_citizen", "Spouse is a citizen by birth, but has a naturalization date",
            "Only one can apply.", "Correct against the spouse's certificate.")

    if basis == E.SPOUSE_OF_CITIZEN:
        if status in ("divorced", "widowed", "annulled", "single"):
            add("critical", "Marriage", "marital_status", f"Filing as the spouse of a citizen, but marked {status}",
                "The applicant must stay married to the citizen until the oath. Divorce, annulment or the spouse's "
                "death ends eligibility on this basis, and remarrying doesn't restore it.",
                "Consider the general 5-year basis.", UNION)
        elif status == "separated":
            add("critical", "Marriage", "marital_status", "Separated while filing as the spouse of a citizen",
                "Legal separation means no marital union during the required period, even in a shared home. Informal "
                "separation is judged case by case.", "Consider the general 5-year basis.", UNION)
        if sp:
            if sp.is_us_citizen is False:
                add("critical", "Marriage", "spouse.is_us_citizen", "Spouse is not a US citizen",
                    "This basis needs a citizen spouse.", "Consider the general 5-year basis.", SPOUSE)
            if married_on and _add_years(married_on, 3) > filing:
                add("critical", "Marriage", "spouse.date_of_marriage", "Married under 3 years on the filing date",
                    f"The 3 years of marriage must be complete when filing, so the 90-day early filing window doesn't "
                    f"help. The earliest date on this basis is {_mdy(_add_years(married_on, 3))}.",
                    f"File on or after {_mdy(_add_years(married_on, 3))}.", _INSTR)
            elif not married_on:
                add("critical", "Marriage", "spouse.date_of_marriage", "No marriage date",
                    "The 3 years of marital union can't be checked.", None, SPOUSE)
            became = _parse(sp.date_became_citizen)
            if sp.is_us_citizen and not sp.citizen_by_birth:
                if not became:
                    add("risk", "Marriage", "spouse.date_became_citizen", "Unknown when the spouse became a citizen",
                        "The spouse must have been a citizen for 3 years on the filing date.",
                        "Get the date from the certificate of naturalization.", _INSTR)
                elif _add_years(became, 3) > filing:
                    add("critical", "Marriage", "spouse.date_became_citizen", "Spouse has been a citizen under 3 years",
                        f"Citizen since {_mdy(became)}, so the earliest date on this basis is "
                        f"{_mdy(_add_years(became, 3))}.", f"File on or after {_mdy(_add_years(became, 3))}, or use "
                        "the general 5-year basis.", SPOUSE)
        add("verify", "Marriage", "spouse", "Prove 3 years of living together",
            "The couple must actually have lived together for the 3 years before filing. Officers can compare both "
            "spouses' addresses and tax filings.",
            "Collect joint bank statements, leases or mortgages, insurance, children's birth certificates, and IRS "
            "transcripts for the past 3 years.", _INSTR)
    elif basis == E.GENERAL and lpr and sp and sp.is_us_citizen and status == "married" and married_on \
            and _add_years(lpr, 5) - timedelta(days=EARLY_FILING_DAYS) > filing \
            and _add_years(lpr, 3) - timedelta(days=EARLY_FILING_DAYS) <= filing and _add_years(married_on, 3) <= filing:
        add("info", "Filing timing", "answers.eligibility", "The 3-year spouse basis may allow filing sooner",
            "The applicant is too early for the 5-year rule, but married to a citizen for 3 years. It would also "
            "need 3 years of living together and a spouse who has been a citizen for 3 years.", None, SPOUSE)

    # --- children ---------------------------------------------------------------------------
    for i, c in enumerate(p.children):
        path = f"children.{i}"
        born = _parse(c.date_of_birth)
        if not born:
            add("risk", "Children", path, f"{c.full_name or 'Child'}: no date of birth", "Part 6 needs it.", None, _INSTR)
            continue
        if born > filing:
            add("critical", "Children", path, f"{c.full_name or 'Child'}: birth date is in the future", _mdy(born), "Correct the date.")
        elif dob and born < _add_years(dob, 12) and (c.relationship or "").startswith("biological"):
            add("verify", "Children", path, f"{c.full_name or 'Child'}: birth date doesn't fit the applicant's age",
                f"Applicant born {_mdy(dob)}, biological child born {_mdy(born)}.", "Check both dates.")
        if (c.residence or "").startswith("does not") and _add_years(born, 18) > filing:
            add("risk", "Children", path, f"{c.full_name or 'Child'} doesn't live with the applicant",
                "Failing to support dependents during the statutory period bars good moral character unless there are "
                "extenuating circumstances, even with no court order.",
                "Collect proof of support, such as court orders and payment records.", CONDITIONAL_BARS)

    # --- identity ---------------------------------------------------------------------------
    if status in ("married", "divorced", "widowed") and not p.other_names and sp and sp.name.family_name \
            and p.name.family_name and sp.name.family_name.casefold() == p.name.family_name.casefold():
        add("verify", "Identity and details", "other_names", "Shares the spouse's surname, but no other names are listed",
            "If the applicant took the name at marriage, the maiden name belongs in Part 2. Omitted names can also "
            "hide records from background checks.", "Add every name used, including maiden names.", _INSTR)
    digits = re.sub(r"\D", "", p.ssn or "")
    if len(digits) == 9 and (digits[:3] in ("000", "666") or digits[0] == "9" or digits[3:5] == "00" or digits[5:] == "0000"):
        add("risk", "Identity and details", "ssn", "This isn't a valid SSN pattern",
            "Numbers starting with 9 are usually ITINs, not Social Security numbers.",
            "Check the Social Security card, and whether the applicant has an SSN at all.")
    us_names = {"united states", "usa", "us", "united states of america"}
    if (p.country_of_citizenship or "").strip().casefold() in us_names:
        add("critical", "Identity and details", "country_of_citizenship", "Citizenship is listed as the United States",
            "An applicant for naturalization is not yet a citizen. This may also read as a false claim to citizenship.",
            "List the current country of citizenship.", _INSTR)
    if (p.country_of_birth or "").strip().casefold() in us_names:
        add("verify", "Identity and details", "country_of_birth", "Born in the United States?",
            "Someone born in the US is generally already a citizen and doesn't file an N-400.", "Check the birth record.")
    if p.height_feet is not None and not 3 <= p.height_feet <= 7:
        add("verify", "Identity and details", "height_feet", "Unusual height", f"{p.height_feet} feet.", "Check for a typing error.")

    # --- Selective Service ------------------------------------------------------------------
    if p.sex and p.sex.value == "M" and dob and lpr and lpr < _add_years(dob, 26):
        age = (filing - dob).days // 365.25
        cutoff = 29 if basis == E.SPOUSE_OF_CITIZEN else 31
        if age < 26:
            add("risk", "Selective Service", "sex", "Must be registered with Selective Service before filing",
                "Almost all men living in the US between 18 and 26 must register, immigrants included. Under 26, "
                "an unregistered applicant is generally ineligible until registered.",
                "Register at sss.gov first, then answer Part 9 items 22.a to 22.c.", ATTACHMENT)
        elif age < cutoff:
            add("risk", "Selective Service", "sex", "Confirm Selective Service registration",
                f"The applicant was a resident before turning 26 and is now under {cutoff}. Without registration, they "
                "may be ineligible unless the failure was not knowing or willful.",
                "Check at sss.gov. If unregistered, explain why in Part 14 and attach a status information letter.", _INSTR)
        else:
            add("info", "Selective Service", "sex", "Selective Service: no letter needed at this age",
                f"At {cutoff} or older, the instructions need no statement or status letter, even without registration. "
                "Still answer Part 9 items 22.a to 22.c accurately.", None, _INSTR)

    # --- taxes tied to time abroad ------------------------------------------------------------
    if any(ab.days > PRESUMPTION_DAYS for ab in absences) or any(addr and not _is_us(addr) for _, addr, _, _ in periods):
        add("risk", "Taxes", "trips_outside_us", "Check how taxes were filed during time abroad",
            "Claiming nonresident status on a tax return, or skipping returns for that reason, creates a presumption "
            "that permanent residence was abandoned.",
            "Get IRS transcripts for the statutory period and look for Form 1040-NR. Bring them to the interview.", CONTINUOUS)

    # --- English and civics exceptions: helpful, and easy to miss -----------------------------
    if dob and lpr:
        exceptions = [("50/20", 50, 20), ("55/15", 55, 15), ("65/20", 65, 20)]
        for label, age_needed, lpr_years in exceptions:
            met_on = max(_add_years(dob, age_needed), _add_years(lpr, lpr_years))
            detail = (f"Requires age {age_needed} and {lpr_years} years as a resident, both on the filing date. "
                      + ("The English test is waived." if label != "65/20" else
                         "The English test is waived and the civics test is simplified."))
            if met_on <= filing:
                add("info", "Exceptions", "date_of_birth", f"Qualifies for the {label} exception", detail, None, _INSTR)
            elif (met_on - filing).days <= 180:
                add("info", "Exceptions", "date_of_birth", f"Would qualify for the {label} exception on {_mdy(met_on)}",
                    detail + " Filing early doesn't count: these must be met at filing.", None, _INSTR)

    # --- answers and records from outside the form ------------------------------------------
    findings.extend(n400_screening.findings(a.screening))
    travel = compare(p.trips_outside_us, crossings, filing, history_years) if crossings else None
    if travel:
        findings.extend(travel["findings"])

    order = {"critical": 0, "risk": 1, "verify": 2, "info": 3}
    findings.sort(key=lambda f: order[f["severity"]])

    return {
        "filing_date": filing.isoformat(),
        "complete": bool(basis and lpr and dob and p.physical_address),
        "metrics": {
            "statutory_years": years,
            "days_required": required,
            "days_present": present,
            "days_abroad": abroad,
            "longest_absence_days": max((
                _overlap(ab.first_day_abroad, ab.last_day_abroad, max(_add_years(filing, -years), lpr),
                         filing - timedelta(days=1)) if years and lpr else ab.days
                for ab in absences), default=None),
            "earliest_filing_date": earliest_lpr.isoformat() if earliest_lpr else None,
        },
        "findings": findings,
        "questions": _questions(p, basis),
        "screening": n400_screening.summary(a.screening),
        "travel": travel,
    }


def _questions(p: Profile, basis: E | None) -> list[dict]:
    """Facts the form data can't show, but that decide many cases. The Part 9 screening covers arrests, taxes and voting."""

    def q(topic: str, question: str, why: str, authority: tuple[str, str], client: str | None = None) -> dict:
        return {"topic": topic, "question": question, "why": why, "client_question": client,
                "authority": {"label": authority[0], "url": authority[1]}}

    questions = [
        q("Conduct", "Any reckless or repeated traffic infractions, or benefit overpayments?",
          "Since August 2025 officers weigh the whole picture, including lawful but irresponsible behavior, and credit "
          "rehabilitation such as paying what's owed.", GMC_MEMO),
        q("Status", "Has the applicant ever signed Form I-407 giving up residence?",
          "Abandonment makes the applicant ineligible.", LPR),
        q("How the green card was obtained", "Was every fact true when the green card was granted (marital status, children, prior history)?",
          "The officer reviews the original grant. A green card obtained by mistake or fraud bars naturalization even "
          "when the applicant wasn't at fault, and filing can lead to removal proceedings.", LPR),
        q("Positive evidence", "What shows community ties: volunteering, caregiving, education, steady work, taxes paid?",
          "Since August 2025 officers must weigh positive attributes, not just the absence of wrongdoing.", GMC_MEMO,
          "Do you volunteer, care for family members, or take part in your community? Please tell us about it."),
    ]
    if basis == E.SPOUSE_OF_CITIZEN:
        questions.insert(0, q("Living together", "Has the couple lived together for the full 3 years, with no separation?",
                              "Only armed-forces service or required work travel excuses living apart. Incarceration doesn't.", UNION,
                              "Have you and your spouse lived together for the past 3 years without any separation?"))
    return questions
