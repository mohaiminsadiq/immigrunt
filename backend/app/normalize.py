"""Make extracted values comparable, so that conflicts reflect the documents and not the extraction.

A model (or a person) can write the same fact many ways: "TEXAS" / "TX", "MEX" / "Mexico",
"04/12/1988" / "1988-04-12", "Rivera, Elena" / "Elena Rivera". `canonicalize` rewrites each
document's values to one form. `reconcile_names` then treats a person's name as one set of
words: which word is a family name is decided by the evidence across all documents, so a split
or swap in one document's reading is not reported as the documents disagreeing.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime

import pycountry
from pydantic import BaseModel

from .schema import Address, DocumentExtraction, DocumentType as D, Name, Profile, UnitType

# --- simple values ---------------------------------------------------------------

_DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%B %d, %Y", "%b %d, %Y",
                 "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y", "%b. %d, %Y", "%d/%m/%Y", "%d-%m-%Y"]


_MONTHS = {}
for _number, _names in enumerate((
    "january jan enero ene janvier janv januar janeiro",
    "february feb febrero fevrier fev februar fevereiro",
    "march mar marzo mars marz marco",
    "april apr abril abr avril avr",
    "may mayo mai maio",
    "june jun junio juin juni junho",
    "july jul julio juillet juil juli julho",
    "august aug agosto ago aout",
    "september sep sept septiembre set septembre setembro",
    "october oct octubre octobre oktober okt outubro out",
    "november nov noviembre novembre novembro",
    "december dec diciembre dic decembre dezember dez dezembro",
), start=1):
    _MONTHS.update(dict.fromkeys(_names.split(), _number))

_MONTH_WORD = r"[^\W\d_]{3,}(?:/[^\W\d_]{2,})*"  # "APR/ABR" on trilingual passports
_SEP = r"[\s\-./,]*"
_ORD = r"(?:st|nd|rd|th|º|°)?"
_DE = r"(?:(?:de|del)\s+)?"
_DMY = re.compile(rf"(?<![\d/.-])(\d{{1,2}}){_ORD}{_SEP}{_DE}({_MONTH_WORD})\.?{_SEP}{_DE}(\d{{4}}|\d{{2}})(?!\d)", re.I)
_MDY = re.compile(rf"(?<![^\W\d_])({_MONTH_WORD})\.?{_SEP}(\d{{1,2}}){_ORD}[\s\-./,]+(\d{{4}})(?!\d)", re.I)
_YMD = re.compile(rf"(?<!\d)(\d{{4}})[\s\-./,]+({_MONTH_WORD})\.?{_SEP}(\d{{1,2}})(?!\d)", re.I)


def _month_number(word: str) -> int | None:
    for part in word.split("/"):
        plain = unicodedata.normalize("NFKD", part.casefold())
        number = _MONTHS.get("".join(c for c in plain if not unicodedata.combining(c)))
        if number:
            return number
    return None


def _build_date(year: str, month_word: str, day: str) -> date | None:
    month = _month_number(month_word)
    number = int(year)
    if len(year) == 2:  # a two-digit year more than ten years ahead must be last century
        number += 2000 if number <= date.today().year % 100 + 10 else 1900
    try:
        return date(number, month, int(day)) if month else None
    except ValueError:
        return None


def _word_date(text: str) -> date | None:
    """A whole string that is one date with the month in words."""
    if m := _DMY.fullmatch(text):
        return _build_date(m[3], m[2], m[1])
    if m := _MDY.fullmatch(text):
        return _build_date(m[3], m[1], m[2])
    if m := _YMD.fullmatch(text):
        return _build_date(m[1], m[2], m[3])
    return None


def dates_spelled_out(text: str) -> set[date]:
    """Every date in a document that names its month, so day and month can't be confused."""
    found = {_build_date(m[3], m[2], m[1]) for m in _DMY.finditer(text)}
    found |= {_build_date(m[3], m[1], m[2]) for m in _MDY.finditer(text)}
    found |= {_build_date(m[1], m[2], m[3]) for m in _YMD.finditer(text)}
    return found - {None}


# US-issued documents write numeric dates month first, however foreign the holder. Passports and foreign
# civil records may not, so their numbers stay ambiguous.
MONTH_FIRST_DOCUMENTS = {D.GREEN_CARD, D.EAD, D.USCIS_NOTICE, D.DRIVERS_LICENSE, D.TAX_RETURN, D.PAY_STUB_OR_W2}
_NUMERIC_DATE = re.compile(r"(?<![\d/.-])(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|\d{2})(?![\d/-])")


