from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import main
from app.consolidate import empty_profile
from app.forms.n400 import Eligibility, N400Answers
from app.forms.n400_analysis import Absence, analyze, days_abroad, presence_in_period, refiling_date
from app.schema import MaritalStatus, Sex, Trip

from .fixtures import sample_answers, sample_profile

TODAY = date(2026, 11, 3)
GENERAL = N400Answers(eligibility=Eligibility.GENERAL)


def titles(result, severity=None):
    return [f["title"] for f in result["findings"] if severity in (None, f["severity"])]


def has(result, severity, text):
    return any(text in t for t in titles(result, severity))


def set_trips(p, *trips):
    p.trips_outside_us = [Trip(date_left_us=l, date_returned_us=r, countries="Mexico") for l, r in trips]


def test_clean_case_has_no_critical_findings():
    r = analyze(sample_profile(), sample_answers(), today=TODAY)
    assert titles(r, "critical") == []
    assert r["metrics"]["days_required"] == 548
    assert r["complete"]


def test_refiling_dates_match_the_policy_manual_example():
    # 12 USCIS-PM D.3: left 01/01/2010, back 01/02/2011 is 365 days abroad under the 5-year rule.
    ab = Absence(0, date(2010, 1, 1), date(2011, 1, 2))
    assert ab.days == 365
    assert refiling_date(ab, 5, 364) == date(2015, 1, 3)
    assert refiling_date(ab, 5, 180) == date(2015, 7, 6)


def test_departure_and_return_days_count_as_present():
    ab = Absence(0, date(2024, 1, 1), date(2024, 1, 11))
    assert ab.days == 9
    assert days_abroad([ab], date(2024, 1, 1), date(2024, 12, 31)) == 9
    both = [ab, Absence(1, date(2024, 1, 5), date(2024, 1, 15))]
    assert days_abroad(both, date(2024, 1, 1), date(2024, 12, 31)) == 13


def test_absence_thresholds_are_exact():
    p = sample_profile()
    set_trips(p, ("2024-01-01", "2024-06-30"))  # 180 days abroad: no presumption
    r = analyze(p, GENERAL, today=TODAY)
    assert not has(r, "critical", "presumed to break") and has(r, "verify", "close to the 180-day limit")
    set_trips(p, ("2024-01-01", "2024-07-01"))  # 181 days
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "181 days abroad is presumed to break")
    set_trips(p, ("2023-01-01", "2024-01-01"))  # 364 days: still only a presumption
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "364 days abroad is presumed to break")
    set_trips(p, ("2023-01-01", "2024-01-02"))  # 365 days
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "365 days abroad breaks continuous residence")


def test_old_absence_outside_the_period_is_not_a_break_but_is_noted():
    p = sample_profile()
    set_trips(p, ("2019-07-01", "2020-08-01"))  # over a year, ending more than 5 years before filing
    r = analyze(p, GENERAL, today=date(2026, 8, 2))
    assert not has(r, "critical", "breaks continuous residence")
    assert has(r, "risk", "before the statutory period")


def test_longest_trip_metric_only_counts_the_statutory_period():
    p = sample_profile()
    set_trips(p, ("2024-01-01", "2024-09-01"))
    assert analyze(p, GENERAL, today=TODAY)["metrics"]["longest_absence_days"] == 243
    later = N400Answers(eligibility=Eligibility.GENERAL, planned_filing_date="2030-01-01")
    assert analyze(p, later, today=TODAY)["metrics"]["longest_absence_days"] == 0


def test_repeated_near_limit_trips_are_flagged_even_when_the_count_passes():
    p = sample_profile()
    set_trips(p, ("2024-01-01", "2024-06-29"), ("2025-01-01", "2025-06-29"))  # 178 days each
    r = analyze(p, GENERAL, today=TODAY)
    assert has(r, "risk", "2 long trips just under the 6-month limit")
    assert not has(r, "critical", "required days")


