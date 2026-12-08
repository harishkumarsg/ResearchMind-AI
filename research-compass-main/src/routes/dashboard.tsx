import { createFileRoute, Link } from "@tanstack/react-router";
import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import {
  ArrowUpRight,
  BookOpen,
  FileText,
  Layers,
  Loader2,
  MessageSquare,
  Plus,
  TriangleAlert,
  Upload,
} from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { getDashboardStats, getPapersDetailed } from "@/lib/api";
import type { PaperDetail } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { queryKeys } from "@/lib/query-keys";
import { useRequireAuth } from "@/lib/require-auth";

export const Route = createFileRoute("/dashboard")({
  head: () => ({ meta: [{ title: "Workspace · ResearchMind" }] }),
  component: Dashboard,
});

function Dashboard() {
  // Signed-out visitors are sent to the public landing page.
  useRequireAuth();

  const { user } = useAuth();
  const userId = user?.id;

  const { data: stats, isLoading } = useQuery({
    queryKey: queryKeys.stats(userId),
    queryFn: getDashboardStats,
    refetchInterval: 30_000,
    enabled: !!userId,
  });

  // Same key, function and staleTime as the sidebar (AppShell), so React
  // Query serves both from one cache entry: no extra /papers request.
  // It feeds the "Needs attention" card and, because /stats names recent
  // papers by title only and two papers can share a title, the recent
  // cards' ids (their keys).
  const { data: library = [] } = useQuery({
    queryKey: queryKeys.papersDetailed(userId),
    queryFn: getPapersDetailed,
    staleTime: 30_000,
    enabled: !!userId,
  });

  // Shown only when something needs the user. While loading, on error,
  // or with nothing failed, the card is absent and the grid has two
  // columns: no placeholder value is ever displayed.
  const failedCount = library.filter((p) => p.status === "failed").length;
  const showNeedsAttention = failedCount > 0;

  const recentPapers = withPaperIds(stats?.recent_papers ?? [], library);

  return (
    <AppShell
      title="Workspace"
      subtitle="Your research library"
      actions={
        <>
          <Button variant="ghost" size="sm" asChild>
            <Link to="/upload">
              <Upload className="mr-1.5 h-3.5 w-3.5" /> Upload
            </Link>
          </Button>
          <Button size="sm" asChild>
            <Link to="/reports">
              <Plus className="mr-1.5 h-3.5 w-3.5" /> New review
            </Link>
          </Button>
        </>
      }
    >
      <div>
        <h1 className="mt-1 text-balance text-4xl font-medium tracking-tight md:text-5xl">
          ResearchMind AI
        </h1>
        <p className="mt-2 text-sm text-muted-foreground">
          AI-powered academic research workspace
        </p>
      </div>

      {/* Stats */}
      <section className="mt-10">
        <div
          data-testid="dashboard-stats"
          className={`grid grid-cols-2 gap-4 ${showNeedsAttention ? "md:grid-cols-3" : ""}`}
        >
          <StatCard
            icon={<FileText className="h-4 w-4 text-muted-foreground" />}
            label="Papers indexed"
            value={isLoading ? null : (stats?.total_papers ?? 0)}
          />
          <StatCard
            icon={<Layers className="h-4 w-4 text-muted-foreground" />}
            label="Vector chunks"
            value={isLoading ? null : (stats?.total_chunks ?? 0)}
          />
          {showNeedsAttention && <NeedsAttentionCard count={failedCount} />}
        </div>
      </section>

      {/* Recent Papers */}
      <section className="mt-14">
        <SectionHeader title="Recent uploads" link="/upload" />

        {isLoading && (
          <div className="mt-5 flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading…
          </div>
        )}

        {!isLoading && stats && stats.recent_papers.length > 0 && (
          <div className="mt-5 grid gap-4 md:grid-cols-3">
            {recentPapers.map(({ key, label }) => (
              <div
                key={key}
                className="rounded-xl border border-border bg-surface p-5"
              >
                <FileText className="h-4 w-4 text-muted-foreground" />
                <div className="mt-4 break-words text-[14px] font-medium leading-snug tracking-tight">
                  {label}
                </div>
              </div>
            ))}
          </div>
        )}

        {!isLoading && stats && stats.recent_papers.length === 0 && (
          <div className="mt-5 rounded-xl border border-dashed border-border p-8 text-center text-sm text-muted-foreground">
            No papers uploaded yet.{" "}
            <Link
              to="/upload"
              className="text-primary underline-offset-2 hover:underline"
            >
              Upload your first paper
            </Link>
          </div>
        )}
      </section>

      <section className="mt-14 grid gap-10 lg:grid-cols-2">
        <div>
          <SectionHeader title="Ask AI" link="/ask" />
          <div className="mt-4 rounded-xl border border-border bg-surface p-5">
            <MessageSquare className="h-4 w-4 text-muted-foreground" />
            <p className="mt-3 text-sm text-muted-foreground">
              Ask grounded questions about your indexed papers with citations.
            </p>
            <Button className="mt-4" size="sm" asChild>
              <Link to="/ask">
                Open Ask AI{" "}
                <ArrowUpRight className="ml-1.5 h-3.5 w-3.5" />
              </Link>
            </Button>
          </div>
        </div>
        <div>
          <SectionHeader title="Search library" link="/search" />
          <div className="mt-4 rounded-xl border border-border bg-surface p-5">
            <BookOpen className="h-4 w-4 text-muted-foreground" />
            <p className="mt-3 text-sm text-muted-foreground">
              Semantic search across all indexed papers and chunks.
            </p>
            <Button className="mt-4" size="sm" variant="outline" asChild>
              <Link to="/search">
                Open Search{" "}
                <ArrowUpRight className="ml-1.5 h-3.5 w-3.5" />
              </Link>
            </Button>
          </div>
        </div>
      </section>
    </AppShell>
  );
}

