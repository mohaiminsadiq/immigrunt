"""Synthetic test data (fictional person)."""

from app.consolidate import empty_profile
from app.forms.n400 import Eligibility, N400Answers
from app.schema import Profile


def sample_profile() -> Profile:
    p = empty_profile().model_dump()
    p.update(
        name={"family_name": "Rivera", "given_name": "Elena", "middle_name": "Sofia"},
        other_names=[{"family_name": "Morales", "given_name": "Elena", "middle_name": None}],
        a_number="012345678",
        ssn="123-45-6789",
        date_of_birth="1988-04-12",
        sex="F",
        country_of_birth="Mexico",
        country_of_citizenship="Mexico",
        date_became_permanent_resident="2019-06-03",
        daytime_phone="(512) 555-0142",
        email="elena.rivera@example.com",
        physical_address={
            "in_care_of": None, "street": "1200 Barton Springs Rd", "unit_type": "APT", "unit_number": "4B",
            "city": "Austin", "state": "TX", "zip_code": "78704", "province": None, "postal_code": None,
            "country": "United States",
        },
        physical_address_since="2022-08-01",
        previous_addresses=[{
            "address": {"in_care_of": None, "street": "88 Elm St", "unit_type": None, "unit_number": None,
                        "city": "Houston", "state": "TX", "zip_code": "77002", "province": None,
                        "postal_code": None, "country": "United States"},
            "date_from": "2019-06-03", "date_to": "2022-07-31",
        }],
        hispanic_or_latino=True,
        races=["white"],
        height_feet=5, height_inches=4, weight_lbs=135,
        eye_color="brown", hair_color="black",
        marital_status="married",
        times_married=1,
        spouse={
            "name": {"family_name": "Rivera", "given_name": "Daniel", "middle_name": None},
            "date_of_birth": "1986-11-30", "date_of_marriage": "2018-02-14", "a_number": None,
            "times_married": 1, "employer": None, "is_us_citizen": True, "citizen_by_birth": True,
            "date_became_citizen": None,
        },
        children=[{"full_name": "Lucas Rivera", "date_of_birth": "2020-09-01",
                   "residence": "resides with me", "relationship": "biological son or daughter"}],
        employment=[
            {"employer_or_school": "Acme Health", "city": "Austin", "state_or_province": "TX",
             "zip_or_postal_code": "78701", "country": "United States", "date_from": "2022-09-01",
             "date_to": None, "occupation_or_field_of_study": "Registered Nurse"},
            {"employer_or_school": "Houston Methodist", "city": "Houston", "state_or_province": "TX",
             "zip_or_postal_code": "77030", "country": "United States", "date_from": "2019-07-15",
             "date_to": "2022-08-15", "occupation_or_field_of_study": "Nurse"},
        ],
        trips_outside_us=[{"date_left_us": "2023-12-20", "date_returned_us": "2024-01-05", "countries": "Mexico"}],
    )
    return Profile.model_validate(p)


def sample_answers() -> N400Answers:
    return N400Answers(
        eligibility=Eligibility.SPOUSE_OF_CITIZEN,
        parent_us_citizen_before_18=False,
        disability_exception=False,
        request_ssa_card=False,
    )