def test_physical_presence_shortfall_gives_the_date_it_is_met():
    p = sample_profile()
    set_trips(p, ("2021-12-01", "2022-05-25"), ("2022-06-01", "2022-11-25"), ("2022-12-01", "2023-05-25"),
              ("2023-06-01", "2023-11-25"), ("2023-12-01", "2024-05-25"), ("2024-06-01", "2024-11-25"))
    absences = [Absence(i, date.fromisoformat(t.date_left_us), date.fromisoformat(t.date_returned_us))
                for i, t in enumerate(p.trips_outside_us)]
    present, abroad = presence_in_period(absences, TODAY, 5, date(2019, 6, 3))
    assert present < 913 and present + abroad == 1826
    r = analyze(p, GENERAL, today=TODAY)
    shortfall = next(f for f in r["findings"] if f"Only {present} of the 913 required days" in f["title"])
    assert shortfall["severity"] == "critical" and "first met on" in shortfall["detail"]
    assert r["metrics"]["days_present"] == present


def test_presence_margin_is_flagged_when_thin():
    p = sample_profile()
    trips, start = [], date(2021, 12, 1)
    for days in (170, 170, 170, 170, 170, 53):  # 903 days abroad: 923 present, 10 above the minimum
        back = start + timedelta(days=days + 1)
        trips.append((start.isoformat(), back.isoformat()))
        start = back + timedelta(days=3)
    set_trips(p, *trips)
    r = analyze(p, GENERAL, today=TODAY)
    assert r["metrics"]["days_present"] == 923
    assert has(r, "risk", "Only 10 days above the physical presence minimum")


def test_filing_date_is_what_gets_analyzed():
    p = sample_profile()
    p.date_became_permanent_resident = "2022-01-10"
    r = analyze(p, N400Answers(eligibility=Eligibility.GENERAL, planned_filing_date="2026-10-11"), today=TODAY)
    assert r["filing_date"] == "2026-10-11" and has(r, "critical", "Filing too early")
    assert r["metrics"]["earliest_filing_date"] == "2026-10-12"  # 90 days before 01/10/2027
    r = analyze(p, N400Answers(eligibility=Eligibility.GENERAL, planned_filing_date="2026-10-12"), today=TODAY)
    assert not has(r, None, "Filing too early") and has(r, "info", "90-day early filing")


def test_address_gap_overlap_and_short_history():
    p = sample_profile()
    assert not has(analyze(p, GENERAL, today=TODAY), None, "gap in address")
    p.previous_addresses[0].date_to = "2022-03-31"  # 4 months unaccounted for
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "122-day gap in address history")
    p.previous_addresses[0].date_to = "2023-03-31"
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "Two addresses overlap")
    p.previous_addresses[0].date_to = "2022-07-31"
    p.previous_addresses[0].date_from = "2022-01-01"
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "short of the 5 years required")


def test_history_period_follows_the_basis_of_eligibility():
    p = sample_profile()
    p.previous_addresses = []
    p.physical_address_since = "2023-06-01"  # 3 years 5 months
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "short of the 5 years")
    assert not has(analyze(p, sample_answers(), today=TODAY), None, "short of the")


def test_foreign_address_must_be_explained_by_trips():
    p = sample_profile()
    p.previous_addresses[0].date_to = "2021-12-31"
    extra = p.previous_addresses[0].model_copy(deep=True)
    extra.address.country, extra.address.city, extra.address.state = "Mexico", "Monterrey", None
    extra.date_from, extra.date_to = "2022-01-01", "2022-07-31"
    p.previous_addresses.append(extra)
    r = analyze(p, GENERAL, today=TODAY)
    assert has(r, "critical", "Address in Mexico")
    assert has(r, "risk", "taxes were filed")
    set_trips(p, ("2021-12-31", "2022-08-01"))
    assert not has(analyze(p, GENERAL, today=TODAY), None, "Address in Mexico")


