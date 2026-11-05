"""Part 9 risk screening: the attorney records what the applicant said, and sees what it could mean.

These answers are sworn and belong to the applicant, so they are NEVER written to the PDF
(`n400.build_fields` does not read them). A flag here is a prompt for attorney judgment, not a
conclusion about eligibility.

Question numbers and wording follow Form N-400 (Edition 01/20/25), Part 9. Closely related
sub-items (for example 6.a to 6.c) are asked together. Severity is our own triage.
"""

from __future__ import annotations

from dataclasses import dataclass

_PM = "https://www.uscis.gov/policy-manual/volume-12-"
INSTRUCTIONS = ("N-400 Instructions (01/20/25), Part 9", "https://www.uscis.gov/sites/default/files/document/forms/n-400instr.pdf")
CONDITIONAL_BARS = ("12 USCIS-PM F.5", _PM + "part-f-chapter-5")
VOTING = ("USCIS PA-2025-20 (Aug. 29, 2025)",
          "https://www.uscis.gov/sites/default/files/document/policy-manual-updates/20250829-VoterRegistrationGMC.pdf")


@dataclass(frozen=True)
class Item:
    id: str  # no dots: it is part of a dotted path in the UI
    number: str  # as printed on the form
    group: str
    question: str
    severity: str  # when the answer is the risky one
    why: str
    action: str
    authority: tuple[str, str] = INSTRUCTIONS
    risky_answer: str = "yes"


_MORAL = "Citizenship, voting and taxes"
_SECURITY = "Organizations, violence and armed groups"
_CRIME = "Crimes and offenses"
_CONDUCT = "Conduct"
_TRUTH = "Truthfulness and removal"
_MILITARY = "Selective Service and military"

