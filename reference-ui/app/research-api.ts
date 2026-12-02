import type { AuthorState } from "./draft-status";

export const apiUrl = (path: string) => "/api/" + path;

export async function researchRequest<T>(
  path: string,
  body?: object,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(apiUrl(path), {
    method: body ? "POST" : "GET",
    headers: body ? { "Content-Type": "application/json" } : {},
    credentials: "include",
    cache: "no-store",
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new Error(
      "The Lab Factory API did not return JSON. Check the research workspace connection.",
    );
  }
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || `Request failed (HTTP ${response.status}).`);
  }
  return data;
}

export type RequestSummary = { id: string; objective: string; status: string };
export type RegisteredExperiment = {
  id: string;
  title: string;
  revision: number;
  lab_id: string;
};
export type AnalysisApp = RequestSummary & {
  project_id?: string | null;
  turn: number;
  artifact_digest?: string;
  contexts: { experiment: { title: string; revision: number };
    lab: {name:string; revision:number; instruments: {name:string; model:string; firmware:string}[]};
    stage_calibration?: { origin_mm: number; reading_unit?: string; ticks_per_mm?: number };
    briefing?: unknown }[];
  history: {
    turn: number;
    submission: { question: string; summary: string };
    answer: string | null;
  }[];
};
type Passage = {
  document: string;
  passage: number;
  title: string;
  text: string;
};
type ProcedureStep = {
  text: string;
  citations?: string[];
  amounts?: { what: string; value: number; unit: string }[];
  action?: {
    instrument_id: string;
    command: string;
    settings: { parameter: string; value: number; unit: string }[];
  };
  evidence?: { document: string; passage: number; quote: string }[];
};
/** A fetched source pinned to a draft; the licence is null for web pages. */
export type AttachedSource = {
  title: string; origin: string; connector: string; licence: string | null; retrieved_at: string | null;
};

export type Procedure = {
  order: RequestSummary & {
    experiment_id: string;
    experiment_revision: number;
  };
  state: string;
  author?: AuthorState;
  worker_connected?: boolean | null;
  drafted_by?: string | null;
  question: string | null;
  question_step: number | null;
  previous_order: string | null;
  next_order: string | null;
  submission: { number: number; artifact: { steps?: ProcedureStep[] } } | null;
  documents: { id: string; title: string; kind: string }[];
  sources: Passage[];
  suggested_sources?: { id: string; title: string; locator: string }[];
  source_tier?: number | null;
  attached_sources?: AttachedSource[];
};