def dates_month_first(text: str) -> set[date]:
    """Numeric dates in a document known to write the month first."""
    found = set()
    for m in _NUMERIC_DATE.finditer(text):
        year = int(m[4])
        if len(m[4]) == 2:
            year += 2000 if year <= date.today().year % 100 + 10 else 1900
        try:
            found.add(date(year, int(m[1]), int(m[3])))
        except ValueError:
            continue
    return found


def canonical_date(value: str | None) -> tuple[str | None, bool]:
    """(ISO date, whether day and month could be the other way round). Unparseable text is returned as is."""
    text = (value or "").strip()
    if not text:
        return None, False
    if spelled := _word_date(text.rstrip(".,")):
        return spelled.isoformat(), False
    for fmt in _DATE_FORMATS:
        try:
            d = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        ambiguous = fmt in ("%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y") and d.day <= 12 and d.day != d.month
        return d.isoformat(), ambiguous
    return text, False


_US_NAMES = {"us", "u.s.", "u.s", "usa", "u.s.a.", "u.s.a", "america", "united states", "united states of america",
             "the united states", "estados unidos", "eeuu", "ee.uu."}
_DEMONYMS = {
    "mexican": "Mexico", "indian": "India", "chinese": "China", "filipino": "Philippines", "filipina": "Philippines",
    "dominican": "Dominican Republic", "cuban": "Cuba", "vietnamese": "Vietnam", "salvadoran": "El Salvador",
    "salvadorean": "El Salvador", "guatemalan": "Guatemala", "honduran": "Honduras", "colombian": "Colombia",
    "haitian": "Haiti", "jamaican": "Jamaica", "nigerian": "Nigeria", "pakistani": "Pakistan",
    "bangladeshi": "Bangladesh", "korean": "South Korea", "south korean": "South Korea", "iranian": "Iran",
    "brazilian": "Brazil", "peruvian": "Peru", "ecuadorian": "Ecuador", "venezuelan": "Venezuela", "russian": "Russia",
    "ukrainian": "Ukraine", "canadian": "Canada", "british": "United Kingdom", "ethiopian": "Ethiopia",
    "american": "United States",
}
_SHORT_COUNTRY = {"Russian Federation": "Russia", "Viet Nam": "Vietnam", "Syrian Arab Republic": "Syria",
                  "Lao People's Democratic Republic": "Laos", "Türkiye": "Turkey"}


