import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError, analyzeN400, consolidate, extractDocument, fillN400, getEmpty, getStatus, quickExtract, validateN400,
  type AnalysisResult, type Answers, type Conflict, type DocumentResult, type Issue, type Json, type NamedExtraction, type Profile,
  type Source,
} from "./api";
import { AnalysisPanel } from "./Analysis";
import { getPath, Review, setPath, type ReviewState } from "./Editor";
import { EvidencePanel } from "./Evidence";
import { SECTIONS } from "./fields";
import { FollowUpPanel } from "./FollowUp";
import { PlannerPanel } from "./Planner";
import { ScreeningPanel } from "./Screening";
import { SourceViewer, type SourceTarget } from "./SourceViewer";
import { getEvidence, type CaseData, type EvidenceItem, type TravelFile } from "./tools-api";
import { TravelPanel } from "./Travel";

type Step = "upload" | "review";

interface Extracted {
  documents: DocumentResult[];
  provenance: Record<string, Source[]>;
  conflicts: Conflict[];
}

/** One uploaded file. The instant pass (barcode / MRZ) runs first, then the model reads it in the background. */
interface Job {
  id: number;
  file: File;
  status: "scanning" | "queued" | "reading" | "done" | "failed" | "stopped";
  startedAt?: number;
  quick?: DocumentResult;
  model?: DocumentResult;
  error?: string;
}

const PARALLEL_SCANS = 3;

type View = "form" | "analysis" | "evidence" | "travel" | "planner" | "part9" | "message";
const TABS: { id: View; label: string }[] = [
  { id: "form", label: "Form" },
  { id: "analysis", label: "Filing analysis" },
  { id: "evidence", label: "Evidence" },
  { id: "travel", label: "Travel" },
  { id: "planner", label: "Filing date" },
  { id: "part9", label: "Part 9" },
  { id: "message", label: "Client message" },
];
const ACCEPT = ".pdf,.png,.jpg,.jpeg,.webp,.gif,.heic,.tif,.tiff,.docx,.txt";
const EMPTY: Extracted = { documents: [], provenance: {}, conflicts: [] };