/**
 * Each recent title, with a paper id to key its card by and the name to
 * show for it (the paper's real title when one was found). /stats lists
 * titles only, so a title takes its indexed papers' ids, in id order, one
 * per occurrence. A title the library list does not account for yet keeps
 * a positional key, which is still unique.
 */
function withPaperIds(titles: string[], library: PaperDetail[]) {
  const idsByTitle = new Map<string, string[]>();
  for (const paper of library) {
    if (paper.status !== "indexed") continue;
    idsByTitle.set(paper.title, [...(idsByTitle.get(paper.title) ?? []), paper.paper_id]);
  }
  idsByTitle.forEach((ids) => ids.sort());

  const titleById = new Map<string, string>();
  for (const paper of library) {
    const found = paper.display_title?.trim();
    if (found) titleById.set(paper.paper_id, found);
  }

  const seen = new Map<string, number>();
  return titles.map((name) => {
    const nth = seen.get(name) ?? 0;
    seen.set(name, nth + 1);
    const id = idsByTitle.get(name)?.[nth];
    // The real title when the PDF gave one; the file name otherwise.
    const label = (id && titleById.get(id)) || name;
    return { name, label, key: id ?? `${name}#${nth}` };
  });
}

function StatCard({
  icon,
  label,
  value,
}: {
  icon: React.ReactNode;
  label: string;
  value: number | null;
}) {
  return (
    <div className="rounded-xl border border-border bg-surface p-5">
      {icon}
      <div className="mt-3 text-[10px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
        {label}
      </div>
      <div className="mt-1 text-3xl font-semibold tracking-tight">
        {value === null ? (
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        ) : (
          value.toLocaleString()
        )}
      </div>
    </div>
  );
}

/**
 * Failed uploads or indexing runs. Uploading the same file again retries
 * it: the backend reuses the failed paper's row. The sidebar lists which
 * papers failed, with their status.
 */
function NeedsAttentionCard({ count }: { count: number }) {
  return (
    <Link
      to="/upload"
      className="block rounded-xl border border-destructive/40 bg-surface p-5 transition-colors hover:border-destructive"
    >
      <TriangleAlert className="h-4 w-4 text-destructive" aria-hidden="true" />
      <div className="mt-3 text-[10px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
        Needs attention
      </div>
      <div className="mt-1 text-3xl font-semibold tracking-tight">{count.toLocaleString()}</div>
      <div className="mt-1 text-xs text-muted-foreground">
        {count === 1
          ? "paper failed. Upload it again to retry."
          : "papers failed. Upload them again to retry."}
      </div>
    </Link>
  );
}

function SectionHeader({
  title,
  link,
}: {
  title: string;
  link: string;
}) {
  return (
    <div className="flex items-center justify-between">
      <h2 className="text-[11px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
        {title}
      </h2>
      <Link
        to={link}
        className="text-xs text-muted-foreground hover:text-foreground"
      >
        View all →
      </Link>
    </div>
  );
}