ITEMS: tuple[Item, ...] = (
    Item("1", "1", _MORAL, "Ever claimed to be a U.S. citizen, in writing or any other way?", "critical",
         "A false claim can make the applicant ineligible. Since August 2025 USCIS issues a Notice to Appear for false "
         "citizenship claims and unlawful voting, and generally denies the N-400 while removal is pending.",
         "Find out where and when (I-9, loan, benefits, voter form) before anything is filed.", VOTING),
    Item("2", "2", _MORAL, "Ever registered to vote or voted in a Federal, state or local U.S. election?", "critical",
         "Unlawful voting can make the applicant ineligible and carries removal risk. Voting only in a local election "
         "where non-citizens are eligible may be answered No.",
         "Get the registration form and voting record. Check whether it contained a citizenship claim.", VOTING),
    Item("3", "3", _MORAL, "Currently owe any overdue Federal, state or local taxes?", "risk",
         "Failing to pay taxes as required can show a lack of good moral character.",
         "Get IRS transcripts, a signed payment agreement, and the repayment status."),
    Item("4", "4", _MORAL, "Since becoming a resident, ever called themself a \"nonresident alien\" on a tax return, or not "
         "filed because they considered themself a nonresident?", "risk",
         "Claiming nonresident status for tax purposes can raise questions about abandoning residence and about moral "
         "character.", "Review the returns for those years."),
    Item("5", "5.a-5.b", _SECURITY, "Ever a member of or associated with a Communist or totalitarian party, or a group that "
         "advocated overthrowing the government or similar acts?", "critical",
         "Membership can bear on good moral character, attachment to the Constitution, and whether admission was lawful.",
         "Get the group, dates and role. Check the exceptions in the instructions."),
    Item("6", "6.a-6.c", _SECURITY, "Ever associated with or supported a group that used a weapon or explosive to harm, or "
         "engaged in kidnapping, assassination or hijacking, or threatened or planned to?", "critical",
         "This goes to national security and admissibility.", "Attorney to take the facts directly."),
    Item("7", "7.a-7.g", _SECURITY, "Ever ordered, committed, assisted or participated in torture, genocide, killing, sexual "
         "contact without consent, severely injuring someone, denying religious practice, or persecution?", "critical",
         "This goes to national security, admissibility and good moral character.", "Attorney to take the facts directly."),
    Item("8", "8.a-8.b", _SECURITY, "Ever served in a military or police unit, or an armed group such as a paramilitary, "
         "self-defense or rebel group?", "risk",
         "Yes needs the country, unit, rank and dates in Part 14. Service alone is not a bar, but officers look closely "
         "at what the unit did.", "Collect the unit, rank and dates."),
    Item("9", "9", _SECURITY, "Ever worked or served where people were detained (prison, jail, labor camp), or taken part in "
         "detaining people?", "risk",
         "Officers ask what the applicant did there.", "Collect the place, dates and duties for Part 14."),
    Item("10", "10.a-10.c", _SECURITY, "Ever part of or helped a group that used or threatened a weapon against a person, or "
         "personally used or threatened a weapon while in it?", "risk",
         "This goes to national security and admissibility.", "Attorney to take the facts directly."),
    Item("11", "11", _SECURITY, "Ever received weapons, paramilitary or military-type training?", "risk",
         "Yes needs an explanation in Part 14.", "Collect who gave the training, where and when."),
    Item("12", "12", _SECURITY, "Ever sold, provided or transported weapons, or helped anyone do so, knowing they would be "
         "used against a person?", "critical", "This goes to national security and admissibility.",
         "Attorney to take the facts directly."),
    Item("13", "13-14", _SECURITY, "Ever recruited or used anyone under 15 to serve in an armed group or take part in "
         "hostilities?", "critical", "This goes to national security and admissibility.",
         "Attorney to take the facts directly."),
    Item("15a", "15.a", _CRIME, "Ever committed, agreed to commit, or tried to commit a crime or offense they were NOT "
         "arrested for?", "risk",
         "Certain offenses make the applicant ineligible. Leaving one out can cause denial even if the offense itself "
         "wouldn't have.", "List each offense for the Part 9 table.", CONDITIONAL_BARS),
    Item("15b", "15.b", _CRIME, "Ever arrested, cited, detained or confined by any officer, or charged with a crime, anywhere "
         "in the world, including sealed or expunged records and offenses under 18?", "risk",
         "Fingerprint checks surface these, and everything must be disclosed even if it was expunged or someone said it "
         "needn't be. Leaving one out can cause denial even if the offense itself wouldn't have.",
         "Get reports, charging documents, dispositions and sentencing records.", CONDITIONAL_BARS),
    Item("16", "16", _CRIME, "If they received a suspended sentence, probation or parole, have they completed it?", "critical",
         "USCIS will not approve an application while the applicant is on probation, on parole, or under a suspended sentence.",
         "Confirm the end date, and consider moving the filing date.", risky_answer="no"),
    Item("17a", "17.a", _CONDUCT, "Ever engaged in prostitution, or procured or received money from it?", "critical",
         "This can bar good moral character.", "Attorney to take the facts directly.", CONDITIONAL_BARS),
    Item("17b", "17.b", _CONDUCT, "Ever manufactured, sold, distributed or trafficked illegal drugs or controlled substances?",
         "critical", "This can bar good moral character and carries removal risk.", "Attorney to take the facts directly.",
         CONDITIONAL_BARS),
    Item("17c", "17.c", _CONDUCT, "Ever been married to more than one person at the same time?", "critical",
         "This can bar good moral character.", "Get marriage and divorce records with exact dates.", CONDITIONAL_BARS),
    Item("17d", "17.d", _CONDUCT, "Ever married someone to obtain an immigration benefit?", "critical",
         "This can undo the basis of the green card and carries removal risk.", "Attorney to take the facts directly."),
    Item("17e", "17.e", _CONDUCT, "Ever helped anyone enter or try to enter the U.S. illegally?", "critical",
         "This can bar good moral character and carries removal risk.", "Get who, when and what happened.", CONDITIONAL_BARS),
    Item("17f", "17.f", _CONDUCT, "Ever gambled illegally or received income from illegal gambling?", "risk",
         "This can bar good moral character.", "Get dates and details.", CONDITIONAL_BARS),
    Item("17g", "17.g", _CONDUCT, "Ever failed to support dependents (child support) or pay alimony?", "risk",
         "Failing to support dependents during the statutory period can bar good moral character unless there are "
         "extenuating circumstances.", "Get the court order, payment records, or a notarized letter from the caregiver.",
         CONDITIONAL_BARS),
    Item("17h", "17.h", _CONDUCT, "Ever made any misrepresentation to obtain a public benefit in the U.S.?", "risk",
         "This can bar good moral character.", "Get the benefit, dates, and any repayment records.", CONDITIONAL_BARS),
    Item("18", "18", _TRUTH, "Ever given U.S. Government officials false, fraudulent or misleading information or documents?",
         "critical", "This can bar good moral character and undo earlier immigration benefits.",
         "Attorney to take the facts directly.", CONDITIONAL_BARS),
    Item("19", "19", _TRUTH, "Ever lied to U.S. Government officials to gain entry or immigration benefits?", "critical",
         "This can bar good moral character and undo earlier immigration benefits.", "Attorney to take the facts directly.",
         CONDITIONAL_BARS),
    Item("20", "20", _TRUTH, "Ever been removed or deported from the U.S.?", "critical",
         "Needs an explanation with the port of entry and reason. A removal can end permanent residence.",
         "Get the removal order and later admission records."),
    Item("21", "21", _TRUTH, "Ever been placed in removal, rescission or deportation proceedings?", "critical",
         "Needs an explanation, and pending proceedings generally stop an N-400 from being approved.",
         "Get the Notice to Appear and the final order."),
    Item("22", "22.a-22.c", _MILITARY, "Male who lived in the U.S. between 18 and 26 and did not register with the Selective "
         "Service?", "risk",
         "Under 26: must register first. From 26 up to 31 (or 29 for spouses of citizens): needs a status information "
         "letter and a statement explaining why. Older: neither is needed.",
         "Check age on the filing date. Get the letter from sss.gov if needed."),
    Item("23", "23", _MILITARY, "Ever left the U.S. to avoid being drafted?", "critical",
         "This can bar naturalization.", "Attorney to take the facts directly."),
    Item("24", "24", _MILITARY, "Ever applied for an exemption from U.S. military service?", "risk",
         "Some exemptions affect naturalization.", "Get the application and the result."),
    Item("27", "27-29", _MILITARY, "Ever discharged from the U.S. armed forces for being an alien, court-martialed, discharged "
         "other than honorably, or deserted?", "critical",
         "These can bar naturalization.", "Get the discharge paperwork."),
)

