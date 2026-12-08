import { getSupabaseClient } from "@/lib/supabase";

export const API_BASE_URL = import.meta.env?.VITE_API_BASE_URL || "http://localhost:8000";

// ============================================================
// Auth
// ============================================================

/**
 * Thrown when a protected call is attempted with no active Supabase
 * session. Every route's existing catch/error-display logic surfaces
 * this like any other API error — there is never a silent fallback to
 * an unauthenticated request.
 */
export class AuthenticationRequiredError extends Error {
  constructor(message = "You must be signed in to do this.") {
    super(message);
    this.name = "AuthenticationRequiredError";
  }
}

async function getAccessToken(): Promise<string | null> {
  const supabase = getSupabaseClient();
  if (!supabase) return null;
  const { data } = await supabase.auth.getSession();
  return data.session?.access_token ?? null;
}

/**
 * The ONE centralized authenticated request path. Every protected backend
 * call goes through this — do not re-implement token fetching per call
 * site or per component. Throws AuthenticationRequiredError rather than
 * silently sending an unauthenticated request when there's no session.
 */
async function authFetch(url: string, options: RequestInit = {}): Promise<Response> {
  const token = await getAccessToken();
  if (!token) {
    throw new AuthenticationRequiredError();
  }
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${token}`);
  return fetch(url, { ...options, headers });
}

// ============================================================
// Types
// ============================================================

export interface SearchResult {
  paper: string;
  authors: string;
  abstract: string;
  text: string;
  page: number;
}

export interface Citation {
  paper: string;
  source: string;
  page: number;
  /** The passage's paper. Tells apart two PDFs that share a file name. */
  paper_id?: string;
  /**
   * Set by the backend: true when the answer explicitly cited this
   * passage's page. Evidence that was supplied to the model but not
   * cited is still returned (never filtered out) so the disclosed
   * evidence set stays exactly the set the model was given.
   */
  cited?: boolean;
}

/**
 * Splits the backend's evidence set into what the answer actually cited
 * versus what was retrieved and supplied but went unused. Purely a read
 * of the backend's `cited` flag — this never parses the answer text and
 * never reconstructs citations client-side.
 */
export function partitionCitations(citations: Citation[]): {
  cited: Citation[];
  alsoRetrieved: Citation[];
} {
  return {
    cited: citations.filter((c) => c.cited),
    alsoRetrieved: citations.filter((c) => !c.cited),
  };
}

export interface UploadResult {
  message: string;
  paper_id: string;
  filename: string;
  status: string;
  saved_path: string;
  duplicate?: boolean;
}

export interface IndexedPaper {
  paper_id: string;
  points: number;
}

export interface FailedPaper {
  paper_id: string;
  error: string;
}

// Matches the real /index-document response shape exactly — this
// previously declared pdfs_indexed/chunks_indexed, fields the backend
// has never actually returned, which is why the upload success banner
// used to read "Indexed undefined PDFs · undefined chunks stored in
// Qdrant" regardless of outcome.
export interface IndexResult {
  status: string;
  papers_found: number;
  papers_indexed: number;
  papers_failed: number;
  indexed: IndexedPaper[];
  failed: FailedPaper[];
}

export interface IndexOutcome {
  kind: "indexed" | "already-indexed" | "failed";
  message: string;
}

/**
 * Turns a raw /index-document response into an unambiguous outcome + a
 * human-readable message built only from fields the backend actually
 * returns. papers_indexed === 0 is NOT necessarily a failure (it also
 * means "nothing new to index, already indexed") — only papers_failed > 0
 * is a real failure.
 */
export function describeIndexResult(result: IndexResult): IndexOutcome {
  if (result.papers_indexed > 0) {
    const totalChunks = result.indexed.reduce((sum, p) => sum + (p.points ?? 0), 0);
    return {
      kind: "indexed",
      message: `Indexed ${result.papers_indexed} PDF${result.papers_indexed !== 1 ? "s" : ""} · ${totalChunks} chunk${totalChunks !== 1 ? "s" : ""} stored in Qdrant`,
    };
  }
  if (result.papers_failed > 0) {
    const failure = result.failed[0]?.error;
    return {
      kind: "failed",
      // Provider throttling text can carry billing wording, which is not
      // ours to show; genuine indexing errors still surface verbatim.
      message: isRateLimitMessage(failure)
        ? RATE_LIMITED_MESSAGE
        : failure || "Indexing failed for the uploaded paper.",
    };
  }
  return {
    kind: "already-indexed",
    message: "This paper is already indexed and ready to search and ask.",
  };
}

export interface SummarizeResult {
  status: string;
  paper: string;
  source: string;
  authors: string;
  keywords: string;
  abstract: string;
  summary: string;
  pages_found: string[];
  chunks_used: number;
}

export interface CompareResult {
  status: string;
  paper1: string;
  paper2: string;
  source1: string;
  source2: string;
  comparison: string;
  paper1_chunks: number;
  paper2_chunks: number;
}

export interface ResearchResult {
  status: string;
  query: string;
  report: string;
  citations: Citation[];
  /**
   * Null for a report restored from storage: the chunk count belongs to
   * the generation run and is not kept with the row, so the restored
   * view omits it rather than inventing a number.
   */
  chunks_used: number | null;
  sources_used: number;
}

export interface PaperDetails {
  status: string;
  paper: string;
  paper_id: string;
  source: string;
  authors: string;
  keywords: string;
  abstract: string;
  total_chunks: number;
  preview: string;
}

export interface DashboardStats {
  status: string;
  total_papers: number;
  total_chunks: number;
  recent_papers: string[];
}

export interface AskStreamEvent {
  type: "status" | "token" | "done" | "error";
  /** On an error frame: the backend's failure code, when it sent one. */
  code?: string;
  text?: string;
  citations?: Citation[];
  sources?: Citation[];
  is_followup?: boolean;
  /**
   * On the done frame: pages the answer cites that none of `citations` is
   * on. Read it with readUnsupportedPages (lib/citation-check.ts).
   */
  unsupported_pages?: number[];
}

// ============================================================
// Core APIs
// ============================================================

/**
 * Shown wherever an upstream embedding call is throttled. Deliberately
 * provider-neutral and free of billing wording: this same text now backs
 * Ask, Compare, Reports, Paper details and indexing, not just search.
 */
const RATE_LIMITED_MESSAGE =
  "The research service is busy right now. Please wait a moment and try again.";

/**
 * Thrown when an upstream provider call is rate-limited. The backend never
 * answers 429 itself: once its own Voyage backoff is exhausted it returns
 * 200 with {"status": "error", "message": <Voyage's text>}, so both shapes
 * are recognised. The upstream message is not carried through — it can
 * contain provider billing details that do not belong in the UI.
 */
export class RateLimitError extends Error {
  constructor(message = RATE_LIMITED_MESSAGE) {
    super(message);
    this.name = "RateLimitError";
  }
}

// Upstream throttling as it reaches us through the backend's 200
// {"status": "error"} body. Quota/credit/billing variants are matched
// deliberately: they are the same "wait and try again" situation, and
// letting them fall through as ordinary errors is exactly what lets
// React Query retry straight back into the limit.
const RATE_LIMIT_MESSAGE = /rate.?limit|too many requests|quota|insufficient credit|billing/i;

function isRateLimitMessage(message: unknown): boolean {
  return typeof message === "string" && RATE_LIMIT_MESSAGE.test(message);
}

/**
 * The ONE place a backend 200 {"status": "error"} body becomes an
 * exception. Upstream throttling becomes RateLimitError, carrying our
 * wording rather than the provider's. Every other backend message is
 * passed through unchanged — those are this application's own diagnostics
 * ("Paper not found: x.pdf") and are worth showing.
 */
function throwForErrorBody(data: { message?: unknown }, fallback: string): never {
  if (isRateLimitMessage(data.message)) {
    throw new RateLimitError();
  }
  throw new Error(typeof data.message === "string" && data.message ? data.message : fallback);
}

/**
 * A refusal that asking again cannot change: the paper does not exist, or
 * its title names more than one paper. Never retried.
 */
export class FinalRequestError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "FinalRequestError";
  }
}

/**
 * React Query retry rule for provider-backed queries: a throttled request
 * must never be retried, since that only spends more of the same quota,
 * and neither is a final refusal. Everything else keeps the default three
 * attempts.
 */
export function retryUnlessRateLimited(failureCount: number, error: Error): boolean {
  return (
    !(error instanceof RateLimitError || error instanceof FinalRequestError) && failureCount < 3
  );
}

export async function searchPapers(query: string, signal?: AbortSignal): Promise<SearchResult[]> {
  const response = await authFetch(`${API_BASE_URL}/search?query=${encodeURIComponent(query)}`, {
    signal,
  });
  if (response.status === 429) {
    throw new RateLimitError();
  }
  const data = await response.json();
  if (data.status !== "success") {
    throwForErrorBody(data, "Search failed");
  }
  return data.results;
}

/**
 * Streams /ask-stream via fetch() + a manual SSE reader — deliberately
 * NOT EventSource, which cannot set custom request headers and so has no
 * way to carry Authorization: Bearer <token>. The token is sent as a
 * normal header here; it is never placed in the URL/query string.
 */
export async function streamAskQuestion(
  question: string,
  onEvent: (event: AskStreamEvent) => void,
  signal?: AbortSignal,
  paperId?: string,
): Promise<void> {
  const token = await getAccessToken();
  if (!token) {
    throw new AuthenticationRequiredError();
  }

  // paper_id narrows retrieval to one paper. The server still applies
  // its own owner filter unconditionally and verifies the paper belongs
  // to the caller, so this parameter can only narrow, never widen.
  const scope = paperId ? `&paper_id=${encodeURIComponent(paperId)}` : "";
  const url = `${API_BASE_URL}/ask-stream?question=${encodeURIComponent(question)}${scope}`;
  const response = await fetch(url, {
    headers: { Authorization: `Bearer ${token}` },
    signal,
  });

  if (!response.ok || !response.body) {
    if (response.status === 401) {
      throw new AuthenticationRequiredError();
    }
    throw new Error(`Ask stream failed (${response.status})`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  // Every stream must end in exactly one visible outcome. Two endings used
  // to show nothing: a "done" frame with no answer text (the page then
  // listed the retrieved passages as "also retrieved" under an empty
  // answer), and a stream that closed with no final frame at all (the Ask
  // page kept its spinner). Both become an error frame here, so every
  // caller renders them through its existing error path.
  let answered = false;
  let finished = false;
  const deliver = (received: AskStreamEvent) => {
    if (finished) return;
    if (received.type === "token" && received.text) answered = true;
    const event: AskStreamEvent =
      received.type === "done" && !answered
        ? { type: "error", code: "generation_incomplete", text: ANSWER_INCOMPLETE_MESSAGE }
        : received;
    if (event.type === "done" || event.type === "error") finished = true;
    onEvent(event);
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });

    // SSE frames are separated by a blank line, matching the backend's
    // `data: {json}\n\n` framing (generate_sse_event in ask_stream.py).
    let boundary: number;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const rawEvent = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);

      for (const line of rawEvent.split("\n")) {
        if (!line.startsWith("data:")) continue;
        const jsonText = line.slice(5).trim();
        if (!jsonText) continue;
        let event: AskStreamEvent;
        try {
          event = JSON.parse(jsonText) as AskStreamEvent;
        } catch {
          // Malformed frame — skip it, matching the previous
          // EventSource implementation's silent-skip behavior.
          continue;
        }
        deliver(event);
      }
    }
  }

  if (!finished) {
    deliver({ type: "error", code: "stream_interrupted", text: ANSWER_INTERRUPTED_MESSAGE });
  }
}

/** Matches the backend's generation_incomplete wording (app/core/providers.py). */
const ANSWER_INCOMPLETE_MESSAGE = "The answer could not be completed. Please try again.";

const ANSWER_INTERRUPTED_MESSAGE =
  "The connection closed before the answer finished. Please try again.";

export async function uploadPaper(file: File): Promise<UploadResult> {
  const formData = new FormData();
  formData.append("file", file);
  const response = await authFetch(`${API_BASE_URL}/upload`, {
    method: "POST",
    body: formData,
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.message || data.detail || "Upload failed");
  }
  // Defense in depth: a "duplicate" response body must never be treated
  // as success if the underlying paper's status is actually "failed" —
  // the backend no longer returns this combination, but this call site
  // should never silently proceed to auto-indexing on it either way.
  if (data.status === "failed") {
    throw new Error(data.message || "Upload failed");
  }
  return data;
}

export async function indexDocuments(): Promise<IndexResult> {
  const response = await authFetch(`${API_BASE_URL}/index-document`, {
    method: "POST",
  });
  const data = await response.json();
  if (data.status !== "success") {
    throw new Error(data.message || "Indexing failed");
  }
  return data;
}

export async function getDashboardStats(): Promise<DashboardStats> {
  const response = await authFetch(`${API_BASE_URL}/stats`);
  const data = await response.json();
  if (data.status !== "success") {
    throw new Error(data.message || "Stats fetch failed");
  }
  return data;
}

// ============================================================
// Research APIs
// ============================================================

export async function summarizePaper(paperName: string): Promise<SummarizeResult> {
  const response = await authFetch(
    `${API_BASE_URL}/summarize-paper?paper_name=${encodeURIComponent(paperName)}`,
  );
  const data = await response.json();
  if (data.status !== "success") {
    throwForErrorBody(data, "Summarization failed");
  }
  return data;
}

export async function comparePapers(paper1: string, paper2: string): Promise<CompareResult> {
  const response = await authFetch(
    `${API_BASE_URL}/compare-papers?paper1=${encodeURIComponent(paper1)}&paper2=${encodeURIComponent(paper2)}`,
  );
  const data = await response.json();
  if (data.status !== "success") {
    throwForErrorBody(data, "Comparison failed");
  }
  return data;
}

export async function generateReport(query: string): Promise<ResearchResult> {
  const response = await authFetch(`${API_BASE_URL}/research?query=${encodeURIComponent(query)}`);
  const data = await response.json();
  if (data.status !== "success") {
    throwForErrorBody(data, "Report generation failed");
  }
  return data;
}

/**
 * The owner's most recent stored report, or null if they have none.
 *
 * Read-only: it never generates, so restoring the Reports page after a
 * refresh costs no AI quota and creates no new report row.
 */
export async function getLatestReport(): Promise<ResearchResult | null> {
  const response = await authFetch(`${API_BASE_URL}/latest-report`);

  // A new account with no report yet is an empty state, not an error.
  if (response.status === 404) {
    return null;
  }

  const data = await response.json();
  if (data.status !== "success") {
    throwForErrorBody(data, "Failed to load saved report");
  }

  const citations = data.citations ?? [];

  return {
    status: data.status,
    query: data.query,
    report: data.report_markdown,
    citations,
    // len(citations) is exactly how /research computes sources_used.
    sources_used: citations.length,
    chunks_used: null,
  };
}

/**
 * The owner's own PDF, as an object URL for an <iframe>.
 *
 * The `papers` bucket is private and stays private: there is no signed
 * URL and no public object. The bytes come over the authenticated API
 * and become an in-memory blob URL, so the Storage path is never seen by
 * the browser. Callers MUST revoke the returned URL when done.
 */
export async function getPaperFileUrl(paperId: string): Promise<string> {
  const response = await authFetch(
    `${API_BASE_URL}/paper-file?paper_id=${encodeURIComponent(paperId)}`,
  );

  if (response.status === 404) {
    throw new Error("Paper not found.");
  }
  if (!response.ok) {
    throw new Error("The paper file is currently unavailable.");
  }

  return URL.createObjectURL(await response.blob());
}

/** /paper-details error codes that the same request will always get again. */
const FINAL_PAPER_DETAILS_CODES = new Set(["paper_not_found", "ambiguous_title"]);

export async function getPaperDetails(paperName: string): Promise<PaperDetails> {
  const response = await authFetch(
    `${API_BASE_URL}/paper-details?paper_name=${encodeURIComponent(paperName)}`,
  );
  // The backend's own burst limit answers 429 with a normalized body;
  // treated like provider throttling, so it is not retried into.
  if (response.status === 429) {
    throw new RateLimitError();
  }
  const data = await response.json();
  if (data.status !== "success") {
    if (FINAL_PAPER_DETAILS_CODES.has(data.code)) {
      throw new FinalRequestError(
        typeof data.message === "string" && data.message ? data.message : "Paper not found.",
      );
    }
    throwForErrorBody(data, "Paper details fetch failed");
  }
  return data;
}

/** One paper and where it is in the upload -> index pipeline. */
export interface PaperDetail {
  paper_id: string;
  /** The uploaded file name. An identity, used in routes and lookups. */
  title: string;
  /**
   * The title read from the PDF, for display only (migration 0008).
   * null: not looked for yet. "": looked for, none found. Absent from an
   * API that predates it. Render with paperLabel(), never directly.
   */
  display_title?: string | null;
  status: "uploading" | "uploaded" | "indexing" | "indexed" | "failed" | "deleting";
  /**
   * Application-authored, never a raw exception. The backend writes only
   * neutral wording here precisely because it is rendered.
   */
  status_detail: string | null;
}

/**
 * Every paper this owner has, in any state.
 *
 * getPapers() returns only the titles that are ready to query, which is
 * why a paper that failed to upload or index was invisible in the UI.
 */
export async function getPapersDetailed(): Promise<PaperDetail[]> {
  const response = await authFetch(`${API_BASE_URL}/papers`);
  const data = await response.json();
  if (data.status !== "success") {
    throw new Error(data.message || "Failed to fetch papers");
  }
  return (data.papers_detailed ?? []) as PaperDetail[];
}

/** A file name as it has always been shown: underscores read as spaces. */
export function fileLabel(fileName: string): string {
  return fileName.replace(/_/g, " ");
}

/**
 * What a paper is called on screen: its real title when one was found,
 * otherwise its file name. `title` stays the identity everywhere else.
 */
export function paperLabel(paper: Pick<PaperDetail, "title" | "display_title">): string {
  const found = paper.display_title?.trim();
  return found ? found : fileLabel(paper.title);
}

/** True while a paper's title has never been looked for. */
export function needsTitleLookup(paper: PaperDetail): boolean {
  return (
    paper.display_title === null && (paper.status === "indexed" || paper.status === "uploaded")
  );
}

export interface FindTitlesResult {
  /** Papers read in this request. */
  checked: number;
  /** Of those, papers that now have a title. */
  found: number;
  /** Papers still never looked at. */
  remaining: number;
}

/**
 * Reads the real title of papers uploaded before titles were stored.
 * Only page 1 (or 2) of each PDF is read: nothing is re-indexed.
 */
export async function findPaperTitles(): Promise<FindTitlesResult> {
  const response = await authFetch(`${API_BASE_URL}/papers/find-titles`, { method: "POST" });
  const data = await response.json();
  if (data.status !== "success") {
    throw new Error(data.message || "Failed to find paper titles");
  }
  return { checked: data.checked, found: data.found, remaining: data.remaining };
}

export async function getPapers(): Promise<string[]> {
  const response = await authFetch(`${API_BASE_URL}/papers`);
  const data = await response.json();
  if (data.status !== "success") {
    throw new Error(data.message || "Failed to fetch papers");
  }
  return data.papers as string[];
}

export async function exportReport(): Promise<void> {
  const response = await authFetch(`${API_BASE_URL}/export-report`);
  if (!response.ok) {
    throw new Error("Export failed");
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "research-report.pdf";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

/** Shown when a failed delete carries no message of the backend's own. */
const DELETE_FAILED_MESSAGE = "Delete failed. Please try again.";

/**
 * The backend's own `detail` from a failed response, or `fallback`. Nothing
 * else in the body is ever shown: a plain-text, HTML or empty body (a
 * gateway's error page, say) gets the fallback — never a JSON parsing
 * error, and never the raw text.
 */
async function errorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const data = await response.json();
    if (typeof data?.detail === "string" && data.detail) return data.detail;
  } catch {
    // Not JSON: fall through to our own wording.
  }
  return fallback;
}

/**
 * Deletes exactly one paper, named by its immutable id — never by title.
 * Two different PDFs can share a filename, and a title-based delete used
 * to remove whichever matching row the database returned first.
 */
export async function deletePaper(paperId: string): Promise<void> {
  const response = await authFetch(`${API_BASE_URL}/papers/${encodeURIComponent(paperId)}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    throw new Error(await errorDetail(response, DELETE_FAILED_MESSAGE));
  }
  await response.json();
}

