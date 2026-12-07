import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { AppShell } from "@/components/app-shell";
import {
  AlertCircle,
  BookOpen,
  FileText,
  GitCompare,
  Loader2,
  MessageSquare,
  RefreshCw,
  Sparkles,
  Tag,
  Trash2,
  User,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import ReactMarkdown from "react-markdown";
import { PaperViewer } from "@/components/paper-viewer";
import { PaperAskPanel } from "@/components/paper-ask-panel";
import { PaperIntelligencePanel } from "@/components/paper-intelligence-panel";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getPaperDetails,
  fileLabel,
  getPapersDetailed,
  summarizePaper,
  deletePaper,
  reindexPaper,
  retryUnlessRateLimited,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { queryKeys } from "@/lib/query-keys";
import { useRequireAuth } from "@/lib/require-auth";
import { useState } from "react";
import type { ReactNode } from "react";

export const Route = createFileRoute("/paper/$paperName")({
  /**
   * Optional `?page=N`, so another view can deep-link to a specific page
   * of this paper — the comparison matrix sends a reader here from an
   * evidence reference. Optional on purpose: every existing link to this
   * route omits it and must keep working. Anything that is not a whole
   * number of at least 1 is dropped rather than coerced, so a junk value
   * lands on page 1 instead of somewhere arbitrary.
   */
  validateSearch: (search: Record<string, unknown>): { page?: number } => {
    const raw = Number(search.page);
    return Number.isFinite(raw) && raw >= 1 ? { page: Math.floor(raw) } : {};
  },
  head: ({ params }) => ({
    meta: [{ title: `${fileLabel(params.paperName)} · ResearchMind` }],
  }),
  component: PaperDetailsPage,
});

/**
 * The route component. It does one thing: give each paper its own
 * workspace instance.
 *
 * WHY THE KEY IS NOT OPTIONAL
 * ---------------------------
 * A link from one paper to another does not remount this route. The
 * router identifies a route's element by its route id, and re-renders
 * the same component with new params — it would remount only if a
 * `remountDeps` option were configured, and none is. Left alone, every
 * piece of state the workspace holds would therefore outlive the paper
 * it was produced for: the previous paper's AI summary shown under this
 * one, the viewer opened at the previous paper's page, its errors, its
 * Ask answer, its open evidence inspector.
 *
 * Each of those is a claim about ONE paper, and none of it is true of
 * the next. Keying on the paper name makes that structural rather than
 * something each `useState` has to remember: a different paper is a
 * different workspace, starting from nothing, and a result that arrives
 * late for the paper the reader has left has no component to land in.
 *
 * Keyed on the paper name ONLY. `?page=N` is not part of the key — the
 * same paper at a different page is still the same paper, and starting
 * over would throw away work the reader asked for.
 *
 * Nothing cached is discarded by this: the paper's details, analysis and
 * source passages live in the query cache, above this component.
 */
function PaperDetailsPage() {
  const { paperName } = Route.useParams();

  return <PaperWorkspace key={paperName} paperName={paperName} />;
}

function PaperWorkspace({ paperName }: { paperName: string }) {
  // Signed-out visitors are sent to the public landing page.
  useRequireAuth();

  const navigate = useNavigate();
  const qc = useQueryClient();
  const { user } = useAuth();
  const userId = user?.id;

  // The workspace's current page. Lifted here so a citation in the AI
  // panel can drive the viewer, and seeded from ?page=N so a deep link
  // from the comparison matrix opens on the cited page.
  const { page: requestedPage } = Route.useSearch();
  const [page, setPage] = useState(requestedPage ?? 1);

  const [summary, setSummary] = useState("");
  const [summarizing, setSummarizing] = useState(false);
  const [summaryError, setSummaryError] = useState("");
  const [deleteError, setDeleteError] = useState("");
  const [reindexing, setReindexing] = useState(false);
  const [reindexError, setReindexError] = useState("");
  const [reindexNotice, setReindexNotice] = useState("");

  const {
    data: details,
    isLoading,
    error,
  } = useQuery({
    queryKey: queryKeys.paperDetails(userId, paperName),
    queryFn: () => getPaperDetails(paperName),
    enabled: !!userId,
    // An indexed paper's details do not change while it exists, and every
    // delete path removes or invalidates this entry itself. With React
    // Query's defaults (staleTime 0) the page refetched on every mount
    // and every return to the browser tab, which is how one visit made
    // several /paper-details requests.
    staleTime: 5 * 60 * 1000,
    refetchOnWindowFocus: false,
    // Not retried when throttled, nor when the paper is not found or its
    // title is ambiguous: asking again gets the same answer.
    retry: retryUnlessRateLimited,
  });

  // Which paper Delete removes is taken from the library list (the
  // database rows), never from `details`, which are looked up by title.
  // Delete is offered only when the title names exactly one paper. Same key and
  // options as the sidebar's query, so this is normally a cache hit.
  const { data: libraryPapers } = useQuery({
    queryKey: queryKeys.papersDetailed(userId),
    queryFn: getPapersDetailed,
    staleTime: 30_000,
    enabled: !!userId,
  });
  const papersWithThisTitle = (libraryPapers ?? []).filter((p) => p.title === paperName);
  const deleteTargetId = papersWithThisTitle.length === 1 ? papersWithThisTitle[0].paper_id : null;
  const titleIsShared = papersWithThisTitle.length > 1;

  // The title read from the PDF when this file name names exactly one
  // paper and one was found; otherwise the file name, as before. The
  // file name stays visible underneath, since it is what routes use.
  const foundTitle =
    papersWithThisTitle.length === 1 ? papersWithThisTitle[0].display_title?.trim() : "";
  const displayName = foundTitle || fileLabel(paperName);
  // Re-index names the paper the same way Delete does: by the library's id,
  // only when the title names exactly one paper, and only one at rest.
  const reindexTarget =
    papersWithThisTitle.length === 1 &&
    (papersWithThisTitle[0].status === "indexed" || papersWithThisTitle[0].status === "failed")
      ? papersWithThisTitle[0].paper_id
      : null;

  const handleSummarize = async () => {
    setSummarizing(true);
    setSummaryError("");
    setSummary("");
    try {
      const result = await summarizePaper(paperName);
      setSummary(result.summary);
    } catch (err: unknown) {
      setSummaryError(
        err instanceof Error ? err.message : "Summarization failed."
      );
    } finally {
      setSummarizing(false);
    }
  };

  const handleDelete = async () => {
    if (!deleteTargetId) return;
    if (
      !confirm(
        `Delete "${displayName}"?\n\nThis will permanently remove the PDF and all indexed vectors. This cannot be undone.`
      )
    )
      return;
    setDeleteError("");
    try {
      await deletePaper(deleteTargetId);
      qc.invalidateQueries({ queryKey: queryKeys.papers(userId) });
      // The id above came from this list; refresh it so a deleted paper
      // can never be offered again.
      qc.invalidateQueries({ queryKey: queryKeys.papersDetailed(userId) });
      qc.invalidateQueries({ queryKey: queryKeys.stats(userId) });
      // Search has its own namespace now, so invalidate it explicitly —
      // the ["papers"] prefix no longer sweeps it up.
      qc.invalidateQueries({ queryKey: queryKeys.searchAll() });
      // The paper is gone, so nothing cached about it may be shown again:
      // Back, or any link to this title, would otherwise render the deleted
      // paper from the cache — and keep rendering it beside the "not found"
      // error, since a failed refetch keeps the previous data. Exact: no
      // other paper's details, and no other user's, are touched.
      qc.removeQueries({ queryKey: queryKeys.paperDetails(userId, paperName), exact: true });
      navigate({ to: "/dashboard" });
    } catch (err: unknown) {
      setDeleteError(err instanceof Error ? err.message : "Delete failed.");
      // Its status is read again: a removal that failed partway leaves it
      // "deleting" on the server, and the sidebar must not still show it ready.
      qc.invalidateQueries({ queryKey: queryKeys.papersDetailed(userId) });
    }
  };

  const handleReindex = async () => {
    if (!reindexTarget || reindexing) return;
    if (
      !confirm(
        `Re-index "${displayName}"?\n\nThe PDF is read again and its passages, authors and keywords are replaced. This uses one of today's indexing runs and can take a minute.`,
      )
    )
      return;
    setReindexing(true);
    setReindexError("");
    setReindexNotice("");
    try {
      const result = await reindexPaper(reindexTarget);
      setReindexNotice(`Re-indexed: ${result.points} passages.`);
      // Everything read from the old index is read again: this paper's
      // details (authors, keywords, passages), its analysis and evidence
      // (now marked as made before the re-index), and search results.
      qc.invalidateQueries({ queryKey: queryKeys.paperDetails(userId, paperName), exact: true });
      qc.invalidateQueries({ queryKey: queryKeys.paperIntelligence(userId, reindexTarget) });
      qc.invalidateQueries({ queryKey: queryKeys.paperEvidence(userId, reindexTarget) });
      qc.invalidateQueries({ queryKey: queryKeys.searchAll() });
    } catch (err: unknown) {
      setReindexError(err instanceof Error ? err.message : "Re-indexing failed.");
    } finally {
      setReindexing(false);
      // Its status is read again either way: a re-index that failed partway
      // leaves it "failed", and the sidebar must show that.
      qc.invalidateQueries({ queryKey: queryKeys.papersDetailed(userId) });
      qc.invalidateQueries({ queryKey: queryKeys.papers(userId) });
      qc.invalidateQueries({ queryKey: queryKeys.stats(userId) });
    }
  };

  return (
    <AppShell
      title={displayName}
      subtitle={foundTitle ? fileLabel(paperName) : "Paper details"}
      currentPaper={paperName}
      actions={
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" asChild>
            <Link to="/compare">
              <GitCompare className="mr-1.5 h-3.5 w-3.5" />
              Compare
            </Link>
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={handleReindex}
            disabled={!reindexTarget || reindexing}
            title="Read the PDF again and rebuild this paper's index"
          >
            {reindexing ? (
              <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            )}
            {reindexing ? "Re-indexing…" : "Re-index"}
          </Button>
          <Button variant="destructive" size="sm" onClick={handleDelete} disabled={!deleteTargetId}>
            <Trash2 className="mr-1.5 h-3.5 w-3.5" />
            Delete
          </Button>
        </div>
      }
    >
      {titleIsShared && (
        <div className="mb-6 flex items-center gap-3 rounded-xl border border-border bg-muted/40 px-4 py-3 text-sm text-muted-foreground">
          <AlertCircle className="h-4 w-4 shrink-0" />
          More than one paper in your library is named “{displayName}”, so this page can’t tell
          which one to delete. Use the delete button next to the one you mean in the library list.
        </div>
      )}

      {deleteError && (
        <div className="mb-6 flex items-center gap-3 rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm text-destructive">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {deleteError}
        </div>
      )}

      {reindexError && (
        <div
          role="alert"
          className="mb-6 flex items-center gap-3 rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm text-destructive"
        >
          <AlertCircle className="h-4 w-4 shrink-0" />
          {reindexError}
        </div>
      )}

      {reindexNotice && (
        <div
          role="status"
          className="mb-6 flex items-center gap-3 rounded-xl border border-border bg-muted/40 px-4 py-3 text-sm text-muted-foreground"
        >
          <RefreshCw className="h-4 w-4 shrink-0" />
          {reindexNotice}
        </div>
      )}

      {isLoading && (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading paper details…
        </div>
      )}

      {error && (
        <div className="flex items-center gap-3 rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm text-destructive">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {(error as Error).message}
        </div>
      )}

      {details && details.paper_id && (
        <section aria-label="Paper workspace" className="mb-10">
          <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(320px,420px)]">
            {/* Viewer — full width on narrow screens, side-by-side on wide */}
            <div className="min-w-0 lg:h-[min(78vh,900px)]">
              <PaperViewer
                paperId={details.paper_id}
                page={page}
                onPageChange={setPage}
              />
            </div>

            {/* AI panel — Intelligence and Ask share the column beside
                the viewer. Tabs rather than stacking: both want the full
                height, and both drive the same viewer page state. */}
            <div className="flex min-w-0 flex-col lg:h-[min(78vh,900px)]">
              <Tabs defaultValue="intelligence" className="flex min-h-0 flex-1 flex-col">
                <TabsList className="w-full">
                  <TabsTrigger value="intelligence" className="flex-1">
                    Intelligence
                  </TabsTrigger>
                  <TabsTrigger value="ask" className="flex-1">
                    Ask
                  </TabsTrigger>
                </TabsList>

                <TabsContent
                  value="intelligence"
                  className="mt-3 min-h-0 flex-1 lg:overflow-y-auto"
                >
                  <PaperIntelligencePanel
                    paperId={details.paper_id}
                    onEvidenceClick={setPage}
                  />
                </TabsContent>

                <TabsContent value="ask" className="mt-3 min-h-0 flex-1 lg:overflow-y-auto">
                  <PaperAskPanel
                    paperId={details.paper_id}
                    onCitationClick={setPage}
                    paperName={displayName}
                  />
                </TabsContent>
              </Tabs>
            </div>
          </div>
        </section>
      )}

      {details && (
        <div className="grid gap-8 lg:grid-cols-[1fr_260px]">
          {/* Main */}
          <div className="space-y-6">
            {/* Stat chips */}
            <div className="flex flex-wrap gap-3">
              <Chip label="chunks" value={String(details.total_chunks)} />
              {details.source && (
                <Chip label="file" value={details.source} />
              )}
            </div>

            {details.authors && (
              <InfoBlock
                icon={<User className="h-3.5 w-3.5" />}
                label="Authors"
              >
                {details.authors}
              </InfoBlock>
            )}

            {details.keywords && (
              <InfoBlock
                icon={<Tag className="h-3.5 w-3.5" />}
                label="Keywords"
              >
                {details.keywords}
              </InfoBlock>
            )}

            {details.abstract && (
              <InfoBlock
                icon={<BookOpen className="h-3.5 w-3.5" />}
                label="Abstract"
              >
                {details.abstract}
              </InfoBlock>
            )}

            {details.preview && (
              <div>
                <div className="mb-2 text-[10px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
                  Text Preview
                </div>
                <div className="rounded-xl border border-border bg-surface p-5 text-[14px] leading-[1.75] text-foreground/80 font-mono">
                  {details.preview}
                </div>
              </div>
            )}

            {/* Summarize section */}
            <div>
              {!summary && !summarizing && (
                <Button onClick={handleSummarize} variant="outline">
                  <Sparkles className="mr-2 h-4 w-4" />
                  Generate AI Summary
                </Button>
              )}

              {summarizing && (
                <div className="flex items-center gap-3 rounded-xl border border-border bg-surface px-4 py-3 text-sm text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin shrink-0" />
                  Generating summary… this may take ~30 seconds on CPU
                </div>
              )}

              {summaryError && (
                <div className="flex items-center gap-3 rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm text-destructive">
                  <AlertCircle className="h-4 w-4 shrink-0" />
                  {summaryError}
                </div>
              )}

              {summary && (
                <div className="rounded-xl border border-border bg-surface p-6">
                  <div className="mb-3 flex items-center gap-2 text-sm text-muted-foreground">
                    <Sparkles className="h-4 w-4" />
                    AI Summary
                  </div>
                  <div className="prose prose-sm max-w-none text-foreground/90
                    prose-headings:font-semibold prose-headings:tracking-tight prose-headings:text-foreground
                    prose-h3:text-lg prose-h4:text-base
                    prose-p:leading-[1.75] prose-p:text-[15px]
                    prose-li:text-[15px] prose-li:leading-[1.75]
                    prose-strong:text-foreground prose-strong:font-semibold
                    prose-ul:my-3 prose-ol:my-3">
                    <ReactMarkdown>{summary}</ReactMarkdown>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Sidebar */}
          <aside className="space-y-4">
            <div className="rounded-xl border border-border bg-surface p-4">
              <div className="mb-3 text-[10px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
                Actions
              </div>
              <div className="space-y-2">
                <Button className="w-full justify-start" size="sm" asChild>
                  <Link to="/ask">
                    <MessageSquare className="mr-2 h-3.5 w-3.5" />
                    Ask AI about papers
                  </Link>
                </Button>
                <Button
                  className="w-full justify-start"
                  size="sm"
                  variant="outline"
                  asChild
                >
                  <Link to="/compare">
                    <GitCompare className="mr-2 h-3.5 w-3.5" />
                    Compare with another
                  </Link>
                </Button>
                <Button
                  className="w-full justify-start"
                  size="sm"
                  variant="outline"
                  asChild
                >
                  <Link to="/reports">
                    <FileText className="mr-2 h-3.5 w-3.5" />
                    Generate review
                  </Link>
                </Button>
              </div>
            </div>
          </aside>
        </div>
      )}
    </AppShell>
  );
}

function Chip({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-full border border-border bg-surface px-3 py-1 text-xs">
      <span className="text-muted-foreground">{label}: </span>
      <span className="font-medium">{value}</span>
    </div>
  );
}

function InfoBlock({
  icon,
  label,
  children,
}: {
  icon: ReactNode;
  label: string;
  children: ReactNode;
}) {
  return (
    <div>
      <div className="mb-2 flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
        {icon}
        {label}
      </div>
      <div className="rounded-xl border border-border bg-surface p-4 text-[14px] leading-[1.75] text-foreground/85">
        {children}
      </div>
    </div>
  );
}