export default function App() {
  const [step, setStep] = useState<Step>("upload");
  const [files, setFiles] = useState<File[]>([]);
  const [hint, setHint] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [answers, setAnswers] = useState<Answers | null>(null);
  const [extracted, setExtracted] = useState<Extracted>(EMPTY);
  const [resolved, setResolved] = useState<Set<string>>(new Set());
  const [jobs, setJobs] = useState<Job[]>([]);
  const [travelFiles, setTravelFiles] = useState<TravelFile[]>([]);
  const [demo, setDemo] = useState(false);

  useEffect(() => {
    getStatus().then((s) => setDemo(s.demo)).catch(() => {});
  }, []);

  // The background worker outlives renders, so it works from refs.
  const jobsRef = useRef<Job[]>([]);
  const quickRef = useRef<NamedExtraction[]>([]);
  const modelRef = useRef<NamedExtraction[]>([]);
  const autoRef = useRef<Profile | null>(null); // the last merged extraction applied to the form
  const profileRef = useRef<Profile | null>(null);
  const hintRef = useRef(hint);
  const busyRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const nextId = useRef(1);
  const mergeChain = useRef<Promise<void>>(Promise.resolve());
  profileRef.current = profile;
  hintRef.current = hint;

  function updateJob(id: number, patch: Partial<Job>) {
    jobsRef.current = jobsRef.current.map((j) => (j.id === id ? { ...j, ...patch } : j));
    setJobs(jobsRef.current);
  }

  /** Re-merge every extraction so far and fold it into the form without overwriting the user's edits. */
  function remerge() {
    // One at a time: parallel scans finish together, and an older merge must not overwrite a newer one.
    return (mergeChain.current = mergeChain.current.then(mergeNow, mergeNow));
  }

  async function mergeNow() {
    const all = [...quickRef.current, ...modelRef.current]; // instant results first: they win ties
    const merged = await consolidate(all, hintRef.current);
    const current = profileRef.current ?? merged.profile;
    const userConflicts: Conflict[] = [];
    const next = overlay(current, autoRef.current, merged.profile, "", merged.provenance, userConflicts) as Profile;
    autoRef.current = merged.profile;
    profileRef.current = next;
    setProfile(next);
    setExtracted({
      documents: all.map(({ filename, extraction }) => ({ filename, ok: true, ...extraction })),
      provenance: merged.provenance,
      conflicts: [...merged.conflicts, ...userConflicts],
    });
  }

  async function addFiles(newFiles: File[]) {
    if (!newFiles.length) return;
    setError(null);
    if (!profileRef.current) {
      try {
        const empty = await getEmpty();
        profileRef.current = autoRef.current = empty.profile;
        setProfile(empty.profile);
        setAnswers(empty.answers);
      } catch (e) {
        setError((e as Error).message);
        return;
      }
    }
    const added: Job[] = newFiles.map((file) => ({ id: nextId.current++, file, status: "scanning" }));
    jobsRef.current = [...jobsRef.current, ...added];
    setJobs(jobsRef.current);
    setFiles([]);
    setStep("review");

    const waiting = [...added];
    const scanNext = async () => {
      for (let job = waiting.shift(); job; job = waiting.shift()) await scan(job);
    };
    await Promise.all(Array.from({ length: PARALLEL_SCANS }, scanNext));
    void pump();
  }

  /** The instant barcode / MRZ pass for one file. */
  async function scan(job: Job) {
    try {
      const res = await quickExtract(job.file);
      if (res.crossings?.length) {
        const found: TravelFile = { filename: job.file.name, crossings: res.crossings };
        setTravelFiles((all) => [...all.filter((f) => f.filename !== found.filename), found]);
      }
      if (res.extraction && res.document) {
        const label = `${job.file.name} (${res.extraction.document_type.startsWith("drivers") ? "barcode" : "MRZ"})`;
        quickRef.current.push({ filename: label, extraction: res.extraction });
        updateJob(job.id, { quick: { ...res.document, filename: label } });
        await remerge();
      }
    } catch {
      /* the model pass reports unreadable files */
    }
    updateJob(job.id, { status: "queued" });
  }

  /** Read queued documents with the local model, one at a time. Documents with an instant result go last. */
  async function pump() {
    if (busyRef.current) return;
    busyRef.current = true;
    try {
      for (;;) {
        const queued = jobsRef.current.filter((j) => j.status === "queued");
        const job = queued.find((j) => !j.quick) ?? queued[0];
        if (!job) break;
        const ctrl = new AbortController();
        abortRef.current = ctrl;
        updateJob(job.id, { status: "reading", startedAt: Date.now() });
        try {
          const res = await extractDocument(job.file, hintRef.current, ctrl.signal);
          if (res.extraction) {
            modelRef.current.push({ filename: job.file.name, extraction: res.extraction });
            await remerge();
          }
          updateJob(job.id, { status: res.document?.ok ? "done" : "failed", model: res.document ?? undefined, error: res.document?.error });
        } catch (e) {
          if (ctrl.signal.aborted) {
            updateJob(job.id, { status: "stopped" });
            break;
          }
          const message = (e as Error).message;
          updateJob(job.id, { status: "failed", error: message });
          if (e instanceof ApiError && e.status === 503) { // model unavailable: the rest would fail too
            setError(message);
            stop();
            break;
          }
        }
      }
    } finally {
      busyRef.current = false;
      abortRef.current = null;
    }
  }

  function stop() {
    jobsRef.current = jobsRef.current.map((j) => (j.status === "queued" ? { ...j, status: "stopped" } : j));
    setJobs(jobsRef.current);
    abortRef.current?.abort();
  }

  function retry(id: number) {
    updateJob(id, { status: "queued", error: undefined });
    void pump();
  }

  async function startBlank() {
    setError(null);
    try {
      const empty = await getEmpty();
      profileRef.current = autoRef.current = empty.profile;
      setProfile(empty.profile);
      setAnswers(empty.answers);
      setStep("review");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  function startOver() {
    if (!confirm("Discard everything entered so far and start over?")) return;
    stop();
    jobsRef.current = quickRef.current = modelRef.current = [];
    profileRef.current = autoRef.current = null;
    setJobs([]);
    setProfile(null);
    setAnswers(null);
    setExtracted(EMPTY);
    setResolved(new Set());
    setTravelFiles([]);
    setStep("upload");
  }

  return (
    <div className="app">
      {demo && (
        <div className="demo-banner" role="alert">
          Demo server: uploaded documents are not being read by the model. Fields contain canned sample data. Do not file this.
        </div>
      )}
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden>⚖</span>
          <div>
            <div className="title">Immigrunt</div>
            <div className="subtitle">Form N-400 · Application for Naturalization</div>
          </div>
        </div>
        <ol className="steps" aria-label="Progress">
          <li className={step === "upload" ? "current" : "done"}>Upload documents</li>
          <li className={step === "review" ? "current" : ""}>Review & correct</li>
          <li>Download</li>
        </ol>
      </header>

      {error && <div className="banner error" role="alert">{error}</div>}

      {step === "upload" && (
        <Upload
          files={files}
          setFiles={setFiles}
          hint={hint}
          setHint={setHint}
          onExtract={() => addFiles(files)}
          onBlank={startBlank}
        />
      )}

      {step === "review" && profile && answers && (
        <ReviewScreen
          profile={profile}
          answers={answers}
          setProfile={(p) => { profileRef.current = p; setProfile(p); }}
          setAnswers={setAnswers}
          extracted={extracted}
          resolved={resolved}
          setResolved={setResolved}
          jobs={jobs}
          travelFiles={travelFiles}
          setTravelFiles={setTravelFiles}
          onAdd={addFiles}
          onStop={stop}
          onRetry={retry}
          onRestart={startOver}
        />
      )}
    </div>
  );
}

// --- merging background results into the form --------------------------------

const isObj = (v: Json): v is { [k: string]: Json } => v !== null && typeof v === "object" && !Array.isArray(v);
const isEmpty = (v: Json) => v === null || v === "" || (Array.isArray(v) && v.length === 0);
const same = (a: Json, b: Json) => JSON.stringify(a) === JSON.stringify(b);

/**
 * Apply newly merged document values to the form. A field the user has not touched (still equal to the
 * previous merged value, or empty) takes the new value; a field the user edited keeps their entry, and a
 * differing document value is reported as a conflict so they can switch to it with one click.
 * Paths with provenance are leaves (addresses and lists are compared whole, as the backend does).
 */
function overlay(cur: Json, prev: Json, next: Json, path: string, provenance: Record<string, Source[]>, out: Conflict[]): Json {
  if (isObj(next) && !(path in provenance) && (isObj(cur) || cur === null)) {
    const c = cur ?? {};
    const p = isObj(prev) ? prev : {};
    const result: { [k: string]: Json } = { ...c };
    for (const k of Object.keys(next)) {
      result[k] = overlay(c[k] ?? null, p[k] ?? null, next[k], path ? `${path}.${k}` : k, provenance, out);
    }
    return result;
  }
  if (isEmpty(cur) || same(cur, prev)) return isEmpty(next) ? cur : next;
  if (!isEmpty(next) && !same(cur, next) && !Array.isArray(next)) {
    const from = (provenance[path] ?? []).flatMap((s) => (s.filename ? [s.filename] : s.filenames ?? []));
    out.push({
      path,
      chosen_from: "your entry",
      values: [{ value: cur, filenames: ["you"] }, { value: next, filenames: from.slice(0, 1) }],
    });
  }
  return cur;
}

const conflictKey = (c: Conflict) => `${c.path}|${JSON.stringify(c.values)}`;

// --- upload -----------------------------------------------------------------

function Upload(props: {
  files: File[];
  setFiles: (f: File[]) => void;
  hint: string;
  setHint: (s: string) => void;
  onExtract: () => void;
  onBlank: () => void;
}) {
  const { files, setFiles } = props;
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const add = (list: FileList | null) => {
    if (!list) return;
    const names = new Set(files.map((f) => f.name + f.size));
    setFiles([...files, ...Array.from(list).filter((f) => !names.has(f.name + f.size))]);
  };

  return (
    <main className="upload">
      <section className="card">
        <h1>Start with the client's documents</h1>
        <p className="muted">
          Passport, green card, driver's license, marriage certificate, tax returns, résumé, intake questionnaire:
          anything that contains facts for the N-400. Scans and phone photos work. Everything is processed on this
          computer: nothing is sent to the cloud or stored.
        </p>
        <p className="muted">
          The form opens right away. License barcodes and the machine-readable lines on passports and green cards are
          read in about a second; other documents are read by the AI model in the background while you type.
        </p>
        <div
          className={`dropzone ${dragging ? "dragging" : ""}`}
          onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => { e.preventDefault(); setDragging(false); add(e.dataTransfer.files); }}
          onClick={() => input.current?.click()}
          onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && input.current?.click()}
          role="button"
          tabIndex={0}
          aria-label="Add documents"
        >
          <div className="drop-icon" aria-hidden>⬆</div>
          <div><strong>Drop files here</strong> or click to browse</div>
          <div className="muted small">PDF, images (JPG, PNG, HEIC, TIFF), Word (.docx), text</div>
          <input ref={input} type="file" multiple accept={ACCEPT} hidden onChange={(e) => { add(e.target.files); e.target.value = ""; }} />
        </div>

        {files.length > 0 && (
          <ul className="filelist">
            {files.map((f, i) => (
              <li key={f.name + i}>
                <span className="fname">{f.name}</span>
                <span className="muted small">{(f.size / 1024).toFixed(0)} KB</span>
                <button type="button" className="link small danger"
                  onClick={() => setFiles(files.filter((_, j) => j !== i))}>Remove</button>
              </li>
            ))}
          </ul>
        )}

        <label className="hint-field">
          Applicant's name <span className="muted">(optional; first name, then last name. Helps tell the applicant apart from family members)</span>
          <input value={props.hint} onChange={(e) => props.setHint(e.target.value)} placeholder="e.g. Elena Rivera" />
        </label>

        <div className="row">
          <button type="button" className="primary" disabled={!files.length} onClick={props.onExtract}>
            Start with {files.length || ""} document{files.length === 1 ? "" : "s"}
          </button>
          <button type="button" className="link" onClick={props.onBlank}>or fill in manually</button>
        </div>
      </section>
    </main>
  );
}

