import type { AnalysisResult, Finding } from "./api";

const GROUPS: { severity: Finding["severity"]; label: string; note: string }[] = [
  { severity: "critical", label: "Likely rejection or denial", note: "Fix or explain these before filing." },
  { severity: "risk", label: "Officer likely to question", note: "Prepare evidence or an explanation." },
  { severity: "verify", label: "Confirm with the applicant", note: "Possibly fine, but worth checking." },
  { severity: "info", label: "Good to know", note: "" },
];

const mdy = (iso: string | null) => {
  if (!iso) return "–";
  const [y, m, d] = iso.split("-");
  return `${m}/${d}/${y}`;
};

export function AnalysisPanel({ analysis, onJump }: { analysis: AnalysisResult | null; onJump: (e: React.MouseEvent, path: string) => void }) {
  if (!analysis) return null;
  const { metrics: m, findings, questions } = analysis;
  const short = m.days_present !== null && m.days_required !== null && m.days_present < m.days_required;
  return (
    <section className="card section analysis" id="filing-analysis">
      <h2>Filing analysis</h2>
      <p className="muted small">
        What a USCIS officer could find by cross-checking this form, as of the {mdy(analysis.filing_date)} filing date.
        Every flag cites its source. This is an aid for the reviewing attorney, not legal advice.
      </p>
      {!analysis.complete && (
        <div className="analysis-incomplete">
          Results are provisional: basis of eligibility, date of birth, resident date or current address is still missing.
        </div>
      )}

      {m.statutory_years !== null && (
        <dl className="metrics">
          <div className={short ? "bad" : ""}>
            <dt>Days in the US</dt>
            <dd>{m.days_present ?? "–"} <span className="muted">of {m.days_required} needed</span></dd>
          </div>
          <div><dt>Days abroad</dt><dd>{m.days_abroad ?? "–"} <span className="muted">in {m.statutory_years} years</span></dd></div>
          <div className={(m.longest_absence_days ?? 0) > 180 ? "bad" : ""}>
            <dt>Longest absence in the period</dt><dd>{m.longest_absence_days ?? "–"} <span className="muted">days (limit 180)</span></dd>
          </div>
          <div><dt>Earliest filing</dt><dd>{mdy(m.earliest_filing_date)}</dd></div>
        </dl>
      )}

      {findings.length === 0 && <p>No issues found in the information entered so far.</p>}

      {GROUPS.map(({ severity, label, note }) => {
        const group = findings.filter((f) => f.severity === severity);
        if (!group.length) return null;
        return (
          <div key={severity} className="finding-group">
            <h3>{label} ({group.length})</h3>
            {note && <p className="muted small">{note}</p>}
            <ul className="findings">
              {group.map((f, i) => (
                <li key={i} className={`finding ${f.severity}`}>
                  <div className="finding-title">
                    <a href={`#f-${f.path}`} onClick={(e) => onJump(e, f.path)}>{f.title}</a>
                    <span className="muted small">{f.category}</span>
                  </div>
                  <div>{f.detail}</div>
                  {f.action && <div className="finding-action"><strong>What to do:</strong> {f.action}</div>}
                  {f.authority && (
                    <a className="small" href={f.authority.url} target="_blank" rel="noreferrer">{f.authority.label}</a>
                  )}
                </li>
              ))}
            </ul>
          </div>
        );
      })}

      <div className="finding-group">
        <h3>Ask the applicant</h3>
        <p className="muted small">The form can't show these, but officers look into them and they decide many cases.</p>
        <ul className="findings">
          {questions.map((q) => (
            <li key={q.topic} className="finding question">
              <div className="finding-title"><strong>{q.question}</strong><span className="muted small">{q.topic}</span></div>
              <div>{q.why}</div>
              <a className="small" href={q.authority.url} target="_blank" rel="noreferrer">{q.authority.label}</a>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