/** Shown when a failed re-index carries no message of the backend's own. */
const REINDEX_FAILED_MESSAGE = "Re-indexing failed. Please try again.";

export interface ReindexResult {
  status: "success";
  paper_id: string;
  points: number;
}

/**
 * Re-indexes one of the user's own papers, named by its id: the backend
 * reads its PDF again and replaces its passages and metadata, under the
 * same claim and daily indexing allowance as a first index.
 *
 * A refusal carries the backend's own `detail` (busy, not found, failed
 * partway). A usage-limit refusal (daily allowance spent, another index
 * run in progress) carries an application-authored `message` instead, and
 * that is shown. Anything else gets our own wording.
 */
export async function reindexPaper(paperId: string): Promise<ReindexResult> {
  const response = await authFetch(
    `${API_BASE_URL}/papers/${encodeURIComponent(paperId)}/reindex`,
    { method: "POST" },
  );
  if (!response.ok) {
    let message = REINDEX_FAILED_MESSAGE;
    try {
      const data = await response.json();
      if (typeof data?.detail === "string" && data.detail) {
        message = data.detail;
      } else if (
        typeof data?.code === "string" &&
        typeof data?.message === "string" &&
        data.message
      ) {
        message = data.message;
      }
    } catch {
      // Not JSON: keep our own wording.
    }
    throw new Error(message);
  }
  return response.json();
}

