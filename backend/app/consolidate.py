"""Merge per-document extractions into one profile, tracking provenance.

Scalar fields: pick the value from the most authoritative document type for that
field; if documents disagree, keep the pick but report a conflict for review.
Addresses are compared as whole units. Lists (addresses, jobs, trips, children,
other names) are unioned and de-duplicated.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from .normalize import Reading, canonicalize, reconcile_names, same_person
from .schema import Address, DocumentExtraction, DocumentType as D, Profile

# Default trust order. Primary identity documents first, self-reported material last.
DEFAULT_RANK = [
    D.GREEN_CARD, D.PASSPORT, D.USCIS_NOTICE, D.EAD, D.BIRTH_CERTIFICATE,
    D.MARRIAGE_CERTIFICATE, D.DIVORCE_DECREE, D.DRIVERS_LICENSE, D.SSN_CARD, D.I94,
    D.TAX_RETURN, D.PAY_STUB_OR_W2, D.EMPLOYMENT_LETTER, D.LEASE_OR_UTILITY, D.QUESTIONNAIRE, D.RESUME, D.OTHER,
]

# Field-specific overrides (prefix match on dotted path).
FIELD_RANK: dict[str, list[D]] = {
    "ssn": [D.SSN_CARD, D.TAX_RETURN, D.PAY_STUB_OR_W2],
    "a_number": [D.GREEN_CARD, D.USCIS_NOTICE, D.EAD],
    "date_became_permanent_resident": [D.GREEN_CARD, D.USCIS_NOTICE],
    "physical_address": [D.QUESTIONNAIRE, D.DRIVERS_LICENSE, D.LEASE_OR_UTILITY, D.TAX_RETURN, D.PAY_STUB_OR_W2],
    "mailing_address": [D.QUESTIONNAIRE],
    "daytime_phone": [D.QUESTIONNAIRE, D.RESUME],
    "mobile_phone": [D.QUESTIONNAIRE, D.RESUME],
    "email": [D.QUESTIONNAIRE, D.RESUME],
    "height_": [D.DRIVERS_LICENSE, D.QUESTIONNAIRE],
    "weight_lbs": [D.DRIVERS_LICENSE, D.QUESTIONNAIRE],
    "eye_color": [D.DRIVERS_LICENSE, D.QUESTIONNAIRE],
    "hair_color": [D.DRIVERS_LICENSE, D.QUESTIONNAIRE],
    "marital_status": [D.QUESTIONNAIRE, D.DIVORCE_DECREE, D.MARRIAGE_CERTIFICATE, D.TAX_RETURN],
    "spouse": [D.MARRIAGE_CERTIFICATE, D.QUESTIONNAIRE],
}

LIST_KEYS = {
    "other_names": lambda n: (n.family_name, n.given_name),
    "previous_addresses": lambda p: (p.address.street, p.date_from),
    "employment": lambda e: (_employer_key(e.employer_or_school), e.date_from),
    "trips_outside_us": lambda t: (t.date_left_us,),
    "children": lambda c: (c.full_name,),
}

# Lists the N-400 wants most-recent-first, and the date to sort them by.
LIST_SORT = {
    "previous_addresses": lambda p: p.date_from,
    "employment": lambda e: e.date_from,
    "trips_outside_us": lambda t: t.date_left_us,
}

ATOMIC_MODELS = (Address,)


def _employer_key(name: str | None) -> str | None:
    """Compare employers without the legal suffix: "ACME HEALTH LLC" is "Acme Health"."""
    return re.sub(r"[,.\s]+(llc|l\.l\.c|inc|incorporated|corp|corporation|co|company|ltd|limited|lp|llp|pllc|pc)\.?$", "",
                  name, flags=re.I) if name else name


def _norm(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        return "|".join(f"{k}={_norm(v)}" for k, v in sorted(value.items()) if v not in (None, "", []))
    if hasattr(value, "value"):  # enums
        value = value.value
    return re.sub(r"[\W_]+", "", str(value)).casefold()


def _key_norm(key: tuple) -> tuple:
    return tuple(_norm(k) if k is not None else "" for k in key)


def _rank(path: str, doc_type: D) -> int:
    for prefix, order in FIELD_RANK.items():
        if path.startswith(prefix) and doc_type in order:
            return order.index(doc_type)
    return 100 + DEFAULT_RANK.index(doc_type)


def _compatible(a: Address, b: Address) -> bool:
    """Same address if no field disagrees; one reading may simply have less of it."""
    for name in Address.model_fields:
        x, y = _norm(getattr(a, name) or ""), _norm(getattr(b, name) or "")
        if x and y and x != y and not (name == "street" and (x.startswith(y) or y.startswith(x))):
            return False
    return True


def _fill_address(into: Address, other: Address) -> Address:
    update = {name: getattr(other, name) for name in Address.model_fields if not getattr(into, name) and getattr(other, name)}
    if other.street and into.street and len(other.street) > len(into.street):
        update["street"] = other.street
    return into.model_copy(update=update)


def _filled(model: BaseModel) -> int:
    return sum(1 for v in model.model_dump().values() if v not in (None, "", [], {}))


def empty_profile() -> Profile:
    """A Profile with every field null/empty, built from the schema itself."""

    def build(cls: type[BaseModel]) -> dict:
        out = {}
        for name, field in cls.model_fields.items():
            ann = field.annotation
            origin = getattr(ann, "__origin__", None)
            if origin is list:
                out[name] = []
            elif isinstance(ann, type) and issubclass(ann, BaseModel):
                out[name] = build(ann)
            else:
                out[name] = None
        return out

    return Profile.model_validate(build(Profile))


def consolidate(docs: list[tuple[str, DocumentExtraction]], applicant_hint: str | None = None) -> dict:
    """docs: (filename, extraction) pairs. Returns profile, provenance, conflicts."""
    provenance: dict[str, list[dict]] = {}
    conflicts: list[dict] = []
    docs = [(fn, canonicalize(ext)) for fn, ext in docs]
    name_sources = _settle_names(docs, applicant_hint)

    def merge_model(cls: type[BaseModel], instances: list[tuple[str, D, BaseModel | None]], prefix: str) -> dict:
        out: dict[str, Any] = {}
        for name, field in cls.model_fields.items():
            path = f"{prefix}{name}"
            values = [(fn, dt, getattr(inst, name)) for fn, dt, inst in instances if inst is not None]
            sample = next((v for _, _, v in values if v is not None), None)

            if path in LIST_KEYS:
                out[name] = merge_list(path, values)
            elif isinstance(sample, BaseModel) and not isinstance(sample, ATOMIC_MODELS):
                out[name] = merge_model(type(sample), values, f"{path}.")
            else:
                out[name] = merge_scalar(path, values)
        return out

    def merge_scalar(path: str, values: list[tuple[str, D, Any]]):
        present = [
            (fn, dt, v) for fn, dt, v in values
            if v not in (None, "") and not (isinstance(v, BaseModel) and not _filled(v))
        ]
        if not present:
            return None
        present.sort(key=lambda t: _rank(path, t[1]))
        if isinstance(present[0][2], Address):  # readings that don't disagree are one address
            merged, same, different = present[0][2], [present[0]], []
            for entry in present[1:]:
                if _compatible(merged, entry[2]):
                    merged = _fill_address(merged, entry[2])
                    same.append(entry)
                else:
                    different.append(entry)
            present = [(fn, dt, merged) for fn, dt, _ in same] + different
        provenance[path] = [
            {"filename": fn, "document_type": dt.value, "value": _jsonable(v)} for fn, dt, v in present
        ]
        # An initial ("S.") agrees with a full value starting with it ("Sofia"): not a conflict.
        full = [_norm(v) for _, _, v in present if isinstance(v, str) and len(_norm(v)) > 1]
        present = [
            (fn, dt, v) for fn, dt, v in present
            if not (isinstance(v, str) and len(_norm(v)) == 1 and any(f.startswith(_norm(v)) for f in full))
        ]
        groups: dict[str, list[str]] = {}
        for fn, _, v in present:
            groups.setdefault(_norm(v), []).append(fn)
        if len(groups) > 1:
            conflicts.append({
                "path": path,
                "chosen_from": present[0][0],
                "values": [
                    {"value": _jsonable(next(v for fn, _, v in present if _norm(v) == key)), "filenames": fns}
                    for key, fns in groups.items()
                ],
            })
        return present[0][2]

    def merge_list(path: str, values: list[tuple[str, D, list]]):
        merged: dict[tuple, BaseModel] = {}
        sources: dict[tuple, list[str]] = {}
        for fn, _, items in values:
            for item in items or []:
                key = _key_norm(LIST_KEYS[path](item))
                if key in merged and _filled(merged[key]) >= _filled(item):
                    sources[key].append(fn)
                    continue
                merged[key] = item
                sources.setdefault(key, []).append(fn)
        items = list(merged.items())
        if path in LIST_SORT:  # ISO dates sort lexically; undated entries go last
            items.sort(key=lambda kv: LIST_SORT[path](kv[1]) or "", reverse=True)
        provenance[path] = [{"filenames": sources[k], "value": _jsonable(v)} for k, v in items]
        return [v for _, v in items]

    instances = [(fn, ext.document_type, ext.profile) for fn, ext in docs]
    data = merge_model(Profile, instances, "")
    provenance.update(name_sources)
    base = empty_profile().model_dump()
    _deep_fill(base, _dump(data))
    return {
        "profile": Profile.model_validate(base),
        "provenance": provenance,
        "conflicts": conflicts,
    }


def _settle_names(docs: list[tuple[str, DocumentExtraction]], hint: str | None) -> dict[str, list[dict]]:
    """Give every document's reading of the same person one consistent name. Returns provenance for those fields."""
    sources: dict[str, list[dict]] = {}
    applicant = [Reading(fn, e.document_type, e.machine_read, e.profile.name) for fn, e in docs]
    name, covered, per_field = reconcile_names(applicant, hint)
    if name:
        for i, (_, ext) in enumerate(docs):
            if i in covered:
                ext.profile.name = name
            ext.profile.other_names = [n for n in ext.profile.other_names if not same_person(n, name)]
        sources |= {f"name.{attr}": entries for attr, entries in per_field.items() if entries}

    with_spouse = [(fn, e) for fn, e in docs if e.profile.spouse]
    spouses = [Reading(fn, e.document_type, e.machine_read, e.profile.spouse.name) for fn, e in with_spouse]
    name, covered, per_field = reconcile_names(spouses)
    if name:
        for i, (_, ext) in enumerate(with_spouse):
            if i in covered:
                ext.profile.spouse.name = name
        sources |= {f"spouse.name.{attr}": entries for attr, entries in per_field.items() if entries}
    return sources


def _jsonable(v: Any) -> Any:
    if isinstance(v, BaseModel):
        return v.model_dump(mode="json")
    if hasattr(v, "value"):
        return v.value
    return v


def _dump(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {k: _dump(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_dump(v) for v in obj]
    return _jsonable(obj)


def _deep_fill(base: dict, data: dict) -> None:
    for k, v in data.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_fill(base[k], v)
        elif v is not None:
            base[k] = v