def canonical_country(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    low = text.casefold()
    if low in _US_NAMES:
        return "United States"
    if low in _DEMONYMS:
        return _DEMONYMS[low]
    try:
        c = pycountry.countries.lookup(text)
    except LookupError:
        return title_case(text)
    name = getattr(c, "common_name", None) or c.name
    if name.startswith("Congo"):
        return name
    return _SHORT_COUNTRY.get(name, name.split(",")[0])


_US_STATE_CODES = {s.name.casefold(): s.code[3:] for s in pycountry.subdivisions.get(country_code="US")}
_US_STATE_VALUES = set(_US_STATE_CODES.values())


def canonical_state(value: str | None) -> str | None:
    text = re.sub(r"\s+", " ", (value or "").strip().rstrip("."))
    if not text:
        return None
    return _US_STATE_CODES.get(text.casefold(), text.upper() if len(text) <= 2 else title_case(text))


def title_case(value: str | None) -> str | None:
    """Fix ALL CAPS or all lowercase, and leave mixed case ("McDonald", "de la Cruz") alone."""
    if not value:
        return None
    parts = value.split()
    if value.isupper() or value.islower():
        return " ".join("-".join(p.capitalize() for p in w.split("-")) for w in parts)
    return " ".join(parts)


def _digits(value: str | None) -> str | None:
    return re.sub(r"\D", "", value) or None if value else None


def canonical_a_number(value: str | None) -> str | None:
    digits = _digits(value)
    return digits.zfill(9) if digits and len(digits) in (7, 8) else digits


def canonical_phone(value: str | None) -> str | None:
    digits = _digits(value)
    if digits and len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    if digits and len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return (value or "").strip() or None


# --- addresses --------------------------------------------------------------------

_SUFFIXES = {"street": "St", "st": "St", "avenue": "Ave", "ave": "Ave", "av": "Ave", "road": "Rd", "rd": "Rd",
             "drive": "Dr", "dr": "Dr", "lane": "Ln", "ln": "Ln", "boulevard": "Blvd", "blvd": "Blvd", "court": "Ct",
             "ct": "Ct", "place": "Pl", "pl": "Pl", "circle": "Cir", "cir": "Cir", "highway": "Hwy", "hwy": "Hwy",
             "parkway": "Pkwy", "pkwy": "Pkwy", "terrace": "Ter", "ter": "Ter", "trail": "Trl", "trl": "Trl",
             "way": "Way"}
_DIRECTIONS = {"north": "N", "south": "S", "east": "E", "west": "W", "n": "N", "s": "S", "e": "E", "w": "W",
               "northeast": "NE", "northwest": "NW", "southeast": "SE", "southwest": "SW"}
_UNIT_IN_STREET = re.compile(r"[,\s]+(apt|apartment|unit|ste|suite|fl|flr|floor|#)\.?\s*#?\s*([\w-]+)$", re.I)
_UNIT_TYPES = {"apt": UnitType.APT, "apartment": UnitType.APT, "unit": UnitType.APT, "#": UnitType.APT,
               "ste": UnitType.STE, "suite": UnitType.STE, "fl": UnitType.FLR, "flr": UnitType.FLR, "floor": UnitType.FLR}


def _canonical_street(street: str) -> str:
    words = [w.rstrip(".,") for w in title_case(street.strip().rstrip(",")).split()]
    for i, w in enumerate(words):
        key = w.casefold()
        if i == len(words) - 1 and i > 0 and key in _SUFFIXES:
            words[i] = _SUFFIXES[key]
        elif 0 < i < len(words) - 1 and key in _DIRECTIONS and not (
                i == len(words) - 2 and words[-1].casefold() in _SUFFIXES):  # "10 North St" is a street named North
            words[i] = _DIRECTIONS[key]
    return " ".join(words)


def canonical_address(a: Address | None) -> Address | None:
    if a is None:
        return None
    street, unit_type, unit_number = a.street, a.unit_type, a.unit_number
    if street and not unit_number and (m := _UNIT_IN_STREET.search(street)):
        unit_type = unit_type or _UNIT_TYPES[m.group(1).casefold()]
        unit_number, street = m.group(2), street[: m.start()]
    country = canonical_country(a.country)
    state = canonical_state(a.state) if not country or country == "United States" else title_case(a.state)
    if not country and state in _US_STATE_VALUES:
        country = "United States"
    zip_code = a.zip_code
    if zip_code and country in (None, "United States") and (m := re.match(r"\s*(\d{5})", zip_code)):
        zip_code = m.group(1)
    return a.model_copy(update={
        "street": _canonical_street(street) if street else None,
        "unit_type": unit_type,
        "unit_number": unit_number.upper() if unit_number else None,
        "city": title_case(a.city),
        "state": state,
        "zip_code": zip_code,
        "country": country,
    })


# --- one document ------------------------------------------------------------------

_EMPTY_NAMES = {"", "n/a", "na", "none", "unknown", "nmn", "nmi", "-"}


def clean_name(n: Name) -> Name:
    def part(value: str | None) -> str | None:
        text = re.sub(r"\s+", " ", (value or "").strip().strip(",;"))
        return None if text.casefold() in _EMPTY_NAMES else title_case(text)

    family, given, middle = part(n.family_name), part(n.given_name), part(n.middle_name)
    if family and "," in family and not given:  # "Rivera, Elena" all in one field
        family, _, given = (x.strip() for x in family.partition(","))
    elif given and "," in given and not family:
        family, _, given = (x.strip() for x in given.partition(","))
    return Name(family_name=family or None, given_name=given or None, middle_name=middle)


def canonicalize(ext: DocumentExtraction) -> DocumentExtraction:
    """A copy of the extraction with every value in canonical form."""
    data = ext.model_copy(deep=True)
    p = data.profile
    uncertain = list(data.uncertain_fields)
    month_first = data.document_type in MONTH_FIRST_DOCUMENTS

    def fix_date(obj, attr: str, path: str):
        value, ambiguous = canonical_date(getattr(obj, attr))
        setattr(obj, attr, value)
        if ambiguous and not month_first and path not in uncertain:
            uncertain.append(path)

    p.name = clean_name(p.name)
    p.other_names = [clean_name(n) for n in p.other_names]
    p.a_number = canonical_a_number(p.a_number)
    p.uscis_online_account_number = _digits(p.uscis_online_account_number)
    p.ssn = _digits(p.ssn)
    p.passport_number = re.sub(r"\s+", "", p.passport_number).upper() if p.passport_number else None
    p.daytime_phone, p.mobile_phone = canonical_phone(p.daytime_phone), canonical_phone(p.mobile_phone)
    p.email = p.email.strip().lower() if p.email else None
    p.city_of_birth = title_case(p.city_of_birth)
    p.country_of_birth = canonical_country(p.country_of_birth)
    p.country_of_citizenship = canonical_country(p.country_of_citizenship)
    p.physical_address = canonical_address(p.physical_address)
    p.mailing_address = canonical_address(p.mailing_address)
    for attr in ("date_of_birth", "date_became_permanent_resident", "passport_expiration", "physical_address_since"):
        fix_date(p, attr, attr)
    for i, ap in enumerate(p.previous_addresses):
        ap.address = canonical_address(ap.address)
        fix_date(ap, "date_from", f"previous_addresses.{i}.date_from")
        fix_date(ap, "date_to", f"previous_addresses.{i}.date_to")
    for i, j in enumerate(p.employment):
        j.country = canonical_country(j.country)
        j.state_or_province = canonical_state(j.state_or_province)
        j.city = title_case(j.city)
        fix_date(j, "date_from", f"employment.{i}.date_from")
        fix_date(j, "date_to", f"employment.{i}.date_to")
    for i, t in enumerate(p.trips_outside_us):
        fix_date(t, "date_left_us", f"trips_outside_us.{i}.date_left_us")
        fix_date(t, "date_returned_us", f"trips_outside_us.{i}.date_returned_us")
    for i, c in enumerate(p.children):
        c.full_name = title_case(c.full_name)
        fix_date(c, "date_of_birth", f"children.{i}.date_of_birth")
    if p.spouse:
        p.spouse.name = clean_name(p.spouse.name)
        p.spouse.a_number = canonical_a_number(p.spouse.a_number)
        for attr in ("date_of_birth", "date_of_marriage", "date_became_citizen"):
            fix_date(p.spouse, attr, f"spouse.{attr}")
    data.uncertain_fields = uncertain
    return data


# --- a name across documents ----------------------------------------------------------

# How much a document's reading counts when deciding which word is a family name.
MACHINE_READ_WEIGHT = 100  # MRZ or barcode: the name fields are structurally separate
ID_WEIGHT = 2  # printed under labeled fields
HINT_WEIGHT = 1.5  # typed by the user as "first last"
OTHER_WEIGHT = 1
_ID_DOCUMENTS = {D.GREEN_CARD, D.PASSPORT, D.USCIS_NOTICE, D.EAD, D.BIRTH_CERTIFICATE, D.MARRIAGE_CERTIFICATE,
                 D.DIVORCE_DECREE, D.DRIVERS_LICENSE, D.SSN_CARD, D.I94}


def _key(word: str) -> str:
    text = unicodedata.normalize("NFKD", word)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold().strip(".,'")


def _words(value: str | None) -> list[str]:
    return [w for w in re.split(r"[\s-]+", value or "") if _key(w)]


def _matches(a: str, b: str) -> bool:
    return a == b or (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b))


