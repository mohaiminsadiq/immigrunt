"""Instant, model-free extraction of the machine-readable parts of ID documents.

- US/Canadian driver's licenses and state IDs carry a PDF417 barcode (AAMVA
  standard) with name, date of birth, sex, height, weight, eye/hair color and
  address. Decoded with zxing-cpp.
- Passports (TD3) and green cards (TD1) carry a machine-readable zone (MRZ).
  Read with Tesseract OCR when it is installed, and validated with the MRZ check
  digits.

Both take about a second, against minutes for the local vision model, and are
exact when they succeed. Anything they cannot read is left to the model.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import date

import numpy as np
import pycountry
import pymupdf
import zxingcpp

from .consolidate import empty_profile
from .ingest import MIN_TEXT_CHARS, PYMUPDF_LOCK, Upload, _sniff_type
from .schema import Address, DocumentExtraction, DocumentType, EyeColor, HairColor, Name, Sex

OCR_MAX_EDGE = 2000  # px; MRZ text stays legible and Tesseract stays around a second
MRZ_REGION = 0.5  # an MRZ is printed along the bottom of the document, so only that part is read
OCR_MAX_PAGES = 2
PDF_SCAN_DPI = 200
MRZ_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789<"


# --- page images --------------------------------------------------------------

def _gray(pix: pymupdf.Pixmap) -> np.ndarray:
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if pix.colorspace and pix.colorspace.n != 1:
        pix = pymupdf.Pixmap(pymupdf.csGRAY, pix)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]


def _pages(upload: Upload) -> tuple[list[np.ndarray], str]:
    """Grayscale images worth scanning, plus any text layer (which may itself contain an MRZ)."""
    kind = _sniff_type(upload)
    if kind in ("docx", "text/plain"):
        return [], ""
    with PYMUPDF_LOCK:
        if kind != "application/pdf":
            return [_gray(pymupdf.Pixmap(upload.data))], ""
        doc = pymupdf.open(stream=upload.data, filetype="pdf")
        pages, texts = [], []
        for page in doc:
            text = page.get_text()
            texts.append(text)
            if len(text.strip()) < MIN_TEXT_CHARS and len(pages) < OCR_MAX_PAGES:
                pages.append(_gray(page.get_pixmap(dpi=PDF_SCAN_DPI)))
        return pages, "\n".join(texts)


# --- driver's license barcode (AAMVA) ------------------------------------------

EYES = {"BLK": EyeColor.BLACK, "BLU": EyeColor.BLUE, "BRO": EyeColor.BROWN, "GRY": EyeColor.GRAY,
        "GRN": EyeColor.GREEN, "HAZ": EyeColor.HAZEL, "MAR": EyeColor.MAROON, "PNK": EyeColor.PINK}
HAIR = {"BAL": HairColor.BALD, "BLK": HairColor.BLACK, "BLN": HairColor.BLOND, "BRO": HairColor.BROWN,
        "GRY": HairColor.GRAY, "RED": HairColor.RED, "SDY": HairColor.SANDY, "WHI": HairColor.WHITE}
UNIT = re.compile(r"\s+(APT|STE|FLR|UNIT|#)\.?\s*([\w-]+)$", re.I)


def _barcode_text(pages: list[np.ndarray]) -> str | None:
    for img in pages:
        for code in zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.PDF417):
            text = bytes(code.bytes).decode("latin-1")  # .text renders control characters as "<LF>"
            if "ANSI" in text or "AAMVA" in text:
                return text
    return None


def parse_aamva(text: str) -> DocumentExtraction | None:
    fields: dict[str, str] = {}
    for line in re.split(r"[\n\r\x1e]+", text):
        # Element IDs are D + A..D + letter. The first one shares a line with the
        # header and subfile designator ("ANSI 6360...DLDAQ..."), hence search.
        if m := re.search(r"D[A-D][A-Z]", line):
            fields.setdefault(m.group(), line[m.end():].strip())
    if not fields:
        return None

    profile = empty_profile()
    uncertain: list[str] = []
    family, given, middle = fields.get("DCS"), fields.get("DAC") or fields.get("DCT"), fields.get("DAD")
    if not family and "DAA" in fields:  # pre-2009 cards: "FAMILY,GIVEN,MIDDLE"
        family, given, middle, *_ = [*fields["DAA"].split(","), None, None, None]
    profile.name = Name(family_name=_title(family), given_name=_title(given), middle_name=_title(_none(middle)))

    canada = fields.get("DCG") == "CAN"  # Canadian cards write dates CCYYMMDD, US ones MMDDCCYY
    profile.date_of_birth = _aamva_date(fields.get("DBB"), canada)
    profile.sex = {"1": Sex.M, "2": Sex.F, "M": Sex.M, "F": Sex.F}.get(fields.get("DBC", "")[:1])
    profile.eye_color = EYES.get(fields.get("DAY", "")[:3].upper())
    profile.hair_color = HAIR.get(fields.get("DAZ", "")[:3].upper())
    profile.height_feet, profile.height_inches = _height(fields.get("DAU", ""))
    weight = re.match(r"\d+", fields.get("DAW", ""))
    profile.weight_lbs = int(weight.group()) if weight else None

    street = fields.get("DAG")
    if street:
        unit_type = unit_number = None
        if m := UNIT.search(street):
            kind = m.group(1).upper()
            unit_type = kind if kind in ("APT", "STE", "FLR") else "APT"
            unit_number, street = m.group(2), street[: m.start()]
            if kind not in ("APT", "STE", "FLR"):
                uncertain.append("physical_address.unit_type")
        if fields.get("DAH"):
            uncertain.append("physical_address.street")
        profile.physical_address = Address(
            in_care_of=None, street=_title(street), unit_type=unit_type, unit_number=unit_number,
            city=_title(fields.get("DAI")), state=fields.get("DAJ"), zip_code=(fields.get("DAK") or "")[:5] or None,
            province=None, postal_code=None, country="United States",
        )

    observations = ["Read from the license's barcode."]
    expiry = _aamva_date(fields.get("DBA"), canada)
    if expiry and expiry < date.today().isoformat():
        observations.append(f"The license expired on {expiry}; the address on it may be out of date.")
    return DocumentExtraction(
        document_type=DocumentType.DRIVERS_LICENSE,
        summary=f"Driver's license or state ID of {_full(profile.name)}"
                + (f", issued by {fields['DAJ']}." if fields.get("DAJ") else "."),
        profile=profile,
        uncertain_fields=uncertain,
        observations=observations,
        machine_read=True,
    )


def _aamva_date(value: str | None, canada: bool = False) -> str | None:
    if not value or not re.fullmatch(r"\d{8}", value):
        return None
    y, m, d = (value[:4], value[4:6], value[6:]) if canada else (value[4:], value[:2], value[2:4])
    return f"{y}-{m}-{d}"


def _height(value: str) -> tuple[int | None, int | None]:
    if m := re.match(r"(\d+)\s*IN", value, re.I):
        inches = int(m.group(1))
    elif m := re.match(r"(\d+)\s*CM", value, re.I):
        inches = round(int(m.group(1)) / 2.54)
    elif m := re.match(r"(\d)-?(\d{2})$", value.strip()):  # older "5-04"
        inches = int(m.group(1)) * 12 + int(m.group(2))
    else:
        return None, None
    return inches // 12, inches % 12


# --- machine-readable zone ------------------------------------------------------

def tesseract_path() -> str | None:
    candidates = [os.environ.get("IMMIGRUNT_TESSERACT"), shutil.which("tesseract"),
                  r"C:\Program Files\Tesseract-OCR\tesseract.exe"]
    return next((c for c in candidates if c and os.path.exists(c)), None)


def _mrz_region(img: np.ndarray, region: float = MRZ_REGION) -> np.ndarray:
    """The bottom of the document: trim the scanner or table background first, so a card on a
    letter-size scan is found, then crop before shrinking, so the small MRZ text stays legible."""
    content = np.abs(img.astype(np.int16) - int(np.median(img[::8, ::8]))) > 40
    rows, cols = np.flatnonzero(content.mean(1) > 0.002), np.flatnonzero(content.mean(0) > 0.002)
    if rows.size and cols.size:
        img = img[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    img = img[int(img.shape[0] * (1 - region)):]
    if max(img.shape) > OCR_MAX_EDGE:
        step = max(img.shape) // OCR_MAX_EDGE + 1
        h, w = img.shape[0] // step, img.shape[1] // step
        img = img[:h * step, :w * step].reshape(h, step, w, step).mean((1, 3)).astype(np.uint8)
    return img


def _ocr_lines(img: np.ndarray, exe: str, region: float = MRZ_REGION) -> list[str]:
    img = _mrz_region(img, region)
    result = subprocess.run(
        [exe, "stdin", "stdout", "--psm", "11", "-c", f"tessedit_char_whitelist={MRZ_CHARS}"],
        input=f"P5\n{img.shape[1]} {img.shape[0]}\n255\n".encode() + img.tobytes(),
        capture_output=True, timeout=60,
    )
    return result.stdout.decode("ascii", errors="ignore").splitlines()


def find_mrz(lines: list[str]) -> list[str] | None:
    """Return the 2 (passport) or 3 (ID card) MRZ lines found in OCR or text-layer output."""
    clean = [re.sub(r"\s+", "", l.upper().replace("«", "<")) for l in lines]
    clean = [l for l in clean if len(l) >= 25 and l.count("<") >= 2 and set(l) <= set(MRZ_CHARS)]
    for i, line in enumerate(clean):
        if line.startswith("P") and 42 <= len(line) <= 46 and i + 1 < len(clean):
            return [_fit(line, 44), _fit(clean[i + 1], 44)]
        if line[:1] in "ACI" and 28 <= len(line) <= 32 and i + 2 < len(clean):
            return [_fit(line, 30), _fit(clean[i + 1], 30), _fit(clean[i + 2], 30)]
    return None


def _fit(line: str, n: int) -> str:
    return line[:n].ljust(n, "<")


DIGIT_FIXES = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2", "S": "5",
                             "G": "6", "B": "8", "<": "0"})


def check_digit(field: str) -> str:
    total = 0
    for i, ch in enumerate(field):
        value = int(ch) if ch.isdigit() else 0 if ch == "<" else ord(ch) - 55
        total += value * (7, 3, 1)[i % 3]
    return str(total % 10)


def _checked(field: str, check: str, numeric: bool) -> tuple[str, bool]:
    """Validate a field against its check digit, repairing common OCR digit confusions."""
    check = check.translate(DIGIT_FIXES)
    if check_digit(field) == check:
        return field, True
    if numeric:
        fixed = field.translate(DIGIT_FIXES)
        if check_digit(fixed) == check:
            return fixed, True
    return field, False


def parse_mrz(mrz: list[str], today: date | None = None) -> DocumentExtraction | None:
    today = today or date.today()
    profile = empty_profile()
    uncertain: list[str] = []
    observations: list[str] = []

    if len(mrz) == 2:  # TD3 passport
        l1, l2 = mrz
        doc_type = DocumentType.PASSPORT
        family, given = _mrz_name(l1[5:])
        number, ok_num = _checked(l2[0:9], l2[9], numeric=False)
        dob, ok_dob = _checked(l2[13:19], l2[19], numeric=True)
        sex = l2[20]
        expiry, ok_exp = _checked(l2[21:27], l2[27], numeric=True)
        nationality = _country(l2[10:13])
        profile.passport_number = number.replace("<", "")
        profile.passport_expiration = _mrz_date(expiry, future=True, today=today) if ok_exp else None
        profile.country_of_citizenship = nationality
        if not ok_num:
            uncertain.append("passport_number")
        if not ok_exp:
            observations.append("The passport expiry date in the MRZ failed its check digit, so it wasn't used.")
        if not nationality:
            uncertain.append("country_of_citizenship")
        what = f"{_country(l1[2:5]) or l1[2:5]} passport"
    elif len(mrz) == 3 and mrz[0][:1] == "C" and mrz[0][2:5] == "USA":  # TD1 green card
        l1, l2, l3 = mrz
        doc_type = DocumentType.GREEN_CARD
        family, given = _mrz_name(l3)
        a_number, ok_a = _checked(l1[5:14], l1[14], numeric=True)
        dob, ok_dob = _checked(l2[0:6], l2[6], numeric=True)
        sex = l2[7]
        expiry, ok_exp = _checked(l2[8:14], l2[14], numeric=True)
        birth_country = _country(l2[15:18])
        if a_number.isdigit():
            profile.a_number = a_number
            observations.append("A-Number read from the card's MRZ; confirm it matches the USCIS# printed on the front.")
            uncertain.append("a_number")
        profile.country_of_birth = birth_country
        if not birth_country:
            uncertain.append("country_of_birth")
        card_expiry = _mrz_date(expiry, future=True, today=today)
        if ok_exp and card_expiry and card_expiry < today.isoformat():
            observations.append(f"The green card expired on {card_expiry}.")
        what = "US permanent resident card"
    else:
        return None

    given_first, _, middle = (given or "").partition(" ")
    profile.name = Name(family_name=family, given_name=given_first or None, middle_name=middle or None)
    if middle:
        uncertain.append("name.middle_name")  # the MRZ does not separate given and middle names
    # A date that fails its check digit is a misread, often shifted by a lost character. Leave it for the
    # model to read, because a machine-read value would otherwise outrank a correct one.
    profile.date_of_birth = _mrz_date(dob, future=False, today=today) if ok_dob else None
    if not ok_dob:
        observations.append("The date of birth in the MRZ failed its check digit, so it wasn't used.")
    profile.sex = {"M": Sex.M, "F": Sex.F}.get(sex)

    observations.insert(0, "Read from the machine-readable zone (MRZ).")
    return DocumentExtraction(
        document_type=doc_type,
        summary=f"{what[:1].upper()}{what[1:]} of {_full(profile.name)}.",
        profile=profile,
        uncertain_fields=uncertain,
        observations=observations,
        machine_read=True,
    )


def _mrz_name(field: str) -> tuple[str | None, str | None]:
    family, _, given = field.strip("<").partition("<<")
    clean = lambda s: _title(re.sub(r"<+", " ", s).strip()) or None
    return clean(family), clean(given)


def _mrz_date(value: str, future: bool, today: date) -> str | None:
    if not value.isdigit():
        return None
    yy, mm, dd = int(value[:2]), value[2:4], value[4:]
    century = 2000 if (future or yy <= today.year % 100) else 1900
    if future and 2000 + yy > today.year + 50:
        century = 1900
    return f"{century + yy}-{mm}-{dd}"


def _country(code: str) -> str | None:
    code = code.replace("<", "")
    if code == "D":
        return "Germany"
    country = pycountry.countries.get(alpha_3=code)
    if not country:
        return None
    return getattr(country, "common_name", None) or country.name


# --- entry point ----------------------------------------------------------------

def quick_extract(upload: Upload) -> DocumentExtraction | None:
    """Exact data from a license barcode or an MRZ, or None if the document has neither."""
    pages, text = _pages(upload)
    if text and (mrz := find_mrz(text.splitlines())):
        return parse_mrz(mrz)
    if not pages:
        return None
    if (barcode := _barcode_text(pages)) and (result := parse_aamva(barcode)):
        return result
    if exe := tesseract_path():
        for page in pages:
            lines = _ocr_lines(page, exe)
            mrz = find_mrz(lines)
            if not mrz and any("<<" in line for line in lines):  # a tightly cropped strip: part of it was cut off
                mrz = find_mrz(_ocr_lines(page, exe, region=1.0))
            if mrz and (result := parse_mrz(mrz)):
                return result
    return None


def _title(value: str | None) -> str | None:
    if not value:
        return None
    return " ".join(w.capitalize() if w.isupper() or w.islower() else w for w in value.split())


def _none(value: str | None) -> str | None:
    return None if value in (None, "", "NONE", "UNAVL", "UNAVAIL") else value


def _full(name: Name) -> str:
    return " ".join(p for p in (name.given_name, name.middle_name, name.family_name) if p) or "unknown person"