def test_three_month_state_rule_counts_earlier_addresses_in_the_same_state():
    p = sample_profile()
    p.physical_address_since = "2026-09-01"
    p.previous_addresses[0].date_to = "2026-08-31"
    assert not has(analyze(p, GENERAL, today=TODAY), None, "Under 3 months")  # moved within Texas
    p.previous_addresses[0].address.state = "CA"
    r = analyze(p, GENERAL, today=TODAY)
    f = next(f for f in r["findings"] if "Under 3 months in TX" in f["title"])
    assert "12/01/2026" in f["detail"]


def test_employment_checks():
    p = sample_profile()
    p.employment[1].date_to = "2021-08-15"
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "gap in employment history")
    p = sample_profile()
    p.employment[0].country = "Canada"
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "Job in Canada")
    p = sample_profile()
    p.employment[0].state_or_province = "NY"
    assert has(analyze(p, GENERAL, today=TODAY), "verify", "Worked in NY while living in TX")


def test_spouse_basis_rules():
    p = sample_profile()
    p.spouse.date_of_marriage = "2025-01-15"
    assert has(analyze(p, sample_answers(), today=TODAY), "critical", "Married under 3 years")
    p = sample_profile()
    p.spouse.citizen_by_birth = False
    p.spouse.date_became_citizen = "2024-05-01"
    assert has(analyze(p, sample_answers(), today=TODAY), "critical", "citizen under 3 years")
    p.spouse.date_became_citizen = None
    assert has(analyze(p, sample_answers(), today=TODAY), "risk", "Unknown when the spouse became a citizen")
    p = sample_profile()
    p.marital_status = MaritalStatus.DIVORCED
    assert has(analyze(p, sample_answers(), today=TODAY), "critical", "marked divorced")
    p.marital_status = MaritalStatus.SEPARATED
    assert has(analyze(p, sample_answers(), today=TODAY), "critical", "Separated while filing")


def test_marriage_consistency_and_conditional_residence():
    p = sample_profile()
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "may be conditional")
    p.marital_status = MaritalStatus.SINGLE
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "Marked single")
    p = sample_profile()
    p.spouse.a_number = p.a_number
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "Spouse has the applicant's A-Number")
    p = sample_profile()
    p.other_names = []
    assert has(analyze(p, GENERAL, today=TODAY), "verify", "Shares the spouse's surname")


def test_selective_service_by_age():
    p = sample_profile()
    p.sex = Sex.M
    p.spouse = None
    p.marital_status = MaritalStatus.SINGLE
    p.date_of_birth = "2002-01-01"  # 24, resident since 2019
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "before filing")
    p.date_of_birth = "1998-01-01"  # 28
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "Confirm Selective Service")
    # 30 years old: still in the window on the 5-year basis, past it on the spouse basis
    assert has(analyze(p, GENERAL, today=date(2028, 1, 15)), "risk", "Confirm Selective Service")
    assert not has(analyze(p, sample_answers(), today=date(2028, 1, 15)), "risk", "Confirm Selective Service")
    p.date_of_birth = "1985-01-01"  # became a resident after 26
    assert not has(analyze(p, GENERAL, today=TODAY), None, "Selective Service")
    p.sex = Sex.F
    p.date_of_birth = "1998-01-01"
    assert not has(analyze(p, GENERAL, today=TODAY), None, "Selective Service")


def test_english_exceptions():
    p = sample_profile()
    p.date_became_permanent_resident = "2005-01-01"
    p.date_of_birth = "1970-01-01"
    assert has(analyze(p, GENERAL, today=TODAY), "info", "Qualifies for the 50/20")
    p.date_of_birth = "1976-12-01"  # turns 50 within a month
    assert has(analyze(p, GENERAL, today=TODAY), "info", "Would qualify for the 50/20")


def test_identity_red_flags():
    p = sample_profile()
    p.ssn = "912-70-1234"
    p.country_of_citizenship = "United States"
    p.physical_address.zip_code = "10001"
    r = analyze(p, GENERAL, today=TODAY)
    assert has(r, "risk", "isn't a valid SSN")
    assert has(r, "critical", "Citizenship is listed as the United States")
    assert has(r, "risk", "doesn't match TX")


