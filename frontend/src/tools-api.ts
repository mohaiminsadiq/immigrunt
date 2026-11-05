// API calls and types for the review tools: Part 9 screening, evidence, travel, planner, client message, source viewer.
import { ApiError, type Answers, type Authority, type Profile } from "./api";

export interface Crossing {
  date: string;
  type: "arrival" | "departure" | "stamp";
  location: string | null;
  source: "i94" | "passport_stamp";
}

export interface TravelFile {
  filename: string;
  crossings: Crossing[];
}

export interface TravelRow {
  left: string | null;
  back: string | null;
  location: string | null;
  trip_index: number | null;
  status: "match" | "differs" | "missing" | "open" | "first";
  fix: { date_left_us: string; date_returned_us: string } | null;
}

export interface TravelResult {
  from: string | null;
  to: string | null;
  rows: TravelRow[];
  stamps: { date: string; location: string | null; trip_index: number | null }[];
}

export interface ScreeningQuestion {
  id: string;
  number: string;
  group: string;
  question: string;
  risky_answer: "yes" | "no";
}

export interface EvidenceItem {
  id: string;
  group: string;
  title: string;
  why: string;
  requirement: "required" | "recommended";
  status: "have" | "missing";
  files: string[];
  overridden: boolean;
  authority: Authority;
}

export interface Scenario {
  clean_date: string | null;
  rebuttal_date: string | null;
  reasons: string[];
  after_return_date?: string | null;
  rebuttal_after_return_date?: string | null;
}

export type Plan =
  | { ready: false; message: string }
  | {
      ready: true;
      statutory_years: number;
      days_required: number;
      constraints: { label: string; date: string }[];
      current: Scenario;
      with_trip: Scenario | null;
      notes: { severity: "critical" | "risk" | "verify"; text: string }[];
      authority: Authority;
    };

export interface FollowUp {
  message: string;
  counts: Record<string, number>;
}

export interface LocatedPage {
  number: number;
  image: string;
  boxes: { x: number; y: number; w: number; h: number }[];
}

export type Located =
  | { kind: "pages"; method: string; found: boolean; page_count: number; pages: LocatedPage[] }
  | { kind: "text"; method: string; found: boolean; lines: { text: string; hit: boolean }[] };

export interface CaseData {
  profile: Profile;
  answers: Answers;
  crossings: Crossing[];
}

async function ok(res: Response): Promise<Response> {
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

async function post<T>(url: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });
  return (await ok(res)).json();
}

async function upload<T>(url: string, file: File, fields: Record<string, string> = {}, signal?: AbortSignal): Promise<T> {
  const form = new FormData();
  form.append("file", file);
  Object.entries(fields).forEach(([k, v]) => form.append(k, v));
  return (await ok(await fetch(url, { method: "POST", body: form, signal }))).json();
}

export const getScreeningQuestions = async (): Promise<ScreeningQuestion[]> =>
  (await (await ok(await fetch("/api/forms/n-400/screening"))).json()).questions;

export const getEvidence = async (
  data: CaseData, documents: { filename: string; document_type: string }[], overrides: Record<string, boolean>,
): Promise<EvidenceItem[]> => (await post<{ items: EvidenceItem[] }>("/api/forms/n-400/evidence", { ...data, documents, overrides })).items;

export const getPlan = (data: CaseData, trip: { date_left_us: string | null; date_returned_us: string | null } | null) =>
  post<Plan>("/api/forms/n-400/plan", { ...data, trip });

export const getFollowUp = (
  data: CaseData, documents: { filename: string; document_type: string }[], overrides: Record<string, boolean>, toConfirm: string[],
) => post<FollowUp>("/api/forms/n-400/follow-up", { ...data, documents, overrides, to_confirm: toConfirm });

export const getLanguages = async (): Promise<string[]> => (await (await ok(await fetch("/api/translate/languages"))).json()).languages;

export const translate = async (text: string, language: string, signal: AbortSignal): Promise<string> =>
  (await post<{ text: string }>("/api/translate", { text, language }, signal)).text;

export const readTravelHistory = (file: File) => upload<TravelFile>("/api/travel/history", file);

export const readStamps = (file: File, signal: AbortSignal) => upload<TravelFile>("/api/travel/stamps", file, {}, signal);

export const locateValue = (file: File, value: unknown) => upload<Located>("/api/documents/locate", file, { value: JSON.stringify(value) });

export const mdy = (iso: string | null | undefined): string => {
  if (!iso) return "–";
  const [y, m, d] = iso.split("-");
  return d ? `${m}/${d}/${y}` : iso;
};
