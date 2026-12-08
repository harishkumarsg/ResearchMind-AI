/**
 * The last Ask answer, kept in this browser tab so a page refresh does not
 * lose it.
 *
 * sessionStorage, not localStorage: an entry lives only as long as the tab
 * it was asked in. Entries are keyed by the signed-in user's id, and
 * auth-context.tsx removes every entry on sign-out and whenever a different
 * user signs in, so a shared computer never shows one person's answer to
 * another. Only a complete answer is kept, with the exact sources the
 * backend returned for it: a restored answer is never shown without its
 * evidence.
 *
 * Storage can be unavailable (private mode, a full quota, a browser
 * setting). Every access is wrapped: a failure only means the answer is
 * not kept.
 */
/** A source as the Ask page holds it (the page may arrive as a string). */
export interface SavedCitation {
  paper: string;
  source: string;
  page: number | string;
  paper_id?: string;
  cited?: boolean;
}

const PREFIX = "researchmind:last-answer:";
const VERSION = 1;

export interface LastAnswer {
  question: string;
  answer: string;
  citations: SavedCitation[];
  /**
   * Pages the answer cites but never read (lib/citation-check.ts), so a
   * restored answer keeps its warning. Absent in entries saved before it
   * existed, which read as none.
   */
  unsupportedPages?: number[];
}

function tabStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

function isCitation(value: unknown): value is SavedCitation {
  if (typeof value !== "object" || value === null) return false;
  const c = value as Record<string, unknown>;
  return (
    typeof c.paper === "string" &&
    typeof c.source === "string" &&
    (typeof c.page === "number" || typeof c.page === "string") &&
    (c.paper_id === undefined || typeof c.paper_id === "string") &&
    (c.cited === undefined || typeof c.cited === "boolean")
  );
}

function isPageList(value: unknown): value is number[] {
  return (
    Array.isArray(value) &&
    value.every((page) => typeof page === "number" && Number.isInteger(page) && page >= 1)
  );
}

export function saveLastAnswer(userId: string, value: LastAnswer): void {
  const storage = tabStorage();
  if (!storage || !userId || !value.answer) return;
  try {
    storage.setItem(PREFIX + userId, JSON.stringify({ v: VERSION, ...value }));
  } catch {
    // Full or disabled: the answer is simply not kept.
  }
}

/** The user's last complete answer in this tab, or null. Anything that does
 * not have the expected shape is ignored rather than partly shown. */
export function loadLastAnswer(userId: string): LastAnswer | null {
  const storage = tabStorage();
  if (!storage || !userId) return null;
  try {
    const raw = storage.getItem(PREFIX + userId);
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (
      data?.v !== VERSION ||
      typeof data.question !== "string" ||
      typeof data.answer !== "string" ||
      !data.answer ||
      !Array.isArray(data.citations) ||
      !data.citations.every(isCitation) ||
      (data.unsupportedPages !== undefined && !isPageList(data.unsupportedPages))
    ) {
      return null;
    }
    return {
      question: data.question,
      answer: data.answer,
      citations: data.citations,
      ...(data.unsupportedPages ? { unsupportedPages: data.unsupportedPages } : {}),
    };
  } catch {
    return null;
  }
}

/** Removes every saved answer in this tab, whoever it belonged to. */
export function clearLastAnswers(): void {
  const storage = tabStorage();
  if (!storage) return;
  try {
    const keys: string[] = [];
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i);
      if (key?.startsWith(PREFIX)) keys.push(key);
    }
    keys.forEach((key) => storage.removeItem(key));
  } catch {
    // Nothing more can be done; the entries end with the tab anyway.
  }
}
