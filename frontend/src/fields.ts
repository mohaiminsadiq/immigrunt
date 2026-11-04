// Declarative description of the review screen, organized by N-400 part.
// Paths are dotted paths into the profile (or "answers.*" for N-400 answers).

export type Option = { value: string; label: string };

export type FieldSpec =
  | { kind: "text" | "date" | "email" | "tel"; path: string; label: string; hint?: string; wide?: boolean }
  | { kind: "number"; path: string; label: string }
  | { kind: "select"; path: string; label: string; options: Option[] }
  | { kind: "multiselect"; path: string; label: string; options: Option[] }
  | { kind: "yesno"; path: string; label: string }
  | { kind: "name"; path: string; label: string }
  | { kind: "address"; path: string; label: string; optional?: boolean }
  | { kind: "list"; path: string; label: string; itemLabel: string; item: FieldSpec[]; template: () => object };

export interface Section {
  id: string;
  title: string;
  fields: FieldSpec[];
}

const opts = (...pairs: [string, string][]): Option[] => pairs.map(([value, label]) => ({ value, label }));

const emptyAddress = () => ({
  in_care_of: null, street: null, unit_type: null, unit_number: null, city: null, state: null,
  zip_code: null, province: null, postal_code: null, country: null,
});
const emptyName = () => ({ family_name: null, given_name: null, middle_name: null });

export const emptySpouse = () => ({
  name: emptyName(), date_of_birth: null, date_of_marriage: null, a_number: null, times_married: null,
  employer: null, is_us_citizen: null, citizen_by_birth: null, date_became_citizen: null,
});

export const templates = { address: emptyAddress, name: emptyName };

export const ELIGIBILITY = opts(
  ["A", "A. General provision (permanent resident 5 years)"],
  ["B", "B. Spouse of U.S. citizen (permanent resident 3 years)"],
  ["C", "C. VAWA"],
  ["D", "D. Spouse of U.S. citizen in qualified employment abroad"],
  ["E", "E. Military service during hostilities"],
  ["F", "F. One year of honorable military service"],
  ["G", "G. Other"],
);