@dataclass
class _Word:
    display: str
    key: str
    votes: dict[str, float] = field(default_factory=lambda: {"family": 0, "given": 0, "middle": 0})

    def absorb(self, word: str):
        key = _key(word)
        better = len(key) > len(self.key) or (key == self.key and word != _key(word) and self.display == self.key)
        if better or (len(key) == len(self.key) and not word.isascii() and self.display.isascii()):
            self.display, self.key = word, key


def _map_words(words: list[str], slots: list[_Word]) -> dict[int, int] | None:
    """Pair words with slots, exact matches before initials. Returns {word index: slot index}."""
    pairs: dict[int, int] = {}
    used: set[int] = set()
    for exact in (True, False):
        for i, w in enumerate(words):
            if i in pairs:
                continue
            k = _key(w)
            for j, slot in enumerate(slots):
                if j not in used and (k == slot.key if exact else _matches(k, slot.key)):
                    pairs[i] = j
                    used.add(j)
                    break
    return pairs


def same_person(a: Name, b: Name) -> bool:
    """True if every word of one name appears in the other, whatever the order or field."""
    wa = [w for part in (a.family_name, a.given_name, a.middle_name) for w in _words(part)]
    wb = [w for part in (b.family_name, b.given_name, b.middle_name) for w in _words(part)]
    if not wa or not wb:
        return False
    small, large = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    return len(_map_words(small, [_Word(w, _key(w)) for w in large])) == len(small)


