import type { EvidenceItem } from "./tools-api";

export function EvidencePanel({ items, onMark, onAdd }: {
  items: EvidenceItem[];
  onMark: (id: string, have: boolean | null) => void;
  onAdd: () => void;
}) {
  const groups = [...new Set(items.map((i) => i.group))];
  const required = items.filter((i) => i.requirement === "required");
  const missing = required.filter((i) => i.status === "missing").length;
  return (
    <section className="card section tool">
      <h2>Evidence checklist</h2>
      <p className="muted small">
        Built from this case's facts and the N-400 Instructions, and it updates as the form changes. Documents are matched by
        type, not by whose they are, so tick or untick anything it got wrong.
      </p>
      <p>
        <strong>{missing ? `${missing} of ${required.length} required items still missing` : "All required items collected"}</strong>{" "}
        <button type="button" className="link small" onClick={onAdd}>+ Add documents</button>
      </p>
      {groups.map((group) => (
        <div key={group}>
          <h3>{group}</h3>
          <ul className="evidence-list">
            {items.filter((i) => i.group === group).map((item) => (
              <li key={item.id} className={`evidence-item ${item.status}`}>
                <input type="checkbox" id={`ev-${item.id}`} checked={item.status === "have"}
                  onChange={(e) => onMark(item.id, e.target.checked)} />
                <div>
                  <label htmlFor={`ev-${item.id}`} className="evidence-title">
                    {item.title}
                    <span className={`pill ${item.requirement}`}>{item.requirement}</span>
                  </label>
                  <div className="small">{item.why}</div>
                  {item.files.length > 0 && <div className="small evidence-files">Looks like: {item.files.join(", ")}</div>}
                  {item.overridden && (
                    <button type="button" className="link small" onClick={() => onMark(item.id, null)}>Undo manual change</button>
                  )}
                  <a className="small evidence-source" href={item.authority.url} target="_blank" rel="noreferrer">{item.authority.label}</a>
                </div>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}
