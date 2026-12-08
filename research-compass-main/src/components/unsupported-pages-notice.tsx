import { TriangleAlert } from "lucide-react";

import { describeUnsupportedPages } from "@/lib/citation-check";

/**
 * Shown under an answer that cites pages it never read (see
 * lib/citation-check.ts). A caution, not an error: the rest of the answer
 * may be sound, and the reader decides.
 *
 * On the paper page every page belongs to the one paper on screen, so each
 * page gets a button that opens it, to check the point there. On the Ask
 * page the answer may span several papers and a bare page number cannot
 * say which, so there is no button.
 */
export function UnsupportedPagesNotice({
  pages,
  onOpenPage,
}: {
  pages: number[];
  onOpenPage?: (page: number) => void;
}) {
  const message = describeUnsupportedPages(pages);
  if (!message) return null;

  return (
    <div
      role="note"
      aria-label="Citation check"
      className="flex items-start gap-2.5 rounded-xl border border-amber-300/70 bg-amber-50 px-3.5 py-3 text-[13px] leading-relaxed text-amber-950 dark:border-amber-400/30 dark:bg-amber-950/30 dark:text-amber-100"
    >
      <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <div className="min-w-0">
        <p>{message}</p>
        {onOpenPage && (
          <div className="mt-2 flex flex-wrap gap-2">
            {pages.map((page) => (
              <button
                key={page}
                type="button"
                onClick={() => onOpenPage(page)}
                className="rounded-md border border-amber-400/60 px-2 py-0.5 text-[12px] font-medium hover:bg-amber-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring dark:hover:bg-amber-900/40"
              >
                Open page {page}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