// ============================================================
// Paper Intelligence (read path)
// ============================================================

/** One reference into the paper. Identity is the (page, chunk_id) PAIR —
 *  chunk_id is an index within its page, so it is not unique on its own. */
export interface IntelligenceEvidence {
  page: number;
  chunk_id: number;
  quote: string | null;
}

export interface IntelligenceSection {
  status: "answered" | "not_specified";
  summary: string | null;
  evidence: IntelligenceEvidence[];
}

/** The ten sections, in the order they are generated and displayed. */
export const INTELLIGENCE_SECTION_ORDER = [
  "research_problem",
  "research_objective",
  "methodology",
  "dataset",
  "experimental_setup",
  "evaluation_metrics",
  "key_results",
  "contributions",
  "limitations",
  "reproducibility",
] as const;

export type IntelligenceSectionName = (typeof INTELLIGENCE_SECTION_ORDER)[number];

export type PaperIntelligenceSections = Record<IntelligenceSectionName, IntelligenceSection>;

export interface PaperIntelligenceResult {
  paper_id: string;
  paper: string;
  intelligence: PaperIntelligenceSections;
  generated_at: string;
  model: string;
  schema_version: string;
  superseded: boolean;
}

/** A POST response: the stored object plus what that run used. */
export interface GeneratedPaperIntelligenceResult extends PaperIntelligenceResult {
  chunks_used?: number;
  pages_covered?: number;
}