export const SECTIONS: Section[] = [
  {
    id: "eligibility",
    title: "Part 1 · Eligibility & applicant choices",
    fields: [
      { kind: "select", path: "answers.eligibility", label: "Basis of eligibility", options: ELIGIBILITY },
      { kind: "date", path: "answers.planned_filing_date", label: "Planned filing date (defaults to today)" },
      { kind: "text", path: "answers.eligibility_other_explanation", label: "Explanation (if G. Other)", wide: true },
      { kind: "yesno", path: "answers.parent_us_citizen_before_18", label: "Parent was a U.S. citizen before applicant turned 18? (Item 10)" },
      { kind: "yesno", path: "answers.disability_exception", label: "Requesting disability exception / filing N-648? (Item 11)" },
      { kind: "yesno", path: "answers.request_ssa_card", label: "Request a Social Security card? (Item 12.a)" },
      { kind: "yesno", path: "answers.ssa_consent", label: "Consent to disclosure to SSA? (Item 12.c)" },
    ],
  },
  {
    id: "personal",
    title: "Part 2 · Information about you",
    fields: [
      { kind: "name", path: "name", label: "Current legal name" },
      { kind: "list", path: "other_names", label: "Other names used since birth", itemLabel: "Name",
        item: [{ kind: "name", path: "", label: "" }], template: emptyName },
      { kind: "text", path: "a_number", label: "A-Number", hint: "9 digits" },
      { kind: "text", path: "uscis_online_account_number", label: "USCIS online account #" },
      { kind: "text", path: "ssn", label: "Social Security number" },
      { kind: "date", path: "date_of_birth", label: "Date of birth" },
      { kind: "select", path: "sex", label: "Sex", options: opts(["M", "Male"], ["F", "Female"]) },
      { kind: "date", path: "date_became_permanent_resident", label: "Permanent resident since" },
      { kind: "text", path: "city_of_birth", label: "City of birth" },
      { kind: "text", path: "country_of_birth", label: "Country of birth" },
      { kind: "text", path: "country_of_citizenship", label: "Country of citizenship" },
      { kind: "text", path: "passport_number", label: "Passport number" },
    ],
  },
  {
    id: "biographic",
    title: "Part 3 · Biographic information",
    fields: [
      { kind: "yesno", path: "hispanic_or_latino", label: "Hispanic or Latino?" },
      { kind: "multiselect", path: "races", label: "Race", options: opts(
        ["american_indian_or_alaska_native", "American Indian or Alaska Native"], ["asian", "Asian"],
        ["black_or_african_american", "Black or African American"],
        ["native_hawaiian_or_other_pacific_islander", "Native Hawaiian or Other Pacific Islander"], ["white", "White"]) },
      { kind: "number", path: "height_feet", label: "Height (feet)" },
      { kind: "number", path: "height_inches", label: "Height (inches)" },
      { kind: "number", path: "weight_lbs", label: "Weight (lbs)" },
      { kind: "select", path: "eye_color", label: "Eye color", options: opts(
        ["black", "Black"], ["blue", "Blue"], ["brown", "Brown"], ["gray", "Gray"], ["green", "Green"],
        ["hazel", "Hazel"], ["maroon", "Maroon"], ["pink", "Pink"], ["unknown", "Unknown/Other"]) },
      { kind: "select", path: "hair_color", label: "Hair color", options: opts(
        ["bald", "Bald"], ["black", "Black"], ["blond", "Blond"], ["brown", "Brown"], ["gray", "Gray"],
        ["red", "Red"], ["sandy", "Sandy"], ["white", "White"], ["unknown", "Unknown/Other"]) },
    ],
  },
  {
    id: "residence",
    title: "Part 4 · Residence",
    fields: [
      { kind: "address", path: "physical_address", label: "Current physical address" },
      { kind: "date", path: "physical_address_since", label: "Living there since" },
      { kind: "address", path: "mailing_address", label: "Mailing address (only if different)", optional: true },
      { kind: "list", path: "previous_addresses", label: "Previous addresses (last 5 years, most recent first)",
        itemLabel: "Address", template: () => ({ address: emptyAddress(), date_from: null, date_to: null }),
        item: [
          { kind: "address", path: "address", label: "" },
          { kind: "date", path: "date_from", label: "From" },
          { kind: "date", path: "date_to", label: "To" },
        ] },
    ],
  },
  {
    id: "marital",
    title: "Part 5 · Marital history",
    fields: [
      { kind: "select", path: "marital_status", label: "Marital status", options: opts(
        ["single", "Single, never married"], ["married", "Married"], ["divorced", "Divorced"],
        ["widowed", "Widowed"], ["separated", "Separated"], ["annulled", "Marriage annulled"]) },
      { kind: "number", path: "times_married", label: "Times married" },
      { kind: "name", path: "spouse.name", label: "Current spouse's legal name" },
      { kind: "date", path: "spouse.date_of_birth", label: "Spouse's date of birth" },
      { kind: "date", path: "spouse.date_of_marriage", label: "Date of marriage" },
      { kind: "text", path: "spouse.a_number", label: "Spouse's A-Number" },
      { kind: "number", path: "spouse.times_married", label: "Times spouse has been married" },
      { kind: "yesno", path: "spouse.is_us_citizen", label: "Spouse is a U.S. citizen?" },
      { kind: "yesno", path: "spouse.citizen_by_birth", label: "Citizen by birth in the U.S.?" },
      { kind: "date", path: "spouse.date_became_citizen", label: "Date spouse became a citizen" },
      { kind: "text", path: "spouse.employer", label: "Spouse's current employer" },
    ],
  },
  {
    id: "children",
    title: "Part 6 · Children",
    fields: [
      { kind: "list", path: "children", label: "Sons and daughters", itemLabel: "Child",
        template: () => ({ full_name: null, date_of_birth: null, residence: null, relationship: null }),
        item: [
          { kind: "text", path: "full_name", label: "Full name" },
          { kind: "date", path: "date_of_birth", label: "Date of birth" },
          { kind: "select", path: "residence", label: "Residence", options: opts(
            ["resides with me", "Resides with me"], ["does not reside with me", "Does not reside with me"],
            ["unknown/missing", "Unknown / missing"]) },
          { kind: "select", path: "relationship", label: "Relationship", options: opts(
            ["biological son or daughter", "Biological"], ["stepchild", "Stepchild"],
            ["legally adopted son or daughter", "Legally adopted"]) },
        ] },
    ],
  },
  {
    id: "employment",
    title: "Part 7 · Employment & schools",
    fields: [
      { kind: "list", path: "employment", label: "Last 5 years, most recent first", itemLabel: "Entry",
        template: () => ({ employer_or_school: null, city: null, state_or_province: null, zip_or_postal_code: null,
          country: null, date_from: null, date_to: null, occupation_or_field_of_study: null }),
        item: [
          { kind: "text", path: "employer_or_school", label: "Employer or school", wide: true },
          { kind: "text", path: "occupation_or_field_of_study", label: "Occupation / field of study" },
          { kind: "text", path: "city", label: "City" },
          { kind: "text", path: "state_or_province", label: "State / province" },
          { kind: "text", path: "zip_or_postal_code", label: "ZIP / postal code" },
          { kind: "text", path: "country", label: "Country" },
          { kind: "date", path: "date_from", label: "From" },
          { kind: "date", path: "date_to", label: "To (blank = present)" },
        ] },
    ],
  },
  {
    id: "travel",
    title: "Part 8 · Time outside the U.S.",
    fields: [
      { kind: "list", path: "trips_outside_us", label: "Trips over 24 hours, most recent first", itemLabel: "Trip",
        template: () => ({ date_left_us: null, date_returned_us: null, countries: null }),
        item: [
          { kind: "date", path: "date_left_us", label: "Left U.S." },
          { kind: "date", path: "date_returned_us", label: "Returned" },
          { kind: "text", path: "countries", label: "Countries", wide: true },
        ] },
    ],
  },
  {
    id: "contact",
    title: "Part 11 · Contact information",
    fields: [
      { kind: "tel", path: "daytime_phone", label: "Daytime phone" },
      { kind: "tel", path: "mobile_phone", label: "Mobile phone" },
      { kind: "email", path: "email", label: "Email" },
    ],
  },
];
