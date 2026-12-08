/**
 * Two checks on an answer's evidence, shared by the Ask page and the
 * paper page's Ask panel.
 *
 * 1. Pages the answer cites that it never read. The backend compares the
 *    pages cited in the answer with the pages of the passages it was
 *    given, and reports the difference on the done frame as
 *    `unsupported_pages`. The answer text is never changed; the reader is
 *    told plainly, beside it.
 *
 * 2. One entry per page. Two passages from the same page are two pieces of
 *    evidence, so the backend lists both (see ask_stream.py). On screen
 *    they looked like a duplicate ("Page 3", "Page 3"), so they are shown
 *    as one entry that says how many passages it holds.
 */

/** The fields of a source these checks need. */
export interface PageSource {
  paper: string;
  page: number | string;
  paper_id?: string;
  cited?: boolean;
}

export interface PageGroup<C extends PageSource> {
  /** The first passage from this page, in the order the backend gave. */
  citation: C;
  /** How many passages from this page the answer was given. */
  passages: number;
}

/**
 * Passages from the same paper and page, merged into one entry, in the
 * order each page first appears. Papers are told apart by id when the
 * backend sent one, since two different PDFs can share a file name.
 */
export function groupByPage<C extends PageSource>(citations: C[]): PageGroup<C>[] {
  const groups = new Map<string, PageGroup<C>>();
  for (const citation of citations) {
    const key = `${citation.paper_id || citation.paper}\u0000${citation.page}`;
    const group = groups.get(key);
    if (group) {
      group.passages += 1;
    } else {
      groups.set(key, { citation, passages: 1 });
    }
  }
  return [...groups.values()];
}

/**
 * The done frame's `unsupported_pages`, made safe to show: whole page
 * numbers from 1 up, each once, in order. Anything else is dropped, and a
 * frame without the field (an older backend) gives an empty list.
 */
export function readUnsupportedPages(value: unknown): number[] {
  if (!Array.isArray(value)) return [];
  const pages = value.filter(
    (page): page is number => typeof page === "number" && Number.isInteger(page) && page >= 1,
  );
  return [...new Set(pages)].sort((a, b) => a - b);
}

function joinWithAnd(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** What to tell the reader, or null when every cited page was read. */
export function describeUnsupportedPages(pages: number[]): string | null {
  if (pages.length === 0) return null;
  const one = pages.length === 1;
  const cited = one ? `page ${pages[0]}` : `pages ${joinWithAnd(pages.map(String))}`;
  const where = one ? "that page" : "those pages";
  return (
    `This answer cites ${cited}, but none of the passages it read came from ${where}. ` +
    "Check that point in the paper before relying on it."
  );
}