/**
 * The read endpoint's 404: the paper does not exist, is malformed, or is
 * someone else's — one answer for all three.
 *
 * Typed so the panel can tell "this paper is not yours to analyse" (offer
 * nothing) apart from every other read failure, such as a stored row that
 * no longer parses, whose own message tells the user to generate again.
 * The message is unchanged from before this type existed.
 */
export class PaperIntelligenceNotFoundError extends Error {
  constructor(message = "Paper not found.") {
    super(message);
    this.name = "PaperIntelligenceNotFoundError";
  }
}

function paperIntelligenceUrl(paperId: string): string {
  // The id travels as a query parameter; the token travels in the
  // Authorization header via authFetch and is never placed in a URL.
  return `${API_BASE_URL}/paper-intelligence?paper_id=${encodeURIComponent(paperId)}`;
}

/**
 * The stored analysis for one of the caller's own papers.
 *
 * Returns null for "nothing generated yet" — an empty state, not an
 * error, and deliberately NOT a trigger to generate one. Reading is a
 * database lookup on the server; it makes no provider call and spends no
 * generation allowance, so it is safe on every page load.
 *
 * A paper that does not exist and a paper belonging to someone else both
 * surface as 404 and are reported identically, matching the rest of the
 * paper APIs.
 */
export async function getPaperIntelligence(
  paperId: string,
): Promise<PaperIntelligenceResult | null> {
  const response = await authFetch(paperIntelligenceUrl(paperId));

  if (response.status === 404) {
    throw new PaperIntelligenceNotFoundError();
  }

  const data = await response.json();

  // The owner's paper, with no analysis stored yet.
  if (data.status === "not_generated") {
    return null;
  }

  if (data.status !== "success") {
    throwForErrorBody(data, "Could not load the paper analysis");
  }

  return data as PaperIntelligenceResult;
}