// --- review -----------------------------------------------------------------

function ReviewScreen(props: {
  profile: Profile;
  answers: Answers;
  setProfile: (p: Profile) => void;
  setAnswers: (a: Answers) => void;
  extracted: Extracted;
  resolved: Set<string>;
  setResolved: (s: Set<string>) => void;
  jobs: Job[];
  travelFiles: TravelFile[];
  setTravelFiles: (update: (f: TravelFile[]) => TravelFile[]) => void;
  onAdd: (files: File[]) => void;
  onStop: () => void;
  onRetry: (id: number) => void;
  onRestart: () => void;
}) {
  const { profile, answers, extracted, resolved, jobs } = props;
  const [issues, setIssues] = useState<Issue[]>([]);
  const [analysis, setAnalysis] = useState<AnalysisResult | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const addInput = useRef<HTMLInputElement>(null);
  const [view, setView] = useState<View>("form");
  const [evidence, setEvidence] = useState<EvidenceItem[]>([]);
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const [source, setSource] = useState<SourceTarget | null>(null);
  const [verifiedValues, setVerifiedValues] = useState<Record<string, string>>({});

  const crossings = useMemo(() => props.travelFiles.flatMap((f) => f.crossings), [props.travelFiles]);
  const caseData: CaseData = useMemo(() => ({ profile, answers, crossings }), [profile, answers, crossings]);
  const documents = useMemo(() => {
    const read = extracted.documents.flatMap((d) => (d.ok && d.document_type ? [{ filename: d.filename, document_type: d.document_type }] : []));
    const travel = props.travelFiles.map((f) => ({
      filename: f.filename, document_type: f.crossings[0]?.type === "stamp" ? "passport_stamps" : "i94_or_travel_history",
    }));
    return [...read, ...travel];
  }, [extracted.documents, props.travelFiles]);

  // Debounced server-side checks
  useEffect(() => {
    const t = setTimeout(() => {
      validateN400(profile, answers).then(setIssues).catch((e) => setError((e as Error).message));
      analyzeN400(profile, answers, crossings).then(setAnalysis).catch((e) => setError((e as Error).message));
      getEvidence(caseData, documents, overrides).then(setEvidence).catch((e) => setError((e as Error).message));
    }, 350);
    return () => clearTimeout(t);
  }, [profile, answers, crossings, caseData, documents, overrides]);

  const data = useMemo(() => ({ ...profile, answers }), [profile, answers]);

  const state: ReviewState = useMemo(() => {
    const byPath: Record<string, Issue[]> = {};
    issues.forEach((i) => (byPath[i.path] ??= []).push(i));
    analysis?.findings.forEach((f) => {
      if (f.severity === "critical" || f.severity === "risk") {
        (byPath[f.path] ??= []).push({ severity: f.severity === "critical" ? "error" : "warning", path: f.path, message: f.title });
      }
    });
    const uncertain: Record<string, string[]> = {};
    extracted.documents.forEach((d) => d.uncertain_fields?.forEach((p) => (uncertain[p] ??= []).push(d.filename)));
    resolved.forEach((p) => delete uncertain[p]);
    const active = extracted.conflicts.filter((c) => !resolved.has(conflictKey(c)));
    const conflicts = Object.fromEntries(active.map((c) => [c.path, c]));
    return {
      data,
      provenance: extracted.provenance,
      conflicts,
      uncertain,
      issues: byPath,
      onViewSource: (path: string, filename: string) => openSource(path, filename),
      verified: (path: string) => isVerified(path),
      onChange: (path: string, value: Json) => {
        if (path.startsWith("answers.")) props.setAnswers(setPath(answers, path.slice(8), value));
        else props.setProfile(setPath(profile, path, value));
        // Editing a field counts as reviewing it: clear its conflict / uncertainty marker.
        const covers = (p: string) => path === p || path.startsWith(p + ".");
        const done = [
          ...active.filter((c) => covers(c.path)).map(conflictKey),
          ...Object.keys(uncertain).filter(covers),
        ];
        if (done.length) props.setResolved(new Set([...resolved, ...done]));
      },
    };
  }, [data, issues, analysis, extracted, resolved, profile, answers, props, verifiedValues]);

  function isVerified(path: string) {
    return verifiedValues[path] === JSON.stringify(getPath(data, path)); // changing the value needs a new check
  }

  /** What this document says for the field, which may differ from what's on the form. */
  function readingOf(path: string, filename: string): Json {
    const readings = (extracted.provenance[path] ?? []).filter((s) => s.filename === filename || s.filenames?.includes(filename));
    if (readings.length) return readings.length === 1 ? readings[0].value : readings.map((s) => s.value);
    const conflict = extracted.conflicts.find((c) => c.path === path)?.values.find((v) => v.filenames.includes(filename));
    return conflict ? conflict.value : getPath(data, path);
  }

  function openSource(path: string, filename: string) {
    setSource({ path, filename, value: readingOf(path, filename) });
  }

  // The fields a person can check against a document, in form order.
  const checkable = useMemo(() => Object.keys(extracted.provenance).filter((path) => {
    const value = getPath(data, path);
    const hasValue = value !== null && value !== "" && !(Array.isArray(value) && !value.length);
    return hasValue && extracted.provenance[path].some((s) => s.filename || s.filenames?.length);
  }), [extracted.provenance, data]);
  const checkedCount = checkable.filter(isVerified).length;

  function firstFile(path: string) {
    const first = extracted.provenance[path]?.find((s) => s.filename || s.filenames?.length);
    return first?.filename ?? first?.filenames?.[0] ?? "";
  }

  function moveSource(step: number) {
    if (!source) return;
    const next = checkable[checkable.indexOf(source.path) + step];
    if (next) openSource(next, firstFile(next));
  }

  function startChecking() {
    const next = checkable.find((p) => !isVerified(p)) ?? checkable[0];
    if (next) openSource(next, firstFile(next));
  }

  const files = useMemo(() => new Map(jobs.map((j) => [j.file.name, j.file])), [jobs]);

  function jumpTo(e: React.MouseEvent, path: string) {
    e.preventDefault();
    setView(path.startsWith("answers.screening.") ? "part9" : "form");
    requestAnimationFrame(() => jump(e, path));
  }

  const counts = {
    error: issues.filter((i) => i.severity === "error").length,
    warning: issues.filter((i) => i.severity === "warning").length,
    conflicts: Object.keys(state.conflicts).length,
    uncertain: Object.keys(state.uncertain).length,
  };

  const critical = analysis?.findings.filter((f) => f.severity === "critical").length ?? 0;
  const risks = analysis?.findings.filter((f) => f.severity === "risk").length ?? 0;

  async function download() {
    if (counts.error && !confirm(`There ${counts.error === 1 ? "is 1 error" : `are ${counts.error} errors`} left. Download anyway?`)) return;
    if (critical && !confirm(`The filing analysis found ${critical} issue${critical === 1 ? "" : "s"} likely to cause rejection or denial. Download anyway?`)) return;
    setDownloading(true);
    setError(null);
    try {
      const { blob, filename } = await fillN400(profile, answers);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDownloading(false);
    }
  }

  const requiredMissing = evidence.filter((i) => i.requirement === "required" && i.status === "missing").length;
  const travelCount = analysis?.findings.filter((f) => f.category === "Travel history").length ?? 0;
  const badges: Partial<Record<View, { text: string; tone: string }>> = {
    ...(critical || risks ? { analysis: { text: String(critical + risks), tone: critical ? "error" : "warning" } } : {}),
    ...(requiredMissing ? { evidence: { text: String(requiredMissing), tone: "warning" } } : {}),
    ...(travelCount ? { travel: { text: String(travelCount), tone: "warning" } } : {}),
    ...(analysis ? { part9: { text: `${analysis.screening.answered}/${analysis.screening.total}`, tone: analysis.screening.flagged ? "error" : "neutral" } } : {}),
  };

  return (
    <main className="review">
      <div className="review-main">
        {error && <div className="banner error" role="alert">{error}</div>}
        <Progress jobs={jobs} onStop={props.onStop} />
        <nav className="tabs" aria-label="Review tools">
          {TABS.map((t) => {
            const badge = badges[t.id];
            return (
              <button key={t.id} type="button" className={view === t.id ? "tab on" : "tab"} aria-current={view === t.id ? "page" : undefined} onClick={() => setView(t.id)}>
                {t.label}{badge ? <span className={`tab-badge ${badge.tone}`}>{badge.text}</span> : null}
              </button>
            );
          })}
        </nav>
        <div hidden={view !== "form"} className="tab-body"><Review state={state} sections={SECTIONS} /></div>
        <div hidden={view !== "analysis"} className="tab-body"><AnalysisPanel analysis={analysis} onJump={jumpTo} /></div>
        <div hidden={view !== "evidence"} className="tab-body">
          <EvidencePanel items={evidence} onAdd={() => addInput.current?.click()}
            onMark={(id, have) => setOverrides((all) => {
              const next = { ...all };
              if (have === null) delete next[id];
              else next[id] = have;
              return next;
            })} />
        </div>
        <div hidden={view !== "travel"} className="tab-body">
          <TravelPanel files={props.travelFiles} setFiles={props.setTravelFiles} travel={analysis?.travel ?? null}
            findings={analysis?.findings.filter((f) => f.category === "Travel history") ?? []}
            trips={(profile.trips_outside_us as Json[]) ?? []}
            setTrips={(trips) => props.setProfile({ ...profile, trips_outside_us: trips })} />
        </div>
        <div hidden={view !== "planner"} className="tab-body">
          {view === "planner" && <PlannerPanel data={caseData}
            onUseDate={(iso) => props.setAnswers({ ...answers, planned_filing_date: iso })} />}
        </div>
        <div hidden={view !== "part9"} className="tab-body">
          <ScreeningPanel screening={(answers.screening as { [id: string]: Json }) ?? {}}
            findings={analysis?.findings.filter((f) => f.category === "Part 9 screening") ?? []}
            onAnswer={(id, value) => {
              const next = { ...((answers.screening as { [id: string]: Json }) ?? {}) };
              if (value === null) delete next[id];
              else next[id] = value;
              props.setAnswers({ ...answers, screening: next });
            }} />
        </div>
        <div hidden={view !== "message"} className="tab-body">
          <FollowUpPanel active={view === "message"} data={caseData} documents={documents} overrides={overrides}
            toConfirm={[...Object.keys(state.conflicts), ...Object.keys(state.uncertain)]} />
        </div>
      </div>

      <aside className="sidebar">
        <div className="card sticky">
          <div className="stats">
            <Stat n={counts.error} label="errors" tone="error" />
            <Stat n={counts.warning} label="warnings" tone="warning" />
            <Stat n={counts.conflicts} label="conflicts" tone="conflict" />
            <Stat n={counts.uncertain} label="to verify" tone="uncertain" />
          </div>
          {analysis && (
            <a href="#filing-analysis" className={`analysis-link ${critical ? "critical" : risks ? "risk" : "clear"}`}
              onClick={(e) => { e.preventDefault(); setView("analysis"); }}>
              <strong>Filing analysis:</strong>{" "}
              {critical || risks
                ? [critical && `${critical} likely denial`, risks && `${risks} to prepare for`].filter(Boolean).join(", ")
                : "no major issues so far"}
            </a>
          )}
          {checkable.length > 0 && (
            <button type="button" className="check-sources" onClick={startChecking}>
              <strong>Check against documents:</strong> {checkedCount} of {checkable.length} done
            </button>
          )}
          <button type="button" className="primary block" onClick={download} disabled={downloading}>
            {downloading ? "Generating…" : "Download filled N-400 (PDF)"}
          </button>
          <p className="muted small">
            Signature, Part 9 (moral character) and Part 10 (fee reduction) are left for the applicant.
            Have an attorney review before filing.
          </p>

          <h3>Review checklist</h3>
          <ul className="issues">
            {Object.values(state.conflicts).map((c) => (
              <li key={"c" + c.path} className="conflict">
                <a href={`#f-${c.path}`} onClick={(e) => jumpTo(e, c.path)}>{pretty(c.path)}</a>:{" "}
                {c.chosen_from === "your entry" ? "a document says otherwise" : "documents disagree"}
              </li>
            ))}
            {issues.filter((i) => i.severity !== "info").map((i, k) => (
              <li key={k} className={i.severity}>
                <a href={`#f-${i.path}`} onClick={(e) => jumpTo(e, i.path)}>{pretty(i.path)}</a>: {i.message}
              </li>
            ))}
            {issues.filter((i) => i.severity === "info").map((i, k) => (
              <li key={"i" + k} className="info">{i.message}</li>
            ))}
          </ul>

          <h3>Documents</h3>
          {jobs.length > 0 && (
            <ul className="docs">
              {jobs.map((j) => <JobItem key={j.id} job={j} onRetry={() => props.onRetry(j.id)} />)}
            </ul>
          )}
          <div className="row doc-actions">
            <button type="button" className="link small" onClick={() => addInput.current?.click()}>+ Add documents</button>
            <button type="button" className="link small danger" onClick={props.onRestart}>Start over</button>
          </div>
          <input ref={addInput} type="file" multiple accept={ACCEPT} hidden
            onChange={(e) => { props.onAdd(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
        </div>
      </aside>
      {source && (
        <SourceViewer target={source} label={pretty(source.path)} current={getPath(data, source.path)} files={files}
          verified={isVerified(source.path)}
          position={checkable.includes(source.path) ? { index: checkable.indexOf(source.path), total: checkable.length, done: checkedCount } : null}
          onVerify={(on) => setVerifiedValues((all) => {
            const next = { ...all };
            if (on) next[source.path] = JSON.stringify(getPath(data, source.path));
            else delete next[source.path];
            return next;
          })}
          onMove={moveSource} onClose={() => setSource(null)} />
      )}
    </main>
  );
}

function Progress({ jobs, onStop }: { jobs: Job[]; onStop: () => void }) {
  const reading = jobs.find((j) => j.status === "reading");
  const scanning = jobs.some((j) => j.status === "scanning");
  const queued = jobs.filter((j) => j.status === "queued").length;
  const finished = jobs.filter((j) => j.status === "done" || j.status === "failed").length;
  const elapsed = useElapsed(reading?.startedAt);
  if (!reading && !scanning && !queued) return null;
  return (
    <div className="banner progress" role="status">
      <span className="spinner" aria-hidden />
      <div>
        {reading ? (
          <>
            <strong>Reading {reading.file.name}</strong> <span className="muted">({elapsed})</span>
            <div className="muted small">
              Document {finished + 1} of {finished + 1 + queued}. Keep working: values fill in as each document
              is read, and anything you have typed is never overwritten.
            </div>
          </>
        ) : (
          <strong>Checking for barcodes and machine-readable zones…</strong>
        )}
      </div>
      {(reading || queued > 0) && <button type="button" className="link small" onClick={onStop}>Stop</button>}
    </div>
  );
}

function useElapsed(since?: number) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!since) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [since]);
  if (!since) return "";
  const s = Math.max(0, Math.round((now - since) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

const STATUS: Record<Job["status"], string> = {
  scanning: "checking…",
  queued: "waiting",
  reading: "reading…",
  done: "done",
  failed: "failed",
  stopped: "stopped",
};

function JobItem({ job, onRetry }: { job: Job; onRetry: () => void }) {
  const results = [job.quick, job.model].filter((d): d is DocumentResult => !!d?.ok);
  return (
    <li className={job.status === "failed" ? "failed" : ""}>
      <div className="job-head">
        <span className="fname">{job.file.name}</span>
        <span className={`pill ${job.status}`}>{job.quick && job.status !== "done" ? `instant ✓ · ${STATUS[job.status]}` : STATUS[job.status]}</span>
      </div>
      {results.map((d, i) => (
        <div key={i}>
          <div className="muted small">{d.document_type?.replace(/_/g, " ")}: {d.summary}</div>
          {d.fields?.length
            ? (
              <dl className="doc-fields">
                {d.fields.map((f) => (
                  <div key={f.label}><dt>{f.label}</dt><dd>{f.value}</dd></div>
                ))}
              </dl>
            )
            : <div className="muted small">No client details found.</div>}
          {d.observations?.map((o, k) => <div key={k} className="obs">• {o}</div>)}
        </div>
      ))}
      {job.error && <div className="issue error">{job.error}</div>}
      {(job.status === "failed" || job.status === "stopped") && (
        <button type="button" className="link small" onClick={onRetry}>Read with AI model</button>
      )}
    </li>
  );
}

function Stat({ n, label, tone }: { n: number; label: string; tone: string }) {
  return (
    <div className={`stat ${n ? tone : "ok"}`}>
      <div className="n">{n}</div>
      <div className="l">{label}</div>
    </div>
  );
}

function pretty(path: string) {
  return path.replace(/^answers\./, "").replace(/\.(\d+)/g, (_, n) => ` #${Number(n) + 1}`).replace(/[._]/g, " ");
}

function jump(e: React.MouseEvent, path: string) {
  e.preventDefault();
  // Walk up the path until we find a rendered element for it.
  for (let p = path; p; p = p.includes(".") ? p.slice(0, p.lastIndexOf(".")) : "") {
    const el = document.querySelector(`[data-path="${CSS.escape(p)}"]`);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      el.classList.add("flash");
      setTimeout(() => el.classList.remove("flash"), 1500);
      (el.querySelector("input,select,button") as HTMLElement | null)?.focus({ preventScroll: true });
      return;
    }
  }
  const sec = path === "part9" ? null : document.querySelector(".section");
  sec?.scrollIntoView({ behavior: "smooth" });
}
