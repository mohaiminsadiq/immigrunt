"""Evidence checklist: what to collect for this particular case.

Items come from the "Required Evidence" sections of the N-400 Instructions (01/20/25) and are
triggered by the facts of the case. Whether something has been collected is judged by document
type only: this module can't tell whose document it is, so the UI lets the reviewer correct it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..schema import DocumentType as D, Profile
from . import n400_screening as screening
from .n400 import Eligibility as E, N400Answers
from .n400_analysis import GMC_MEMO, PRESUMPTION_DAYS, REQUIREMENTS, _INSTR, _add_years, _overlap, _parse, absences_from

PRIVATE_GROUP = "Part 9"  # items here would reveal a Part 9 answer: for the attorney, not for a client message
STAMP_PAGES = "passport_stamps"  # uploaded through the travel check; a passport's ID page shows no stamps


@dataclass(frozen=True)
class Need:
    id: str
    group: str
    title: str
    why: str
    requirement: str = "required"  # or "recommended"
    matches: tuple[D | str, ...] = ()
    authority: tuple[str, str] = _INSTR


def _needs(p: Profile, a: N400Answers, today: date) -> list[Need]:
    filing = _parse(a.planned_filing_date) or today
    needs: list[Need] = []
    add = needs.append
    basis = a.eligibility
    answers = a.screening

    if p.other_names or (a.legal_name_change and any(a.legal_name_change.model_dump().values())):
        add(Need("name_change", "Identity", "Documents for each name change",
                 "If the applicant's name changed, the instructions ask for the marriage certificate, divorce decree or "
                 "court order.", "required" if p.other_names else "recommended",
                 (D.MARRIAGE_CERTIFICATE, D.DIVORCE_DECREE)))

    if basis == E.SPOUSE_OF_CITIZEN:
        add(Need("spouse_citizenship", "Marriage to a citizen", "Proof the spouse has been a citizen for 3 years",
                 "U.S. birth certificate, Certificate of Naturalization or Citizenship, FS-240, or U.S. passport page.",
                 "required", (D.BIRTH_CERTIFICATE,)))
        add(Need("marriage_certificate", "Marriage to a citizen", "Current marriage certificate",
                 "Required when applying based on marriage to a citizen.", "required", (D.MARRIAGE_CERTIFICATE,)))
        if (p.times_married or 0) > 1 or (p.spouse and (p.spouse.times_married or 0) > 1):
            add(Need("prior_marriages", "Marriage to a citizen", "Divorce, annulment or death records for prior marriages",
                     "Shows that each earlier marriage, of either spouse, ended.", "required", (D.DIVORCE_DECREE,)))
        add(Need("marital_union", "Marriage to a citizen", "Proof of living together for 3 years",
                 "Joint bank or credit card statements, leases or mortgages, insurance, or IRS transcripts for both "
                 "spouses for the past 3 years.", "required", (D.TAX_RETURN, D.LEASE_OR_UTILITY)))
        if p.children:
            add(Need("children_birth", "Marriage to a citizen", "Birth certificates or adoption decrees for children of the marriage",
                     "One of the instructions' examples of marital union.", "recommended", (D.BIRTH_CERTIFICATE,)))

    if basis == E.SPOUSE_QUALIFIED_EMPLOYMENT:
        add(Need("spouse_citizenship", "Spouse abroad", "Proof the spouse is a citizen",
                 "U.S. birth certificate, Certificate of Naturalization or Citizenship, FS-240, or U.S. passport page.",
                 "required", (D.BIRTH_CERTIFICATE,)))
        add(Need("qualified_employment", "Spouse abroad", "Proof of the spouse's qualified employment abroad",
                 "Required for this basis of eligibility.", "required", (D.EMPLOYMENT_LETTER,)))

    if basis in (E.MILITARY_HOSTILITIES, E.MILITARY_ONE_YEAR):
        add(Need("n426", "Military", "Completed Form N-426",
                 "Current members applying through military service must submit an original or copy.", "required"))

    if a.disability_exception:
        add(Need("n648", "Disability exception", "Completed Form N-648",
                 "Must be filed with the N-400 when requesting a disability exception (Part 2, item 11)."))

    # Long trips: the instructions' list for absences of more than 6 months but less than 1 year.
    absences = absences_from(p)
    years = REQUIREMENTS.get(basis, (5, None))[0]
    start = _add_years(filing, -years)
    lpr = _parse(p.date_became_permanent_resident)
    if lpr:
        start = max(start, lpr)
    within = [_overlap(x.first_day_abroad, x.last_day_abroad, start, filing) for x in absences]
    if any(n > PRESUMPTION_DAYS for n in within):
        why = f"For a trip over 6 months, shows continuous residence was kept during the absence. Longest here: {max(within)} days."
        group = "Long trip abroad"
        add(Need("trip_transcripts", group, f"IRS tax transcripts for the last {years} years", why, "required", (D.TAX_RETURN,)))
        add(Need("trip_housing_pay", group, "Rent or mortgage statements, or pay statements", why, "required",
                 (D.LEASE_OR_UTILITY, D.PAY_STUB_OR_W2)))
        add(Need("trip_bank_car", group, "Bank or loan statements, car registration and insurance", why, "recommended"))
        add(Need("trip_passport", group, "Passport pages with entry and exit stamps", why, "recommended", (STAMP_PAGES,)))
        if any(n >= 365 for n in within):
            add(Need("n470", group, "Approved Form N-470, if there is one",
                     "An absence of a year or more breaks continuous residence unless Form N-470 was approved."))
    if absences:
        add(Need("i94", "Travel", "CBP I-94 travel history",
                 "Lets you check the trips against CBP's records before an officer does. This is our recommendation, not "
                 "a form requirement.", "recommended", (D.I94,)))

    # Dependents
    apart = [c for c in p.children if c.residence and "with me" not in c.residence.lower()]
    if apart or screening.is_flagged(answers, "17g"):
        add(Need("support", "Dependents" if apart else PRIVATE_GROUP, "Proof of child or spousal support",
                 "Cancelled checks, money order receipts, court or agency payment records, wage garnishment records, or a "
                 "notarized letter from the caregiver, and any court order."))

    # What the Part 9 answers call for
    if screening.is_flagged(answers, "3"):
        add(Need("taxes", PRIVATE_GROUP, "IRS transcripts, signed payment agreement and repayment status",
                 "Required when taxes are overdue (Part 9, item 3).", "required", (D.TAX_RETURN,)))
    if screening.is_flagged(answers, "15a") or screening.is_flagged(answers, "15b"):
        add(Need("criminal", PRIVATE_GROUP, "Arrest reports, charging documents, court dispositions and sentencing records",
                 "Bring originals or court-certified copies to the interview. If a record no longer exists, get an official "
                 "statement saying so. Includes sealed, expunged or pardoned matters."))
    if screening.is_flagged(answers, "16"):
        add(Need("sentence_done", PRIVATE_GROUP, "Proof the sentence, probation or parole has ended",
                 "USCIS won't approve an application while any of these is still running."))
    if screening.is_flagged(answers, "20") or screening.is_flagged(answers, "21"):
        add(Need("removal", PRIVATE_GROUP, "Records of the removal or proceedings",
                 "The form needs the name, port of entry and reason. The Notice to Appear and final order support them.",
                 "recommended", (D.USCIS_NOTICE,)))
    if screening.is_flagged(answers, "22"):
        add(Need("selective_service", PRIVATE_GROUP, "Selective Service status letter and a statement of reasons",
                 "Depends on age: see the Part 9 screening item."))

    add(Need("positive", "Good moral character", "Evidence of community ties",
             "Volunteering, caregiving, education, steady work and taxes paid. Since August 2025 officers must weigh "
             "positive attributes too.", "recommended", (D.TAX_RETURN, D.EMPLOYMENT_LETTER), GMC_MEMO))
    return needs


def checklist(p: Profile, a: N400Answers, documents: list[dict], today: date | None = None,
              overrides: dict[str, bool] | None = None) -> dict:
    """documents: [{"filename", "document_type"}] for what has been uploaded and read so far.
    overrides: item id -> collected or not, where the reviewer corrected the automatic match."""
    overrides = overrides or {}
    items = []
    for need in _needs(p, a, today or date.today()):
        wanted = {m.value if isinstance(m, D) else m for m in need.matches}
        files = sorted({d["filename"] for d in documents if d.get("document_type") in wanted})
        items.append({
            "id": need.id, "group": need.group, "title": need.title, "why": need.why, "requirement": need.requirement,
            "status": "have" if overrides.get(need.id, bool(files)) else "missing", "files": files,
            "overridden": need.id in overrides,
            "authority": {"label": need.authority[0], "url": need.authority[1]},
        })
    return {"items": items}