def _without_repeats(words: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """One document's middle words, with the same word said twice reduced to once.

    Models write "Elena Sofia" / "Sofia" or "Elena S." / "Sofia" for one middle name. Only words after the
    first personal name count, so "John J." and "Maria Maria" stay as they are, and so do surnames like
    "Garcia Garcia". An initial only merges across fields: "S. Sofia" in one field may be two names.
    """
    kept: list[tuple[str, str]] = []
    for role, word in words:
        key = _key(word)
        twin = next((i for i, (r, w) in enumerate(kept) if _key(w) == key or (
            r != role and (len(key) == 1 or len(_key(w)) == 1) and _matches(key, _key(w)))), None)
        if twin is None:
            kept.append((role, word))
        else:  # keep the fuller spelling, and the middle reading if there is one
            other_role, other = kept[twin]
            longest = word if len(key) > len(_key(other)) else other
            kept[twin] = ("middle" if "middle" in (role, other_role) else role, longest)
    return kept


@dataclass
class Reading:
    filename: str
    doc_type: D
    machine_read: bool
    name: Name

    @property
    def weight(self) -> float:
        if self.machine_read:
            return MACHINE_READ_WEIGHT
        return ID_WEIGHT if self.doc_type in _ID_DOCUMENTS else OTHER_WEIGHT

    def fields(self) -> list[tuple[str, str]]:
        n = self.name
        family = [("family", w) for w in _words(n.family_name)]
        personal = [("given", w) for w in _words(n.given_name)] + [("middle", w) for w in _words(n.middle_name)]
        return family + personal[:1] + _without_repeats(personal[1:])


def reconcile_names(readings: list[Reading], hint: str | None = None) -> tuple[Name | None, set[int], dict[str, list[dict]]]:
    """Decide one name from all the readings that are the same person.

    Returns (the name, indexes of the readings it covers, {family/given/middle: each reading's value in
    that field}). Readings that aren't the same person, such as a former name, are left out, so they
    still surface as real conflicts.
    """
    order = sorted((i for i, r in enumerate(readings) if r.fields()),
                   key=lambda i: (-readings[i].weight, -len(readings[i].fields())))
    if not order:
        return None, set(), {}

    slots: list[_Word] = []
    members: list[tuple[int, dict[int, int]]] = []
    for i in order:
        words = [w for _, w in readings[i].fields()]
        pairs = _map_words(words, slots)
        inside = len(pairs) == len(words)  # every word of this reading is already known
        covers = len(pairs) == len(slots)  # this reading has every known word, and maybe more
        if slots and not pairs or (slots and not inside and not covers):
            continue
        for k, w in enumerate(words):
            if k in pairs:
                slots[pairs[k]].absorb(w)
            else:
                pairs[k] = len(slots)
                slots.append(_Word(w, _key(w)))
        members.append((i, pairs))

    for i, pairs in members:
        for k, (role, _) in enumerate(readings[i].fields()):
            slots[pairs[k]].votes[role] += readings[i].weight
    if hint:
        words = _words(hint)
        for k, j in _map_words(words, slots).items():
            role = "family" if k == len(words) - 1 and len(words) > 1 else "given" if k == 0 else "middle"
            slots[j].votes[role] += HINT_WEIGHT

    # Ties go to the most trusted reading, whose words were counted first.
    seed_roles = {members[0][1][k]: role for k, (role, _) in enumerate(readings[members[0][0]].fields())}

    def is_family(j: int) -> bool:
        s = slots[j]
        personal = s.votes["given"] + s.votes["middle"]
        return s.votes["family"] > personal or (s.votes["family"] == personal and seed_roles.get(j) == "family")

    family = [j for j in range(len(slots)) if is_family(j)]
    personal = [j for j in range(len(slots)) if j not in family]
    # A word is a middle name if any document read it as one, or it is a trailing initial ("Elena S.").
    middle = [j for j in personal if slots[j].votes["middle"] > 0
              or (len(slots[j].key) == 1 and j != personal[0])]
    given = [j for j in personal if j not in middle]
    if not given and middle:
        given, middle = middle[:1], middle[1:]

    def written(role: str, chosen: list[int]) -> str | None:
        """Keep the spelling of the most trusted reading with exactly these words, so "Rivera-Gomez" stays hyphenated."""
        if not chosen:
            return None
        for i, pairs in members:
            field_of = {"family": readings[i].name.family_name, "given": readings[i].name.given_name,
                        "middle": readings[i].name.middle_name}[role]
            words = _words(field_of)
            mapped = _map_words(words, [slots[j] for j in chosen])
            if words and len(words) == len(chosen) == len(mapped) and all(len(_key(w)) > 1 for w in words):
                return field_of
        return " ".join(slots[j].display for j in chosen)

    name = Name(family_name=written("family", family), given_name=written("given", given),
                middle_name=written("middle", middle))

    per_field: dict[str, list[dict]] = {"family_name": [], "given_name": [], "middle_name": []}
    for i, pairs in members:
        held = set(pairs.values())
        for attr, chosen in (("family_name", family), ("given_name", given), ("middle_name", middle)):
            mine = [j for j in chosen if j in held]
            if mine:
                value = getattr(name, attr) if len(mine) == len(chosen) else " ".join(slots[j].display for j in mine)
                per_field[attr].append({"filename": readings[i].filename, "document_type": readings[i].doc_type.value,
                                        "value": value})
    return name, {i for i, _ in members}, per_field


# --- swaps the document's own text can settle ---------------------------------------------

_DATE_FIELDS = re.compile(r"(^|_)(date|since|expiration)(_|$)")


def fix_swapped_dates(profile: Profile, text: str, month_first: bool = False) -> list[str]:
    """Correct dates the model turned around, using what the document itself says.

    "3 April 1988" read as 1988-03-04 is changed only if the document states the swapped date and doesn't
    state the model's, so two real dates like 3 April and 4 March are both safe. With `month_first`, numeric
    dates count as stated too, read month first. Returns the paths changed.
    """
    spelled = dates_spelled_out(text)
    if month_first:
        spelled |= dates_month_first(text)
    changed: list[str] = []

    def walk(model: BaseModel, prefix: str):
        for field_name in type(model).model_fields:
            value = getattr(model, field_name)
            path = f"{prefix}{field_name}"
            if isinstance(value, BaseModel):
                walk(value, f"{path}.")
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, BaseModel):
                        walk(item, f"{path}.{i}.")
            elif isinstance(value, str) and _DATE_FIELDS.search(field_name):
                fixed = _unswapped(value, spelled)
                if fixed:
                    setattr(model, field_name, fixed)
                    changed.append(path)

    if spelled:
        walk(profile, "")
    return changed