_BY_ID = {item.id: item for item in ITEMS}
ANSWER_LABEL = {"yes": "Yes", "no": "No", "discuss": "Needs discussion"}


def findings(screening: dict[str, str]) -> list[dict]:
    """Filing-analysis findings for the risky and undecided answers."""
    out = []
    for item in ITEMS:
        answer = screening.get(item.id)
        if answer == item.risky_answer:
            severity, status = item.severity, f"answered {ANSWER_LABEL[answer]}"
        elif answer == "discuss":
            severity, status = "verify", "needs discussion"
        else:
            continue
        out.append({
            "severity": severity, "category": "Part 9 screening", "path": f"answers.screening.{item.id}",
            "title": f"Part 9, item {item.number}: {status}", "detail": f"{item.question} {item.why}",
            "action": item.action, "authority": {"label": item.authority[0], "url": item.authority[1]},
        })
    return out


def summary(screening: dict[str, str]) -> dict:
    answered = sum(1 for item in ITEMS if screening.get(item.id))
    flagged = sum(1 for item in ITEMS if screening.get(item.id) in (item.risky_answer, "discuss"))
    return {"total": len(ITEMS), "answered": answered, "flagged": flagged}


def questions() -> list[dict]:
    return [{"id": i.id, "number": i.number, "group": i.group, "question": i.question, "risky_answer": i.risky_answer}
            for i in ITEMS]


def is_flagged(screening: dict[str, str], item_id: str) -> bool:
    item = _BY_ID[item_id]
    return screening.get(item_id) in (item.risky_answer, "discuss")