const GENERATE_INTELLIGENCE_FAILED = "The paper analysis could not be completed.";

/**
 * Generate — or regenerate — the structured analysis of one of the
 * caller's own papers. Only ever called from an explicit user action.
 *
 * Charges one AI generation on the server, and only once the request is
 * about to reach the model: a paper that is missing, someone else's or not
 * yet indexed is refused before any charge. The server decides ownership
 * from the verified JWT; nothing here sends an owner id.
 *
 * Never retried automatically, here or by the caller. A retry would spend
 * another unit, and a failed run has already left any existing analysis
 * exactly as it was.
 *
 * Error handling follows the summarize/report convention rather than the
 * relationship one: the body is parsed whatever the status, so a daily
 * quota 429 keeps the backend's authored wording ("You've reached today's
 * limit…"), while throttling still becomes RateLimitError via
 * throwForErrorBody. A response that is not JSON, or a request that never
 * completed, becomes an authored message rather than a raw parser or
 * browser error.
 */
export async function generatePaperIntelligence(
  paperId: string,
): Promise<GeneratedPaperIntelligenceResult> {
  let response: Response;
  try {
    response = await authFetch(paperIntelligenceUrl(paperId), { method: "POST" });
  } catch (err) {
    if (err instanceof AuthenticationRequiredError) throw err;
    throw new Error(GENERATE_INTELLIGENCE_FAILED);
  }

  let data: { status?: unknown; message?: unknown };
  try {
    data = await response.json();
  } catch {
    throw new Error(GENERATE_INTELLIGENCE_FAILED);
  }

  if (data.status !== "success") {
    throwForErrorBody(data, GENERATE_INTELLIGENCE_FAILED);
  }

  return data as unknown as GeneratedPaperIntelligenceResult;
}

