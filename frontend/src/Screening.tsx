import { useEffect, useState } from "react";
import type { Finding, Json } from "./api";
import { getScreeningQuestions, type ScreeningQuestion } from "./tools-api";

const CHOICES = [["yes", "Yes"], ["no", "No"], ["discuss", "Discuss"]] as const;

export function ScreeningPanel({ screening, findings, onAnswer }: {
  screening: { [id: string]: Json };
  findings: Finding[];
  onAnswer: (id: string, value: string | null) => void;
}) {
  const [questions, setQuestions] = useState<ScreeningQuestion[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getScreeningQuestions().then(setQuestions).catch((e) => setError((e as Error).message));
  }, []);

  const groups = [...new Set(questions.map((q) => q.group))];
  const byPath = Object.fromEntries(findings.map((f) => [f.path, f]));
  const answered = questions.filter((q) => screening[q.id]).length;

  return (
    <section className="card section tool">
      <h2>Part 9 risk screening</h2>
      <div className="notice">
        <strong>These answers are never written to the PDF.</strong> Part 9 is sworn, so the applicant answers it personally.
        Record what they tell you here to see what each answer could mean. Severity is our own triage, not a legal conclusion.
      </div>
      {error && <div className="banner error" role="alert">{error}</div>}
      <p className="muted small">{answered} of {questions.length} asked. Closely related items are asked together.</p>

      {groups.map((group) => (
        <div key={group}>
          <h3>{group}</h3>
          <ul className="screen-list">
            {questions.filter((q) => q.group === group).map((q) => {
              const finding = byPath[`answers.screening.${q.id}`];
              return (
                <li key={q.id} className={`screen-item ${finding?.severity ?? ""}`} data-path={`answers.screening.${q.id}`}>
                  <div className="screen-row">
                    <span className="screen-number">{q.number}</span>
                    <span className="screen-question">{q.question}</span>
                    <span className="segmented" role="radiogroup" aria-label={`Item ${q.number}`}>
                      {CHOICES.map(([value, label]) => (
                        <label key={value} className={screening[q.id] === value ? "on" : ""}>
                          <input type="radio" name={`screen-${q.id}`} checked={screening[q.id] === value}
                            onChange={() => onAnswer(q.id, value)}
                            onClick={() => { if (screening[q.id] === value) onAnswer(q.id, null); }} />
                          {label}
                        </label>
                      ))}
                    </span>
                  </div>
                  {finding && (
                    <div className="screen-flag">
                      <div>{finding.detail.replace(q.question, "").trim()}</div>
                      {finding.action && <div><strong>What to do:</strong> {finding.action}</div>}
                      {finding.authority && <a className="small" href={finding.authority.url} target="_blank" rel="noreferrer">{finding.authority.label}</a>}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </section>
  );
}