def test_child_not_living_with_applicant_needs_support_evidence():
    p = sample_profile()
    p.children[0].residence = "does not reside with me"
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "doesn't live with the applicant")


def test_bad_or_missing_trip_dates():
    p = sample_profile()
    p.trips_outside_us[0].date_returned_us = None
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "no return date")
    p.trips_outside_us[0].date_returned_us = "2020-01-01"
    assert has(analyze(p, GENERAL, today=TODAY), "critical", "returns before it departs")
    set_trips(p, ("2024-01-01", "2024-02-01"), ("2024-01-15", "2024-03-01"))
    assert has(analyze(p, GENERAL, today=TODAY), "risk", "overlap")


def test_empty_profile_does_not_crash_and_questions_cite_sources():
    assert analyze(empty_profile(), N400Answers(), today=TODAY)["complete"] is False
    r = analyze(sample_profile(), sample_answers(), today=TODAY)
    assert r["questions"][0]["topic"] == "Living together"
    assert all(q["authority"]["url"].startswith("https://") for q in r["questions"])


def test_api_analyze():
    body = {"profile": sample_profile().model_dump(mode="json"), "answers": sample_answers().model_dump(mode="json")}
    r = TestClient(main.app).post("/api/forms/n-400/analyze", json=body)
    assert r.status_code == 200 and r.json()["metrics"]["days_required"] == 548


LONG_TRIP = ("2025-01-10", "2025-11-20")  # 313 days abroad


def _trip_flags(trip, answers=None, lpr=None):
    p = empty_profile()
    set_trips(p, trip)
    p.date_became_permanent_resident = lpr
    return analyze(p, answers or N400Answers(), today=TODAY)


def test_long_trip_is_flagged_before_basis_and_resident_date_are_set():
    for answers, lpr in ((None, None), (GENERAL, None), (None, "2015-01-01")):
        r = _trip_flags(LONG_TRIP, answers, lpr)
        assert has(r, "risk", "313 days abroad is presumed to break continuous residence (provisional)")


def test_provisional_flag_names_what_is_missing():
    detail = lambda r: next(f["detail"] for f in r["findings"] if "provisional" in f["title"])
    assert "basis of eligibility and resident date" in detail(_trip_flags(LONG_TRIP))
    assert "until you enter the resident date" in detail(_trip_flags(LONG_TRIP, GENERAL))
    assert "until you enter the basis of eligibility" in detail(_trip_flags(LONG_TRIP, lpr="2015-01-01"))


def test_provisional_flag_gives_way_to_the_exact_result():
    r = _trip_flags(LONG_TRIP, GENERAL, "2015-01-01")
    assert has(r, "critical", "313 days abroad is presumed to break")
    assert not any("provisional" in t for t in titles(r))


def test_year_long_trip_gets_the_stronger_provisional_flag():
    assert has(_trip_flags(("2024-06-01", "2025-08-01")), "risk", "days abroad breaks continuous residence (provisional)")


def test_provisional_flag_stays_quiet_when_it_cannot_apply():
    quiet = lambda r: not any("provisional" in t for t in titles(r))
    assert quiet(_trip_flags(("2025-01-10", "2025-06-30")))  # 170 days: not over the limit
    assert quiet(_trip_flags(("2019-01-10", "2019-11-20")))  # older than any statutory period
    assert quiet(_trip_flags(LONG_TRIP, lpr="2026-01-01"))  # before becoming a resident
    assert quiet(_trip_flags(LONG_TRIP, N400Answers(eligibility=Eligibility.MILITARY_ONE_YEAR)))  # no day-count rule
    spouse = N400Answers(eligibility=Eligibility.SPOUSE_OF_CITIZEN)
    old = ("2022-01-10", "2022-11-20")  # about 4 years ago
    assert quiet(_trip_flags(old, spouse))  # outside the 3-year period
    assert not quiet(_trip_flags(old))  # with no basis, the 5-year assumption still warns