// ============================================================
// Evidence passages — the source text behind a stored analysis
// ============================================================

/**
 * One cited reference, resolved by the server to the chunk it names.
 *
 * `text` is present only when `status` is "found", and is then the chunk
 * exactly as it is stored — extracted from the PDF, never written by a
 * model. Every other status ("missing_chunk", "duplicate_chunk_identity",
 * "malformed_payload", "over_budget") carries no text: the server never
 * substitutes a different chunk for one it could not resolve.
 */
export interface EvidencePassage {
  page: number;
  chunk_id: number;
  status: string;
  text: string | null;
}

export interface PaperEvidenceResult {
  paper_id: string;
  generated_at: string;
  /**
   * The paper's record changed after the analysis was generated, which
   * every re-index does. A caution about the paper as a whole — it does
   * not say that any particular passage changed.
   */
  reindexed_since_analysis: boolean;
  items: EvidencePassage[];
}

const EVIDENCE_UNAVAILABLE = "The source text could not be loaded.";

/**
 * The source passages behind the stored analysis of one of the caller's
 * own papers.
 *
 * Read-only on the server, and cheap: an exact lookup of the chunks the
 * stored analysis cites. No model call, no generation, no AI allowance
 * spent. The server chooses which chunks to return — the request names a
 * paper and nothing else — and decides ownership from the verified JWT.
 *
 * Returns null when the paper has no stored analysis, so there is nothing
 * to resolve. Never retried here.
 *
 * A response that is not JSON, or a request that never completed, becomes
 * an authored message rather than a raw parser or browser error.
 */
