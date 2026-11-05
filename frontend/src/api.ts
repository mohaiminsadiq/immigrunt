// Loosely typed on purpose: the profile shape is owned by the backend schema
// (backend/app/schema.py) and edited generically via field specs.
import type { Crossing, TravelResult } from "./tools-api";

export type Json = null | boolean | number | string | Json[] | { [k: string]: Json };
export type Profile = { [k: string]: Json };
export type Answers = { [k: string]: Json };

export interface DocumentResult {
  filename: string;
  ok: boolean;
  error?: string;
  document_type?: string;
  summary?: string;
  observations?: string[];
  uncertain_fields?: string[];
  fields?: { label: string; value: string }[]; // what this document said, before merging
}

export interface Conflict {
  path: string;
  chosen_from: string;
  values: { value: Json; filenames: string[] }[];
}

export interface Source {
  filename?: string;
  filenames?: string[];
  document_type?: string;
  value: Json;
}

export interface Extraction {
  document_type: string;
  summary: string;
  profile: Profile;
  uncertain_fields: string[];
  observations: string[];
}

export interface NamedExtraction {
  filename: string;
  extraction: Extraction;
}

export interface DocumentExtractResponse {
  document: DocumentResult | null;
  extraction: Extraction | null;
  crossings?: Crossing[]; // an I-94 travel history, recognized from its text
}

export interface Merged {
  profile: Profile;
  provenance: Record<string, Source[]>;
  conflicts: Conflict[];
}

export interface Issue {
  severity: "error" | "warning" | "info";
  path: string;
  message: string;
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export interface Authority {
  label: string;
  url: string;
}

export interface Finding {
  severity: "critical" | "risk" | "verify" | "info";
  category: string;
  path: string;
  title: string;
  detail: string;
  action: string | null;
  authority: Authority | null;
}

export interface AnalysisResult {
  filing_date: string;
  complete: boolean;
  metrics: {
    statutory_years: number | null;
    days_required: number | null;
    days_present: number | null;
    days_abroad: number | null;
    longest_absence_days: number | null;
    earliest_filing_date: string | null;
  };
  findings: Finding[];
  questions: { topic: string; question: string; why: string; authority: Authority }[];
  screening: { total: number; answered: number; flagged: number };
  travel: TravelResult | null;
}

async function check(res: Response): Promise<Response> {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(typeof detail === "string" ? detail : JSON.stringify(detail), res.status);
  }
  return res;
}

export async function getStatus(): Promise<{ demo: boolean }> {
  return (await check(await fetch("/api/status"))).json();
}

export async function getEmpty(): Promise<{ profile: Profile; answers: Answers }> {
  return (await check(await fetch("/api/profile/empty"))).json();
}

/** Instant pass: driver's license barcode or passport / green card MRZ. */
export async function quickExtract(file: File): Promise<DocumentExtractResponse> {
  const body = new FormData();
  body.append("file", file);
  return (await check(await fetch("/api/extract/quick", { method: "POST", body }))).json();
}

/** One document through the local model; takes minutes on a laptop. */
export async function extractDocument(file: File, applicantHint: string, signal: AbortSignal): Promise<DocumentExtractResponse> {
  const body = new FormData();
  body.append("file", file);
  if (applicantHint.trim()) body.append("applicant_hint", applicantHint.trim());
  return (await check(await fetch("/api/extract/document", { method: "POST", body, signal }))).json();
}

export async function consolidate(extractions: NamedExtraction[], applicantHint: string): Promise<Merged> {
  const res = await check(
    await fetch("/api/consolidate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ extractions, applicant_hint: applicantHint.trim() || null }),
    }),
  );
  return res.json();
}

export async function validateN400(profile: Profile, answers: Answers): Promise<Issue[]> {
  const res = await check(
    await fetch("/api/forms/n-400/validate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile, answers }),
    }),
  );
  return (await res.json()).issues;
}

export async function analyzeN400(profile: Profile, answers: Answers, crossings: Crossing[] = []): Promise<AnalysisResult> {
  const res = await check(
    await fetch("/api/forms/n-400/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile, answers, crossings }),
    }),
  );
  return res.json();
}

export async function fillN400(profile: Profile, answers: Answers): Promise<{ blob: Blob; filename: string }> {
  const res = await check(
    await fetch("/api/forms/n-400/fill", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile, answers }),
    }),
  );
  const match = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "");
  return { blob: await res.blob(), filename: match?.[1] ?? "N-400.pdf" };
}
