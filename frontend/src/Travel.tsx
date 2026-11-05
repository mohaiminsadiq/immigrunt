import { useRef, useState } from "react";
import type { Finding, Json } from "./api";
import { mdy, readStamps, readTravelHistory, type TravelFile, type TravelResult, type TravelRow } from "./tools-api";

const STATUS: Record<TravelRow["status"], string> = {
  match: "Matches",
  differs: "Dates differ",
  missing: "Not on the form",
  open: "One date missing",
  first: "First recorded entry",
};
const ACCEPT = ".pdf,.png,.jpg,.jpeg,.webp,.txt";

export function TravelPanel({ files, setFiles, travel, findings, trips, setTrips }: {
  files: TravelFile[];
  setFiles: (update: (f: TravelFile[]) => TravelFile[]) => void;
  travel: TravelResult | null;
  findings: Finding[];
  trips: Json[];
  setTrips: (t: Json[]) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const historyInput = useRef<HTMLInputElement>(null);
  const stampInput = useRef<HTMLInputElement>(null);
  const abort = useRef<AbortController | null>(null);

  const add = (f: TravelFile) => setFiles((all) => [...all.filter((x) => x.filename !== f.filename), f]);

  async function loadHistory(file: File) {
    setBusy("Reading the travel history…");
    setError(null);
    try {
      const r = await readTravelHistory(file);
      if (r.crossings.length) add(r);
      else setError(`Couldn't find any arrival or departure rows in ${file.name}. Is it the "View Travel History" page from the I-94 site?`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function loadStamps(file: File) {
    const ctrl = new AbortController();
    abort.current = ctrl;
    setBusy(`The local model is reading ${file.name}. This can take a few minutes…`);
    setError(null);
    try {
      const r = await readStamps(file, ctrl.signal);
      if (r.crossings.length) add(r);
      else setError(`The model couldn't read any dated stamps in ${file.name}.`);
    } catch (e) {
      if (!ctrl.signal.aborted) setError((e as Error).message);
    } finally {
      setBusy(null);
      abort.current = null;
    }
  }

  function apply(row: TravelRow) {
    if (!row.fix) return;
    const next = [...trips] as { [k: string]: Json }[];
    if (row.trip_index !== null) next[row.trip_index] = { ...next[row.trip_index], ...row.fix };
    else next.push({ ...row.fix, countries: null });
    next.sort((a, b) => String(b.date_left_us ?? "").localeCompare(String(a.date_left_us ?? "")));
    setTrips(next);
  }

  return (
    <section className="card section tool">
      <h2>Travel history check</h2>
      <p className="muted small">
        Compares Part 8 with CBP's record of your client's arrivals and departures. Get it from{" "}
        <a href="https://i94.cbp.dhs.gov/" target="_blank" rel="noreferrer">i94.cbp.dhs.gov</a> under "View Travel History",
        then save it as a PDF or screenshot. CBP often has no record of land crossings, so a missing record is a reason to check, not an error.
      </p>
      <div className="row">
        <button type="button" className="primary" disabled={!!busy} onClick={() => historyInput.current?.click()}>Upload I-94 travel history</button>
        <button type="button" className="link" disabled={!!busy} onClick={() => stampInput.current?.click()}>+ Add passport stamp pages</button>
      </div>
      <input ref={historyInput} hidden type="file" accept={ACCEPT} aria-label="I-94 travel history file"
        onChange={(e) => { const f = e.target.files?.[0]; if (f) void loadHistory(f); e.target.value = ""; }} />
      <input ref={stampInput} hidden type="file" accept={ACCEPT} aria-label="Passport stamp pages"
        onChange={(e) => { const f = e.target.files?.[0]; if (f) void loadStamps(f); e.target.value = ""; }} />

      {busy && (
        <div className="banner progress" role="status">
          <span className="spinner" aria-hidden />
          <div>{busy}</div>
          {abort.current && <button type="button" className="link small" onClick={() => abort.current?.abort()}>Stop</button>}
        </div>
      )}
      {error && <div className="banner error" role="alert">{error}</div>}

      {files.length > 0 && (
        <ul className="travel-files small">
          {files.map((f) => (
            <li key={f.filename}>
              {f.filename}: {f.crossings.length} {f.crossings[0]?.type === "stamp" ? "stamps" : "records"}{" "}
              <button type="button" className="link small danger" onClick={() => setFiles((all) => all.filter((x) => x !== f))}>Remove</button>
            </li>
          ))}
        </ul>
      )}

      {travel && travel.rows.length > 0 && (
        <>
          <h3>CBP records, {mdy(travel.from)} to {mdy(travel.to)}</h3>
          <div className="table-wrap">
            <table className="travel-table">
              <thead><tr><th>Left US</th><th>Returned</th><th>Port</th><th>On the form</th><th>Result</th><th /></tr></thead>
              <tbody>
                {travel.rows.map((r, i) => (
                  <tr key={i} className={r.status}>
                    <td>{mdy(r.left)}</td>
                    <td>{mdy(r.back)}</td>
                    <td>{r.location ?? "–"}</td>
                    <td>{r.trip_index !== null ? `Trip ${r.trip_index + 1}` : "–"}</td>
                    <td>{STATUS[r.status]}</td>
                    <td>
                      {r.fix && (
                        <button type="button" className="link small" onClick={() => apply(r)}>
                          {r.trip_index !== null ? "Use CBP dates" : "Add to Part 8"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {travel && travel.stamps.length > 0 && (
        <>
          <h3>Passport stamps (read by the model: check against the passport)</h3>
          <ul className="plan-list small">
            {travel.stamps.map((s, i) => (
              <li key={i}>
                <span>{mdy(s.date)} {s.location ?? ""}</span>
                <span>{s.trip_index !== null ? `Within trip ${s.trip_index + 1}` : "Not within a listed trip"}</span>
              </li>
            ))}
          </ul>
        </>
      )}

      {findings.length > 0 && (
        <>
          <h3>To resolve ({findings.length})</h3>
          <ul className="findings">
            {findings.map((f, i) => (
              <li key={i} className={`finding ${f.severity}`}>
                <div className="finding-title">{f.title}</div>
                <div>{f.detail}</div>
                {f.action && <div className="finding-action"><strong>What to do:</strong> {f.action}</div>}
              </li>
            ))}
          </ul>
        </>
      )}
      {travel && travel.rows.length > 0 && findings.length === 0 && <p className="plan-used">Part 8 matches the records loaded here.</p>}
    </section>
  );
}