export async function getPaperEvidence(paperId: string): Promise<PaperEvidenceResult | null> {
  let response: Response;
  try {
    response = await authFetch(
      `${API_BASE_URL}/paper-evidence?paper_id=${encodeURIComponent(paperId)}`,
    );
  } catch (err) {
    if (err instanceof AuthenticationRequiredError) throw err;
    throw new Error(EVIDENCE_UNAVAILABLE);
  }

  if (response.status === 404) {
    // Unknown, malformed and another owner's paper are one answer.
    throw new PaperIntelligenceNotFoundError();
  }

  let data: { status?: unknown; message?: unknown; items?: unknown };
  try {
    data = await response.json();
  } catch {
    throw new Error(EVIDENCE_UNAVAILABLE);
  }

  // The owner's paper, with no analysis stored: nothing to resolve.
  if (data.status === "not_generated") {
    return null;
  }

  if (data.status !== "success") {
    throwForErrorBody(data, EVIDENCE_UNAVAILABLE);
  }

  if (!Array.isArray(data.items)) {
    throw new Error(EVIDENCE_UNAVAILABLE);
  }

  return data as unknown as PaperEvidenceResult;
}

// ============================================================
// Paper relationship — the AI tier over two papers
// ============================================================

/** One reference into ONE paper's evidence. Location only — never text. */
export interface RelationshipEvidence {
  page: number;
  chunk_id: number;
}

/** How the two papers' claims for one section relate. */
export interface RelationshipSection {
  relation: "aligned" | "divergent" | "complementary" | "not_comparable";
  /** The model's reading. Always labelled as an interpretation in the UI. */
  statement: string;
  /** Into Paper A only. Never interchangeable with cites_b. */
  cites_a: RelationshipEvidence[];
  cites_b: RelationshipEvidence[];
}

/**
 * The stored relationship for one canonical pair.
 *
 * `relationship.sections` holds ONLY the sections that were comparable —
 * both papers grounded a claim and the evidence still rehydrated — so it
 * is a subset of the canonical ten, not all of them.
 *
 * `stale` and `stale_reason` are the SERVER's verdict, computed from the
 * two source analyses' current generated_at values. The frontend renders
 * them and never recomputes them: two independent staleness rules would
 * disagree the first time either changed.
 */
export interface PaperRelationshipResult {
  paper_a_id: string;
  paper_b_id: string;
  relationship: { sections: Record<string, RelationshipSection> };
  /** The source analyses this relationship was derived from. */
  paper_a_generated_at: string;
  paper_b_generated_at: string;
  /** When the RELATIONSHIP ran — independent of both stamps above. */
  generated_at: string;
  model: string;
  schema_version: string;
  stale: boolean;
  stale_reason: "source_intelligence_changed" | "source_intelligence_missing" | null;
  superseded: boolean;
  /** POST only: false when a fresh stored relationship was returned as-is. */
  regenerated?: boolean;
  comparable_sections?: string[];
  evidence_used?: { paper_a: number; paper_b: number };
}

