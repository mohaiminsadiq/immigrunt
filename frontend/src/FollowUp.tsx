import { useEffect, useRef, useState } from "react";
import { getFollowUp, getLanguages, translate, type CaseData } from "./tools-api";

export function FollowUpPanel({ active, data, documents, overrides, toConfirm }: {
  active: boolean;
  data: CaseData;
  documents: { filename: string; document_type: string }[];
  overrides: Record<string, boolean>;
  toConfirm: string[];
}) {
  const [message, setMessage] = useState("");
  const [edited, setEdited] = useState(false);
  const [languages, setLanguages] = useState<string[]>([]);
  const [language, setLanguage] = useState("Spanish");
  const [translated, setTranslated] = useState("");
  const [translatedInto, setTranslatedInto] = useState("");
  const [translating, setTranslating] = useState(false);
  const [copied, setCopied] = useState("");
  const [error, setError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);

  async function build() {
    setError(null);
    try {
      setMessage((await getFollowUp(data, documents, overrides, toConfirm)).message);
      setEdited(false);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  // Draft on first open. After that, only rebuild when asked, so edits aren't lost.
  useEffect(() => {
    if (active && !message) void build();
    if (active && !languages.length) getLanguages().then(setLanguages).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  async function runTranslation() {
    const ctrl = new AbortController();
    abort.current = ctrl;
    setTranslating(true);
    setError(null);
    try {
      setTranslated(await translate(message, language, ctrl.signal));
      setTranslatedInto(language);
    } catch (e) {
      if (!ctrl.signal.aborted) setError((e as Error).message);
    } finally {
      setTranslating(false);
      abort.current = null;
    }
  }

  async function copy(text: string, which: string) {
    await navigator.clipboard.writeText(text);
    setCopied(which);
    setTimeout(() => setCopied(""), 1500);
  }

  return (
    <section className="card section tool">
      <h2>Client message</h2>
      <p className="muted small">
        A draft for you to edit and send yourself. Nothing is sent from here. It names what's needed but leaves out SSNs, A-Numbers
        and other values on file, and it never mentions Part 9 topics, because email isn't private enough.
      </p>
      {error && <div className="banner error" role="alert">{error}</div>}
      <label className="sr-only" htmlFor="client-message">Message draft</label>
      <textarea id="client-message" className="message" rows={18} value={message}
        onChange={(e) => { setMessage(e.target.value); setEdited(true); }} />
      <div className="row message-actions">
        <button type="button" className="primary" disabled={!message} onClick={() => copy(message, "en")}>{copied === "en" ? "Copied" : "Copy"}</button>
        <button type="button" className="link" onClick={() => {
          if (!edited || confirm("Replace your edits with a fresh draft from the current case?")) void build();
        }}>Rebuild from the current case</button>
      </div>

      <h3>Translate</h3>
      <p className="muted small">The local model makes a draft, which can take a few minutes. Have someone fluent check it before sending: mistakes here could mislead a client.</p>
      <div className="row">
        <select aria-label="Language" value={language} onChange={(e) => setLanguage(e.target.value)}>
          {languages.map((l) => <option key={l} value={l}>{l}</option>)}
        </select>
        {translating
          ? <button type="button" className="link danger" onClick={() => abort.current?.abort()}>Stop</button>
          : <button type="button" className="link" disabled={!message} onClick={runTranslation}>Translate draft</button>}
        {translating && <span className="spinner" aria-label="Translating" />}
      </div>
      {translated && (
        <>
          <div className="notice">Machine translation into {translatedInto}. Not yet checked by a person.</div>
          <label className="sr-only" htmlFor="client-translation">Translated draft</label>
          <textarea id="client-translation" className="message" rows={18} dir="auto" value={translated} onChange={(e) => setTranslated(e.target.value)} />
          <div className="row message-actions">
            <button type="button" className="link" onClick={() => copy(translated, "tr")}>{copied === "tr" ? "Copied" : "Copy translation"}</button>
          </div>
        </>
      )}
    </section>
  );
}