def _unswapped(value: str, spelled: set[date]) -> str | None:
    iso, _ = canonical_date(value)
    try:
        read = date.fromisoformat(iso or "")
        swapped = date(read.year, read.day, read.month)
    except ValueError:
        return None
    return swapped.isoformat() if read not in spelled and swapped in spelled and read != swapped else None

_FAMILY_LABEL = r"(?:last\s*name|family\s*name|surname|apellidos?)"
_GIVEN_LABEL = r"(?:first\s*name|given\s*names?|nombres?)"


def fix_swapped_name(profile: Profile, text: str) -> bool:
    """Swap family and given name if the document's text says they are the wrong way round."""
    family, given = profile.name.family_name, profile.name.given_name
    if not text or not family or not given:
        return False
    f, g = re.escape(family), re.escape(given.split()[0])
    labels_say_swapped = (
        re.search(rf"{_FAMILY_LABEL}\s*[:\-]?\s*{g}\b", text, re.I) or re.search(rf"{_GIVEN_LABEL}\s*[:\-]?\s*{f}\b", text, re.I))
    labels_say_fine = (
        re.search(rf"{_FAMILY_LABEL}\s*[:\-]?\s*{f}\b", text, re.I) or re.search(rf"{_GIVEN_LABEL}\s*[:\-]?\s*{g}\b", text, re.I))
    comma_says_swapped = re.search(rf"\b{g}\s*,\s*{f}\b", text, re.I) and not re.search(rf"\b{f}\s*,\s*{g}\b", text, re.I)
    if labels_say_fine or not (labels_say_swapped or comma_says_swapped):
        return False
    profile.name = profile.name.model_copy(update={"family_name": given, "given_name": family})
    return True
