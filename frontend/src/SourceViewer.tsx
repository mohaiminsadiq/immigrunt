import { useEffect, useRef, useState } from "react";
import type { Json } from "./api";
import { locateValue, type Located } from "./tools-api";

export interface SourceTarget {
  path: string;
  filename: string; // as shown in the form, e.g. "license.png (barcode)"
  value: Json; // this document's reading
}

/** "license.png (barcode)" is the instant reading of license.png. */
export const baseFilename = (label: string) => label.replace(/ \((barcode|MRZ)\)$/, "");
const machineRead = (label: string) => / \((barcode|MRZ)\)$/.test(label);

const display = (v: Json): string => {
  if (v === null || v === undefined) return "–";
  if (Array.isArray(v)) return v.map(display).join("; ");
  if (typeof v === "object") return Object.values(v).filter((x) => x !== null && x !== "").map(display).join(", ");
  return String(v);
};

export function SourceViewer({ target, label, current, files, verified, position, onVerify, onMove, onClose }: {
  target: SourceTarget;
  label: string;
  current: Json;
  files: Map<string, File>;
  verified: boolean;
  position: { index: number; total: number; done: number } | null;
  onVerify: (value: boolean) => void;
  onMove: (step: number) => void;
  onClose: () => void;
}) {
  const [located, setLocated] = useState<Located | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const cache = useRef(new Map<string, Located>());
  const body = useRef<HTMLDivElement>(null);
  const file = files.get(baseFilename(target.filename));

  useEffect(() => {
    const key = `${target.filename}|${JSON.stringify(target.value)}`;
    let stale = false;
    setError(null);
    const hit = cache.current.get(key);
    if (hit) { setLocated(hit); setLoading(false); return; }
    setLocated(null);
    if (!file) { setError(`${target.filename} is no longer available.`); return; }
    setLoading(true);
    locateValue(file, target.value)
      .then((r) => { cache.current.set(key, r); if (!stale) setLocated(r); })
      .catch((e) => { if (!stale) setError((e as Error).message); })
      .finally(() => { if (!stale) setLoading(false); });
    return () => { stale = true; };
  }, [target.filename, target.value, file]);

  useEffect(() => {
    body.current?.querySelector(".highlight, .line-hit")?.scrollIntoView({ block: "center" });
  }, [located]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const differs = JSON.stringify(current) !== JSON.stringify(target.value);
  return (
    <aside className="source-viewer" aria-label={`Source of ${label}`}>
      <header className="source-head">
        <div className="source-title">
          <strong>{label}</strong>
          <button type="button" className="link small" onClick={onClose}>Close</button>
        </div>
        <div className="source-value"><span className="muted small">On the form</span><div>{display(current)}</div></div>
        {differs && <div className="source-value differs"><span className="muted small">This document reads</span><div>{display(target.value)}</div></div>}
        <div className="muted small">{target.filename}</div>
        <div className="row source-actions">
          <label className="source-verify">
            <input type="checkbox" checked={verified} onChange={(e) => onVerify(e.target.checked)} /> Checked against this document
          </label>
          {position && (
            <span className="source-nav">
              <button type="button" className="link small" disabled={position.index <= 0} onClick={() => onMove(-1)}>← Previous</button>
              <span className="muted small">{position.done} of {position.total} checked</span>
              <button type="button" className="link small" disabled={position.index >= position.total - 1} onClick={() => onMove(1)}>Next →</button>
            </span>
          )}
        </div>
      </header>

      <div className="source-body" ref={body}>
        {loading && <div className="banner progress" role="status"><span className="spinner" aria-hidden /><div>Finding it in the document…</div></div>}
        {error && <div className="banner error" role="alert">{error}</div>}
        {located && !located.found && (
          <div className="notice">
            {machineRead(target.filename)
              ? "This value was read from the barcode or machine-readable lines, and wasn't found in the printed text. Please check it by eye."
              : "Couldn't find this exact value automatically. It may be written differently or be hard to read, so please check by eye."}
          </div>
        )}
        {located?.kind === "pages" && located.pages.map((page) => (
          <figure key={page.number} className="source-page">
            <figcaption className="muted small">Page {page.number}{located.page_count > 1 ? ` of ${located.page_count}` : ""}</figcaption>
            <div className="page-frame">
              <img src={`data:image/jpeg;base64,${page.image}`} alt={`Page ${page.number} of ${target.filename}`} />
              {page.boxes.map((b, i) => (
                <div key={i} className="highlight" style={{ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` }} />
              ))}
            </div>
          </figure>
        ))}
        {located?.kind === "text" && (
          <div className="source-text">
            {located.lines.map((l, i) => <p key={i} className={l.hit ? "line-hit" : ""}>{l.text}</p>)}
          </div>
        )}
      </div>
    </aside>
  );
}
