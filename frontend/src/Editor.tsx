import { createContext, useContext, useState } from "react";
import type { Conflict, Issue, Json, Source } from "./api";
import { emptySpouse, templates, type FieldSpec, type Section } from "./fields";

// --- path helpers ----------------------------------------------------------

type Obj = { [k: string]: Json };

export function getPath(root: Json, path: string): Json {
  if (!path) return root;
  return path.split(".").reduce<Json>((cur, key) => {
    if (cur === null || typeof cur !== "object") return null;
    return (cur as Obj)[key] ?? null;
  }, root);
}

// Objects the backend requires in full when they first come into existence.
const MAKERS: Record<string, () => Json> = {
  spouse: emptySpouse as () => Json,
  physical_address: templates.address as () => Json,
  mailing_address: templates.address as () => Json,
};

export function setPath<T extends Json>(root: T, path: string, value: Json): T {
  const keys = path.split(".");
  const clone = structuredClone(root) as Obj;
  let cur: Obj = clone;
  keys.slice(0, -1).forEach((key, i) => {
    if (cur[key] === null || cur[key] === undefined) {
      const maker = MAKERS[keys.slice(0, i + 1).join(".")];
      cur[key] = maker ? maker() : {};
    }
    cur = cur[key] as Obj;
  });
  cur[keys[keys.length - 1]] = value;
  return clone as T;
}

const join = (a: string, b: string) => (a && b ? `${a}.${b}` : a || b);

// --- review context ---------------------------------------------------------

export interface ReviewState {
  data: Obj; // { ...profile, answers }
  onChange: (path: string, value: Json) => void;
  provenance: Record<string, Source[]>;
  conflicts: Record<string, Conflict>;
  uncertain: Record<string, string[]>; // path -> filenames that flagged it
  issues: Record<string, Issue[]>;
  onViewSource: (path: string, filename: string) => void;
  verified: (path: string) => boolean;
}

const Ctx = createContext<ReviewState>(null as unknown as ReviewState);

export function Review({ state, sections }: { state: ReviewState; sections: Section[] }) {
  return (
    <Ctx.Provider value={state}>
      {sections.map((s) => (
        <section key={s.id} id={`section-${s.id}`} className="card section">
          <h2>{s.title}</h2>
          <div className="grid">
            {s.fields.map((f) => (
              <Field key={f.path} spec={f} base="" />
            ))}
          </div>
        </section>
      ))}
    </Ctx.Provider>
  );
}

// --- field rendering --------------------------------------------------------

function Annotations({ path }: { path: string }) {
  const { data, provenance, conflicts, uncertain, issues, onChange, onViewSource, verified } = useContext(Ctx);
  const sources = provenance[path];
  const conflict = conflicts[path];
  const flaggedBy = uncertain[path];
  const own = issues[path] ?? [];
  const label = (v: Json) => (v !== null && typeof v === "object" ? summarize(v) : String(v));
  // Readings that don't count as a conflict but do differ, e.g. a shorter surname on a pay stub.
  const current = JSON.stringify(getPath(data, path));
  const otherReadings = (path.includes("name.") ? sources ?? [] : []).filter(
    (s, i, all) => s.filename && JSON.stringify(s.value) !== current
      && all.findIndex((x) => JSON.stringify(x.value) === JSON.stringify(s.value)) === i,
  );
  return (
    <>
      {sources?.length > 0 && !conflict && (
        <div className="source">
          {verified(path) && <span className="source-checked" title="Checked against the document">✓ </span>}
          from{" "}
          {unique(sources.flatMap((s) => (s.filename ? [s.filename] : s.filenames ?? []))).map((fn) => (
            <button key={fn} type="button" className="source-link" title="See this in the document" onClick={() => onViewSource(path, fn)}>{fn}</button>
          ))}
        </div>
      )}
      {!conflict && otherReadings.length > 0 && (
        <div className="also-read">
          Also appears as{" "}
          {otherReadings.map((s, i) => (
            <button key={i} type="button" className="link small" onClick={() => onChange(path, s.value)}>
              {label(s.value)} <span className="muted">({s.filename})</span>
            </button>
          ))}
        </div>
      )}
      {conflict && (
        <div className="conflict">
          {conflict.chosen_from === "your entry"
            ? <><strong>A document says otherwise.</strong> Keeping your entry.</>
            : <><strong>Documents disagree.</strong> Using {conflict.chosen_from}.</>}
          {conflict.values.map((v, i) => (
            <button key={i} type="button" className="chip" onClick={() => onChange(path, v.value)}>
              {label(v.value)} <span className="muted">({v.filenames.join(", ")})</span>
            </button>
          ))}
          <div className="source">
            See in:{" "}
            {unique(conflict.values.flatMap((v) => v.filenames)).map((fn) => (
              <button key={fn} type="button" className="source-link" onClick={() => onViewSource(path, fn)}>{fn}</button>
            ))}
          </div>
        </div>
      )}
      {flaggedBy && <div className="uncertain">Hard to read in {flaggedBy.join(", ")}: please verify.</div>}
      {own.map((i, k) => (
        <div key={k} className={`issue ${i.severity}`}>{i.message}</div>
      ))}
    </>
  );
}

