import { createFileRoute } from "@tanstack/react-router";
import { AppShell, LIBRARY_SEARCH_INPUT_ID } from "@/components/app-shell";
import {
  Bookmark,
  FileText,
  Search as SearchIcon,
  Loader2,
} from "lucide-react";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { useDebouncedValue } from "@/hooks/use-debounced-value";
import { RateLimitError, searchPapers } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { usePaperLabels } from "@/lib/paper-labels";
import { queryKeys } from "@/lib/query-keys";
import { useRequireAuth } from "@/lib/require-auth";

// Every /search call embeds the query with Voyage, which is rate-limited, so
// the request waits for typing to pause instead of firing on each keystroke.
const SEARCH_DEBOUNCE_MS = 450;

export const Route = createFileRoute("/search")({
  head: () => ({
    meta: [{ title: "Library · ResearchMind" }],
  }),
  component: SearchPage,
});

function SearchPage() {
  // Signed-out visitors are sent to the public landing page.
  useRequireAuth();

  const [query, setQuery] = useState("");
  const debouncedQuery = useDebouncedValue(query, SEARCH_DEBOUNCE_MS);
  const isDebouncing = query !== debouncedQuery;
  const { user } = useAuth();
  const userId = user?.id;
  // Results name papers by file name; show the real title when known.
  const labelFor = usePaperLabels();

  const {
    data = [],
    isLoading: isSearching,
    error: searchError,
  } = useQuery({
    // Keyed by the query it answers: a late response for an older query lands
    // under that query's key and cannot replace the newer query's results.
    queryKey: queryKeys.search(userId, debouncedQuery),
    // React Query aborts this signal once the key has been superseded.
    queryFn: ({ signal }) => searchPapers(debouncedQuery, signal),
    enabled: !!userId && debouncedQuery.length > 2,
    // Retrying a rate limit only spends more of the same quota.
    retry: (failureCount, error) => !(error instanceof RateLimitError) && failureCount < 3,
  });

  // Until typing settles, the query still holds the previous search's outcome,
  // so show the loading state instead — as every keystroke did before.
  const results = isDebouncing ? [] : data;
  const error = isDebouncing ? null : searchError;
  const isLoading = isSearching || (isDebouncing && query.length > 2);

  return (
    <AppShell
      title="Research Library"
      subtitle="Semantic search across indexed research papers"
    >
      {/* Search Bar */}

      <div className="rounded-2xl border border-border bg-surface p-2 shadow-[0_20px_60px_-30px_rgba(15,23,42,0.18)]">
        <div className="flex items-center gap-3 px-3">
          <SearchIcon className="h-4 w-4 text-muted-foreground" />

          <input
            id={LIBRARY_SEARCH_INPUT_ID}
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="flex-1 bg-transparent py-3 text-[15px] outline-none placeholder:text-muted-foreground"
            placeholder="Search papers, methods, datasets, algorithms..."
          />
        </div>
      </div>

      {/* Search Info */}

      <div className="mt-6 flex items-center justify-between">
        <div className="text-xs text-muted-foreground">
          {query
            ? `Searching for "${query}"`
            : "Enter a search query"}
        </div>

        {query.length > 2 && (
          <div className="font-mono text-xs text-muted-foreground">
            {results.length} result(s)
          </div>
        )}
      </div>

      {/* Loading */}

      {isLoading && (
        <div className="mt-10 flex items-center justify-center">
          <Loader2 className="h-6 w-6 animate-spin text-primary" />
        </div>
      )}

      {/* Error */}

      {error && (
        <div className="mt-8 rounded-xl border border-red-500/20 bg-red-500/5 p-4 text-sm text-red-400">
          {error instanceof RateLimitError
            ? "Search is busy right now. Please wait a moment and try again."
            : "Failed to search papers."}
        </div>
      )}

      {/* Results */}

      <div className="mt-6 space-y-3">
        {results.map((paper: any) => (
          <article
            key={`${paper.paper}-${paper.page}`}
            className="group grid grid-cols-[1fr_auto] gap-6 rounded-xl border border-border bg-surface p-6 transition-colors hover:border-primary/40"
          >
            <div>
              <div className="flex items-center gap-3 text-[10px] font-mono uppercase tracking-wider text-muted-foreground">
                <span>{paper.source}</span>
                <span>·</span>
                <span>Page {paper.page}</span>
              </div>

              <h3 className="mt-2 text-[17px] font-medium leading-snug tracking-tight">
                {labelFor(paper.paper)}
              </h3>

              {paper.authors && (
                <div className="mt-1 text-[13px] text-muted-foreground">
                  {paper.authors}
                </div>
              )}

              <p className="mt-3 max-w-3xl text-[13.5px] leading-relaxed text-foreground/80">
                {paper.abstract ||
                  paper.text ||
                  "No abstract available"}
              </p>

              {paper.keywords && (
                <div className="mt-4 flex flex-wrap gap-1.5">
                  {paper.keywords
                    .split(",")
                    .slice(0, 8)
                    .map((keyword: string) => (
                      <span
                        key={keyword}
                        className="rounded-full bg-muted px-2.5 py-0.5 text-[11px] text-muted-foreground"
                      >
                        {keyword.trim()}
                      </span>
                    ))}
                </div>
              )}
            </div>

            <div className="flex flex-col items-end gap-2">
              <button className="grid h-8 w-8 place-items-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground">
                <Bookmark className="h-4 w-4" />
              </button>

              <button className="grid h-8 w-8 place-items-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground">
                <FileText className="h-4 w-4" />
              </button>
            </div>
          </article>
        ))}
      </div>

      {/* Empty State */}

      {!isLoading &&
        !error &&
        query.length > 2 &&
        results.length === 0 && (
          <div className="mt-12 text-center text-muted-foreground">
            No papers found.
          </div>
        )}
    </AppShell>
  );
}