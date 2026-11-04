"""Fill AcroForm fields in a USCIS PDF.

USCIS forms are hybrid XFA/AcroForm and owner-password encrypted. We fill the
AcroForm widgets, then drop the XFA packet so that every viewer (Acrobat
included) renders the AcroForm values instead of the stale XFA data.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

PREFIX = "form1[0]."


def _short(name: str) -> str:
    return name[len(PREFIX):] if name.startswith(PREFIX) else name


def _group_and_index(short: str) -> tuple[str, int]:
    base, _, idx = short.rpartition("[")
    return base, int(idx.rstrip("]"))


MIN_FONT_SIZE = 6.0
MULTILINE = 1 << 12  # PDF field flag


def _fit_fontsize(w: pymupdf.Widget, value: str) -> float:
    """Largest font size (down to MIN_FONT_SIZE) at which `value` fits the field,
    so long entries in narrow table cells shrink instead of being clipped."""
    size = w.text_fontsize or 10.0
    width = w.rect.width - 4  # appearance streams pad ~2pt each side
    multiline = bool(w.field_flags & MULTILINE)
    while size > MIN_FONT_SIZE:
        lines = max(1, int((w.rect.height - 2) // (size * 1.2))) if multiline else 1
        # wrapping breaks at spaces, so leave slack when more than one line is used
        capacity = width if lines == 1 else width * lines * 0.85
        if pymupdf.get_text_length(value, fontname="helv", fontsize=size) <= capacity:
            break
        size -= 0.5
    return max(size, MIN_FONT_SIZE)


def fill_pdf(template: Path, text: dict[str, str], checks: list[tuple[str, str]]) -> tuple[bytes, list[str]]:
    """Returns (pdf bytes, names of requested fields that were not found)."""
    doc = pymupdf.open(template)
    wildcard = {k[1:]: v for k, v in text.items() if k.startswith("*")}
    exact = {k: v for k, v in text.items() if not k.startswith("*")}
    wanted_checks = set(checks)
    used_text: set[str] = set()
    used_checks: set[tuple[str, str]] = set()

    for page in doc:
        for w in page.widgets():
            short = _short(w.field_name)
            if w.field_type in (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON):
                base, idx = _group_and_index(short)
                states = (w.button_states() or {}).get("normal") or []
                on = next((s for s in states if s != "Off"), None)
                hit = next((c for c in ((base, on), (base, f"#{idx}")) if c in wanted_checks), None)
                if hit:
                    w.field_value = on
                    w.update()
                    used_checks.add(hit)
                continue

            key, value = short, exact.get(short)
            if value is None:
                leaf = short.rsplit(".", 1)[-1]
                key, value = next(((f"*{s}", v) for s, v in wildcard.items() if leaf.startswith(s)), (None, None))
                if value is None:
                    continue

            if w.field_type == pymupdf.PDF_WIDGET_TYPE_COMBOBOX:
                # USCIS option values carry a leading space (" CA"); match loosely.
                options = {str(o[0] if isinstance(o, (list, tuple)) else o).strip(): o for o in w.choice_values or []}
                opt = options.get(str(value).strip())
                if opt is None:
                    continue
                value = opt[0] if isinstance(opt, (list, tuple)) else opt
            elif w.text_maxlen and len(value) > w.text_maxlen:
                value = value[: w.text_maxlen]
            else:
                w.text_fontsize = _fit_fontsize(w, value)
            w.field_value = value
            w.update()
            used_text.add(key)

    # Drop XFA so viewers use the AcroForm values we just set.
    acroform = doc.pdf_catalog()
    af_ref = doc.xref_get_key(acroform, "AcroForm")
    if af_ref[0] == "xref":
        doc.xref_set_key(int(af_ref[1].split()[0]), "XFA", "null")

    missing = [k for k in text if k not in used_text] + [f"{b}={s}" for b, s in wanted_checks - used_checks]
    data = doc.tobytes(garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
    return data, missing
