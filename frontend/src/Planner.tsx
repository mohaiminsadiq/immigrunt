import { useEffect, useState } from "react";
import { getPlan, mdy, type CaseData, type Plan } from "./tools-api";

const daysBetween = (a: string, b: string) => Math.round((Date.parse(b) - Date.parse(a)) / 86_400_000);

export function PlannerPanel({ data, onUseDate }: { data: CaseData; onUseDate: (iso: string) => void }) {
  const [left, setLeft] = useState("");
  const [back, setBack] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const t = setTimeout(() => {
      getPlan(data, left || back ? { date_left_us: left || null, date_returned_us: back || null } : null)
        .then((p) => { setPlan(p); setError(null); })
        .catch((e) => setError((e as Error).message));
    }, 250);
    return () => clearTimeout(t);
  }, [data, left, back]);

  const planned = (data.answers.planned_filing_date as string | null) ?? null;
  return (
    <section className="card section tool">
      <h2>Filing date planner</h2>
      {error && <div className="banner error" role="alert">{error}</div>}
      {plan && !plan.ready && <p>{plan.message}</p>}
      {plan?.ready && (
        <>
          <p className="muted small">
            Uses the {plan.statutory_years}-year rule and {plan.days_required} days in the US, with the trips on the form.
            <a className="small" href={plan.authority.url} target="_blank" rel="noreferrer"> {plan.authority.label}</a>
          </p>
          <div className="plan-dates">
            <DateCard label="Earliest clean filing date" iso={plan.current.clean_date}
              note="No absence over 180 days in the period" onUse={onUseDate} planned={planned} />
            {plan.current.rebuttal_date && (
              <DateCard label="Earliest with rebuttal evidence" iso={plan.current.rebuttal_date}
                note="A trip of 181 to 364 days is presumed to break residence, so this needs proof" onUse={onUseDate} planned={planned} />
            )}
          </div>
          <p className="small"><strong>What sets this date:</strong> {plan.current.reasons.join("; ")}.</p>

          {plan.constraints.length > 0 && (
            <>
              <h3>Fixed dates</h3>
              <ul className="plan-list small">
                {plan.constraints.map((c) => <li key={c.label}><span>{c.label}</span><span>{mdy(c.date)}</span></li>)}
              </ul>
            </>
          )}

          <h3>What would a trip do?</h3>
          <div className="row">
            <label className="plan-input">Leaves US <input type="date" value={left} onChange={(e) => setLeft(e.target.value)} /></label>
            <label className="plan-input">Returns <input type="date" value={back} onChange={(e) => setBack(e.target.value)} /></label>
            {(left || back) && <button type="button" className="link small" onClick={() => { setLeft(""); setBack(""); }}>Clear</button>}
          </div>
          {plan.with_trip && (
            <div className="plan-dates">
              {plan.with_trip.clean_date && plan.with_trip.clean_date < left && (
                <DateCard label="Filing before the trip" iso={plan.with_trip.clean_date}
                  note="Residence must still continue until the oath" onUse={onUseDate} planned={planned} />
              )}
              <DateCard label="Filing after the return" iso={plan.with_trip.after_return_date ?? null}
                note={delayNote(plan.current.clean_date, plan.with_trip.after_return_date ?? null)} onUse={onUseDate} planned={planned} />
              {plan.with_trip.rebuttal_after_return_date && (
                <DateCard label="After the return, with rebuttal evidence" iso={plan.with_trip.rebuttal_after_return_date}
                  note="Needs proof that residence continued" onUse={onUseDate} planned={planned} />
              )}
            </div>
          )}
          {plan.notes.length > 0 && (
            <ul className="findings plan-notes">
              {plan.notes.map((n, i) => <li key={i} className={`finding ${n.severity}`}>{n.text}</li>)}
            </ul>
          )}
        </>
      )}
    </section>
  );
}

function delayNote(before: string | null, after: string | null) {
  if (!before || !after) return "No date found within 8 years";
  const days = daysBetween(before, after);
  if (days <= 0) return "No delay";
  return days >= 60 ? `About ${Math.round(days / 30.4)} months later than without the trip` : `${days} days later than without the trip`;
}

function DateCard({ label, iso, note, onUse, planned }: {
  label: string; iso: string | null; note: string; onUse: (iso: string) => void; planned: string | null;
}) {
  return (
    <div className="plan-date">
      <div className="muted small">{label}</div>
      <div className="plan-value">{iso ? mdy(iso) : "None found"}</div>
      <div className="small">{note}</div>
      {iso && (planned === iso
        ? <div className="small plan-used">Set as the planned filing date</div>
        : <button type="button" className="link small" onClick={() => onUse(iso)}>Use as planned filing date</button>)}
    </div>
  );
}
