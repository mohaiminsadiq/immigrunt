"""Canonical applicant profile.

This is the form-independent data model: documents are extracted *into* it, the
user reviews/edits it, and each form module maps *from* it. Dates are ISO
(YYYY-MM-DD); form modules handle their own display formats.

Every field is declared required-but-nullable (no defaults) on the extraction
models so the structured-output schema stays strict: the model must say `null`
explicitly instead of silently omitting a field.
"""

from __future__ import annotations

from enum import Enum

from pydantic.json_schema import SkipJsonSchema
from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UnitType(str, Enum):
    APT = "APT"
    STE = "STE"
    FLR = "FLR"


class Address(Strict):
    in_care_of: str | None
    street: str | None = Field(description="Street number and name, without unit")
    unit_type: UnitType | None
    unit_number: str | None
    city: str | None
    state: str | None = Field(description="2-letter USPS code for US addresses")
    zip_code: str | None = Field(description="5-digit US ZIP code")
    province: str | None
    postal_code: str | None = Field(description="Non-US postal code")
    country: str | None


class Name(Strict):
    family_name: str | None
    given_name: str | None
    middle_name: str | None


class AddressPeriod(Strict):
    address: Address
    date_from: str | None = Field(description="YYYY-MM-DD; use day 01 if only month is known")
    date_to: str | None = Field(description="YYYY-MM-DD, or null if this is the current address")


class Employment(Strict):
    employer_or_school: str | None
    city: str | None
    state_or_province: str | None
    zip_or_postal_code: str | None
    country: str | None
    date_from: str | None
    date_to: str | None = Field(description="YYYY-MM-DD, or null if current")
    occupation_or_field_of_study: str | None


class Trip(Strict):
    date_left_us: str | None
    date_returned_us: str | None
    countries: str | None


class Child(Strict):
    full_name: str | None
    date_of_birth: str | None
    residence: str | None = Field(
        description="One of: resides with me, does not reside with me, unknown/missing"
    )
    relationship: str | None = Field(
        description="One of: biological son or daughter, stepchild, legally adopted son or daughter"
    )


class Spouse(Strict):
    name: Name
    date_of_birth: str | None
    date_of_marriage: str | None
    a_number: str | None
    times_married: int | None
    employer: str | None
    is_us_citizen: bool | None
    citizen_by_birth: bool | None
    date_became_citizen: str | None


class Sex(str, Enum):
    M = "M"
    F = "F"


class MaritalStatus(str, Enum):
    SINGLE = "single"
    MARRIED = "married"
    DIVORCED = "divorced"
    WIDOWED = "widowed"
    SEPARATED = "separated"
    ANNULLED = "annulled"


class EyeColor(str, Enum):
    BLACK = "black"
    BLUE = "blue"
    BROWN = "brown"
    GRAY = "gray"
    GREEN = "green"
    HAZEL = "hazel"
    MAROON = "maroon"
    PINK = "pink"
    UNKNOWN = "unknown"


class HairColor(str, Enum):
    BALD = "bald"
    BLACK = "black"
    BLOND = "blond"
    BROWN = "brown"
    GRAY = "gray"
    RED = "red"
    SANDY = "sandy"
    WHITE = "white"
    UNKNOWN = "unknown"


class Race(str, Enum):
    AMERICAN_INDIAN = "american_indian_or_alaska_native"
    ASIAN = "asian"
    BLACK = "black_or_african_american"
    PACIFIC_ISLANDER = "native_hawaiian_or_other_pacific_islander"
    WHITE = "white"


class Profile(Strict):
    """Everything we know about the applicant. All fields nullable."""

    name: Name
    other_names: list[Name]
    a_number: str | None = Field(description="Alien Registration Number, 9 digits, no 'A' prefix")
    uscis_online_account_number: str | None
    ssn: str | None = Field(description="9 digits, no dashes")
    date_of_birth: str | None
    sex: Sex | None
    city_of_birth: str | None
    country_of_birth: str | None
    country_of_citizenship: str | None
    date_became_permanent_resident: str | None = Field(
        description="'Resident Since' date on the green card"
    )
    passport_number: str | None
    passport_expiration: str | None

    daytime_phone: str | None
    mobile_phone: str | None
    email: str | None

    physical_address: Address | None
    physical_address_since: str | None
    mailing_address: Address | None = Field(description="Only if different from physical address")
    previous_addresses: list[AddressPeriod]

    hispanic_or_latino: bool | None
    races: list[Race]
    height_feet: int | None
    height_inches: int | None
    weight_lbs: int | None
    eye_color: EyeColor | None
    hair_color: HairColor | None

    marital_status: MaritalStatus | None
    times_married: int | None
    spouse: Spouse | None

    children: list[Child]
    employment: list[Employment] = Field(description="Most recent first")
    trips_outside_us: list[Trip] = Field(description="Most recent first")


class DocumentType(str, Enum):
    PASSPORT = "passport"
    GREEN_CARD = "green_card"
    EAD = "employment_authorization_card"
    USCIS_NOTICE = "uscis_notice"
    I94 = "i94_or_travel_history"
    BIRTH_CERTIFICATE = "birth_certificate"
    MARRIAGE_CERTIFICATE = "marriage_certificate"
    DIVORCE_DECREE = "divorce_decree"
    DRIVERS_LICENSE = "drivers_license_or_state_id"
    SSN_CARD = "social_security_card"
    TAX_RETURN = "tax_return"
    PAY_STUB_OR_W2 = "pay_stub_or_w2"
    EMPLOYMENT_LETTER = "employment_verification_letter"
    LEASE_OR_UTILITY = "lease_or_utility_bill"
    RESUME = "resume"
    QUESTIONNAIRE = "client_questionnaire_or_notes"
    OTHER = "other"


class DocumentExtraction(Strict):
    document_type: DocumentType
    summary: str = Field(description="One sentence: what this document is and whose it is")
    profile: Profile
    uncertain_fields: list[str] = Field(
        description="Dotted paths of profile fields whose values were hard to read or inferred"
    )
    observations: list[str] = Field(
        description="Anything a reviewing attorney should know (expired document, name mismatch, "
        "unreadable section, document belongs to someone other than the applicant, ...)"
    )
    # Set by the MRZ / barcode readers, never by the model: left out of the schema it decodes against.
    machine_read: SkipJsonSchema[bool] = False