const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
  "October", "November", "December"];

/** The date in words, whatever the browser's regional format. A value the date box can't show isn't hidden. */
function DateNote({ value }: { value: Json }) {
  if (!value) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value));
  if (!m) return <div className="issue error">Couldn't read this date: "{String(value)}". Please enter it.</div>;
  return <div className="date-words">{MONTH_NAMES[Number(m[2]) - 1]} {Number(m[3])}, {m[1]}</div>;
}

function fieldClass({ conflicts, issues, uncertain }: ReviewState, path: string, wide?: boolean) {
  const sev = issues[path]?.some((i) => i.severity === "error") ? "has-error" : "";
  return ["field", wide ? "wide" : "", conflicts[path] ? "has-conflict" : "", uncertain[path] ? "has-uncertain" : "", sev]
    .filter(Boolean)
    .join(" ");
}

function Field({ spec, base }: { spec: FieldSpec; base: string }) {
  const ctx = useContext(Ctx);
  const { data, onChange } = ctx;
  const path = join(base, spec.path);
  const value = getPath(data, path);
  const id = `f-${path}`;

  switch (spec.kind) {
    case "text":
    case "email":
    case "tel":
    case "date":
      return (
        <div className={fieldClass(ctx, path, spec.kind !== "date" && spec.wide)} data-path={path}>
          <label htmlFor={id}>{spec.label}</label>
          <input
            id={id}
            type={spec.kind === "text" ? "text" : spec.kind}
            value={(value as string) ?? ""}
            placeholder={spec.kind === "text" ? spec.hint : undefined}
            onChange={(e) => onChange(path, e.target.value === "" ? null : e.target.value)}
          />
          {spec.kind === "date" && <DateNote value={value} />}
          <Annotations path={path} />
        </div>
      );
    case "number":
      return (
        <div className={fieldClass(ctx, path)} data-path={path}>
          <label htmlFor={id}>{spec.label}</label>
          <input
            id={id}
            type="number"
            min={0}
            value={(value as number | null) ?? ""}
            onChange={(e) => onChange(path, e.target.value === "" ? null : Number(e.target.value))}
          />
          <Annotations path={path} />
        </div>
      );
    case "select":
      return (
        <div className={fieldClass(ctx, path, spec.options.some((o) => o.label.length > 30))} data-path={path}>
          <label htmlFor={id}>{spec.label}</label>
          <select id={id} value={(value as string) ?? ""} onChange={(e) => onChange(path, e.target.value || null)}>
            <option value="">—</option>
            {spec.options.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </select>
          <Annotations path={path} />
        </div>
      );
    case "multiselect": {
      const selected = (value as string[]) ?? [];
      return (
        <div className={fieldClass(ctx, path, true)} data-path={path}>
          <span className="label">{spec.label}</span>
          <div className="checks">
            {spec.options.map((o) => (
              <label key={o.value} className="check">
                <input
                  type="checkbox"
                  checked={selected.includes(o.value)}
                  onChange={(e) =>
                    onChange(path, e.target.checked ? [...selected, o.value] : selected.filter((v) => v !== o.value))
                  }
                />
                {o.label}
              </label>
            ))}
          </div>
          <Annotations path={path} />
        </div>
      );
    }
    case "yesno":
      return (
        <div className={fieldClass(ctx, path, true)} data-path={path}>
          <span className="label">{spec.label}</span>
          <div className="segmented" role="radiogroup" aria-label={spec.label}>
            {([[true, "Yes"], [false, "No"], [null, "Not answered"]] as const).map(([v, l]) => (
              <button
                key={l}
                type="button"
                role="radio"
                aria-checked={value === v}
                className={value === v ? "on" : ""}
                onClick={() => onChange(path, v)}
              >
                {l}
              </button>
            ))}
          </div>
          <Annotations path={path} />
        </div>
      );
    case "name":
      return (
        <fieldset className="group wide" data-path={path}>
          {spec.label && <legend>{spec.label}</legend>}
          <div className="grid">
            <Field spec={{ kind: "text", path: "family_name", label: "Family name" }} base={path} />
            <Field spec={{ kind: "text", path: "given_name", label: "Given name" }} base={path} />
            <Field spec={{ kind: "text", path: "middle_name", label: "Middle name" }} base={path} />
          </div>
        </fieldset>
      );
    case "address":
      return <AddressField path={path} label={spec.label} optional={spec.optional} />;
    case "list":
      return <ListField spec={spec} path={path} />;
  }
}

function AddressField({ path, label, optional }: { path: string; label: string; optional?: boolean }) {
  const { data, onChange, conflicts } = useContext(Ctx);
  const value = getPath(data, path);
  if (optional && value === null) {
    return (
      <fieldset className="group wide" data-path={path}>
        {label && <legend>{label}</legend>}
        <button type="button" className="link" onClick={() => onChange(path, templates.address())}>
          + Add a separate mailing address
        </button>
      </fieldset>
    );
  }
  const sub = (p: string, l: string, wide = false): FieldSpec => ({ kind: "text", path: p, label: l, wide });
  return (
    <fieldset className={`group wide ${conflicts[path] ? "has-conflict" : ""}`} data-path={path}>
      {label && (
        <legend>
          {label}
          {optional && (
            <button type="button" className="link small" onClick={() => onChange(path, null)}>remove</button>
          )}
        </legend>
      )}
      <div className="grid">
        <Field spec={sub("street", "Street number and name", true)} base={path} />
        <Field spec={{ kind: "select", path: "unit_type", label: "Unit", options: [
          { value: "APT", label: "Apt." }, { value: "STE", label: "Ste." }, { value: "FLR", label: "Flr." }] }} base={path} />
        <Field spec={sub("unit_number", "Unit number")} base={path} />
        <Field spec={sub("city", "City or town")} base={path} />
        <Field spec={sub("state", "State")} base={path} />
        <Field spec={sub("zip_code", "ZIP code")} base={path} />
        <Field spec={sub("province", "Province")} base={path} />
        <Field spec={sub("postal_code", "Postal code")} base={path} />
        <Field spec={sub("country", "Country")} base={path} />
        <Field spec={sub("in_care_of", "In care of")} base={path} />
      </div>
      <Annotations path={path} />
    </fieldset>
  );
}

function ListField({ spec, path }: { spec: Extract<FieldSpec, { kind: "list" }>; path: string }) {
  const { data, onChange } = useContext(Ctx);
  const items = (getPath(data, path) as Json[]) ?? [];
  const [open, setOpen] = useState(true);
  const move = (i: number, d: number) => {
    const next = [...items];
    [next[i], next[i + d]] = [next[i + d], next[i]];
    onChange(path, next);
  };
  return (
    <fieldset className="group wide list" data-path={path}>
      <legend>
        <button type="button" className="link" onClick={() => setOpen(!open)} aria-expanded={open}>
          {open ? "▾" : "▸"} {spec.label} <span className="muted">({items.length})</span>
        </button>
      </legend>
      <Annotations path={path} />
      {open && (
        <>
          {items.map((_, i) => (
            <div key={i} className="list-item" data-path={`${path}.${i}`}>
              <div className="list-head">
                <span>{spec.itemLabel} {i + 1}</span>
                <span className="actions">
                  <button type="button" className="link small" disabled={i === 0} onClick={() => move(i, -1)} aria-label="Move up">↑</button>
                  <button type="button" className="link small" disabled={i === items.length - 1} onClick={() => move(i, 1)} aria-label="Move down">↓</button>
                  <button type="button" className="link small danger" onClick={() => onChange(path, items.filter((__, j) => j !== i))}>Remove</button>
                </span>
              </div>
              <div className="grid">
                {spec.item.map((f) => (
                  <Field key={f.path || f.kind} spec={f} base={`${path}.${i}`} />
                ))}
              </div>
              <Annotations path={`${path}.${i}`} />
            </div>
          ))}
          <button type="button" className="link" onClick={() => onChange(path, [...items, spec.template() as Json])}>
            + Add {spec.itemLabel.toLowerCase()}
          </button>
        </>
      )}
    </fieldset>
  );
}

function unique<T>(xs: T[]): T[] {
  return [...new Set(xs)];
}

function summarize(v: Json): string {
  if (v === null || typeof v !== "object") return String(v);
  return Object.values(v as Obj)
    .filter((x) => x !== null && typeof x !== "object")
    .join(", ");
}