/**
 * A relationship request the server refused for a reason the UI must act
 * on differently, carrying the backend's own stable `code`.
 *
 * A typed code rather than message matching: the four 422/409 states need
 * four different affordances — one offers a retry, one must NOT offer one,
 * one links to a specific paper — and branching on prose would break the
 * moment a message is reworded. The `message` stays the backend's authored
 * wording and is what gets rendered.
 */
export class RelationshipStateError extends Error {
  constructor(
    public code: string,
    message: string,
    /** Extra fields the backend attached, e.g. paper_a_analysed. */
    public detail: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "RelationshipStateError";
  }
}

function relationshipUrl(paperAId: string, paperBId: string): string {
  // Ids only, as query parameters. The token travels in the Authorization
  // header via authFetch and is never placed in a URL.
  return (
    `${API_BASE_URL}/paper-relationship` +
    `?paper_a_id=${encodeURIComponent(paperAId)}` +
    `&paper_b_id=${encodeURIComponent(paperBId)}`
  );
}

/**
 * Turn a non-2xx relationship response into the right exception.
 *
 * Shared by both helpers so GET and POST cannot drift apart on what a 409
 * or a 422 means. Returns nothing — it always throws.
 */
async function throwForRelationshipStatus(response: Response): Promise<never> {
  if (response.status === 429) {
    // Existing convention: our wording, never the provider's.
    throw new RateLimitError();
  }

  let data: Record<string, unknown> = {};
  try {
    data = (await response.json()) as Record<string, unknown>;
  } catch {
    // A body that is not JSON must not become a raw parse error.
  }

  const code = typeof data.code === "string" ? data.code : "";
  const message =
    typeof data.message === "string" && data.message
      ? data.message
      : "The comparison could not be loaded.";

  if (response.status === 409 || response.status === 422) {
    throw new RelationshipStateError(code, message, data);
  }

  if (response.status === 404) {
    // Unknown, malformed and another owner's paper are one answer.
    throw new Error(message);
  }

  // 500 and anything else: the backend already sanitized this.
  throw new Error(message);
}

/**
 * The stored relationship for two of the caller's own papers.
 *
 * Returns null for "nothing generated for this pair yet" — an empty state,
 * not an error, and deliberately NOT a trigger to generate one. Reading is
 * a database lookup on the server: no provider call, no generation
 * allowance spent, safe on every page load.
 */
export async function getPaperRelationship(
  paperAId: string,
  paperBId: string,
): Promise<PaperRelationshipResult | null> {
  const response = await authFetch(relationshipUrl(paperAId, paperBId));

  if (response.status === 404) {
    const data = (await response.json().catch(() => ({}))) as Record<string, unknown>;
    // The owner's own pair, with nothing generated yet.
    if (data.code === "relationship_not_generated") return null;
    throw new Error(
      typeof data.message === "string" && data.message ? data.message : "Paper not found.",
    );
  }

  if (!response.ok) {
    await throwForRelationshipStatus(response);
  }

  const data = await response.json();

  if (data.status !== "success") {
    throwForErrorBody(data, "Could not load the relationship analysis");
  }

  return data as PaperRelationshipResult;
}

/**
 * Generate — or return the already-current — relationship for two papers.
 *
 * Charges one AI generation ONLY when the server actually calls the model:
 * a stored relationship that is still current for both analyses comes back
 * with `regenerated: false` and costs nothing.
 *
 * Never retried automatically. A 409 means a source analysis moved while
 * the model was running, and retrying on its own would spend another unit
 * against the same moving target.
 */
export async function generatePaperRelationship(
  paperAId: string,
  paperBId: string,
): Promise<PaperRelationshipResult> {
  const response = await authFetch(relationshipUrl(paperAId, paperBId), {
    method: "POST",
  });

  if (!response.ok) {
    await throwForRelationshipStatus(response);
  }

  const data = await response.json();

  if (data.status !== "success") {
    // 200 with an error body: the established provider/model-rejection
    // contract. throwForErrorBody converts throttling to RateLimitError
    // and passes every other backend-authored message through.
    throwForErrorBody(data, "The comparison could not be completed.");
  }

  return data as PaperRelationshipResult;
}
