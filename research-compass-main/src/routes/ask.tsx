import { createFileRoute } from "@tanstack/react-router";
import { AppShell } from "@/components/app-shell";
import { AlertCircle, ArrowUp, FileText, Loader2, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import {
  streamAskQuestion,
  partitionCitations,
  AuthenticationRequiredError,
  type AskStreamEvent,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { loadLastAnswer, saveLastAnswer } from "@/lib/last-answer";
import { usePaperLabels } from "@/lib/paper-labels";
import { groupByPage, readUnsupportedPages } from "@/lib/citation-check";
import { UnsupportedPagesNotice } from "@/components/unsupported-pages-notice";
import { useRequireAuth } from "@/lib/require-auth";

export const Route = createFileRoute("/ask")({
  head: () => ({ meta: [{ title: "Ask AI · ResearchMind" }] }),
  component: AskPage,
});

interface Citation {
  paper: string;
  source: string;
  page: number | string;
  paper_id?: string;
  cited?: boolean;
}

type Stage = "idle" | "searching" | "reranking" | "generating" | "done" | "error";

function AskPage() {
  // Signed-out visitors are sent to the public landing page.
  useRequireAuth();

  const { session, user, isLoading: authLoading, signInWithGoogle } = useAuth();
  const userId = user?.id ?? "";
  // Sources name papers by file name; show the real title when known.
  const labelFor = usePaperLabels();
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [citations, setCitations] = useState<Citation[]>([]);
  // Pages the answer cites that none of its passages came from.
  const [unsupportedPages, setUnsupportedPages] = useState<number[]>([]);
  const [stage, setStage] = useState<Stage>("idle");
  const [statusText, setStatusText] = useState("");
  const [error, setError] = useState("");
  const [needsSignIn, setNeedsSignIn] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  // A refresh would otherwise lose the answer: show this user's last
  // complete answer in this tab, with its sources, until they ask again.
  // Runs once the user is known; never over an answer already on screen.
  const restoredForRef = useRef("");
  useEffect(() => {
    if (!userId || restoredForRef.current === userId) return;
    restoredForRef.current = userId;
    const last = loadLastAnswer(userId);
    if (!last) return;
    setQuestion((q) => q || last.question);
    setAnswer((a) => a || last.answer);
    setCitations((c) => (c.length ? c : last.citations));
    setUnsupportedPages((p) => (p.length ? p : (last.unsupportedPages ?? [])));
    setStage((s) => (s === "idle" ? "done" : s));
  }, [userId]);

  const stageLabel: Record<Stage, string> = {
    idle: "",
    searching: "Searching papers…",
    reranking: "Reranking results…",
    generating: "Generating answer…",
    done: "",
    error: "",
  };

  const askAI = async () => {
    if (!question.trim()) return;
    const asked = question;
    let received = "";

    // Reset state
    setAnswer("");
    setCitations([]);
    setUnsupportedPages([]);
    setError("");
    setNeedsSignIn(false);
    setStage("searching");

    // Cancel any in-flight stream before starting a new one — this is the
    // fetch()-based reader's equivalent of the previous
    // `esRef.current?.close()` on the raw EventSource.
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const handleEvent = (msg: AskStreamEvent) => {
      if (msg.type === "status") {
        setStatusText(msg.text ?? "");
        if (msg.text?.includes("Searching")) setStage("searching");
        else if (msg.text?.includes("Reranking")) setStage("reranking");
        else if (msg.text?.includes("Generating")) setStage("generating");
      } else if (msg.type === "token") {
        received += msg.text ?? "";
        setAnswer((prev) => prev + (msg.text ?? ""));
      } else if (msg.type === "done") {
        const done = (msg.citations as Citation[]) ?? [];
        const unsupported = readUnsupportedPages(msg.unsupported_pages);
        setCitations(done);
        setUnsupportedPages(unsupported);
        setStage("done");
        // Only a complete answer is kept, together with its sources. A
        // stream that ends in an error frame never reaches this branch.
        if (!controller.signal.aborted) {
          saveLastAnswer(userId, {
            question: asked,
            answer: received,
            citations: done,
            unsupportedPages: unsupported,
          });
        }
      } else if (msg.type === "error") {
        setError(msg.text ?? "Something went wrong.");
        setStage("error");
      }
    };

    try {
      // Authorization is sent as a normal fetch() header here — never a
      // query-string token — which is exactly why this replaced the
      // previous raw EventSource (which cannot set custom headers at all).
      await streamAskQuestion(question, handleEvent, controller.signal);
    } catch (err) {
      if (controller.signal.aborted) return; // superseded by a newer question
      if (err instanceof AuthenticationRequiredError) {
        setNeedsSignIn(true);
        setError(err.message);
      } else {
        setError(
          err instanceof Error ? err.message : "Connection to backend lost. Is the server running?",
        );
      }
      setStage("error");
    }
  };

  const isStreaming = stage === "searching" || stage === "reranking" || stage === "generating";
  const { cited: citedSources, alsoRetrieved } = partitionCitations(citations);
  // Passages from one page are shown as one entry that counts them.
  const citedGroups = groupByPage(citedSources);
  const alsoRetrievedGroups = groupByPage(alsoRetrieved);
  const passageCount = (passages: number) => (passages > 1 ? ` · ${passages} passages` : "");

  return (
    <AppShell title="Ask AI" subtitle="Grounded answers from your indexed research papers">
      <div className="mx-auto max-w-3xl space-y-6">
        {!authLoading && !session && (
          <div className="flex items-center justify-between gap-3 rounded-xl border border-border bg-surface px-4 py-3 text-sm text-muted-foreground">
            <span>Sign in to ask questions about your papers.</span>
            <Button size="sm" onClick={() => signInWithGoogle()}>
              Sign in with Google
            </Button>
          </div>
        )}

        {/* Input box */}
        <div className="rounded-xl border border-border bg-surface p-4">
          <textarea
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) askAI();
            }}
            placeholder="Ask a question about your indexed papers…"
            className="w-full resize-none bg-transparent text-[15px] outline-none min-h-[100px] placeholder:text-muted-foreground"
          />
          <div className="mt-3 flex items-center justify-between">
            <span className="text-xs text-muted-foreground">Ctrl+Enter to ask</span>
            <Button onClick={askAI} disabled={isStreaming || !question.trim() || !session}>
              {isStreaming ? (
                <>
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />{" "}
                  {stage === "generating"
                    ? "Generating…"
                    : stage === "reranking"
                      ? "Reranking…"
                      : "Searching…"}
                </>
              ) : (
                <>
                  <ArrowUp className="mr-2 h-4 w-4" /> Ask
                </>
              )}
            </Button>
          </div>
        </div>

        {/* Status bar during stream */}
        {isStreaming && (
          <div className="flex items-center gap-3 rounded-xl border border-border bg-surface px-4 py-3 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin shrink-0" />
            {statusText || stageLabel[stage]}
          </div>
        )}

        {/* Streaming answer */}
        {answer && (
          <div className="space-y-4">
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Sparkles className="h-4 w-4" />
              ResearchMind Answer
              {isStreaming && (
                <span className="inline-block h-4 w-0.5 animate-pulse bg-primary ml-0.5" />
              )}
            </div>
            <div className="rounded-xl border border-border bg-surface p-6">
              {/* The model answers in Markdown (headings, lists, bold).
                  Rendered the same way as the paper page's Ask panel. */}
              <div
                className="prose prose-sm max-w-none text-foreground/90
                  prose-headings:font-semibold prose-headings:tracking-tight prose-headings:text-foreground
                  prose-p:leading-[1.7] prose-p:text-[14px]
                  prose-li:text-[14px] prose-li:leading-[1.7]
                  prose-strong:text-foreground prose-strong:font-semibold"
              >
                <ReactMarkdown>{answer}</ReactMarkdown>
              </div>
            </div>
            {/* Pages the answer cites but never read. A bare page number
                can name any paper here, so there is no "open" button. */}
            {stage === "done" && <UnsupportedPagesNotice pages={unsupportedPages} />}
          </div>
        )}

        {/* Error — beneath the answer: when the stream fails partway, the
            text that already arrived stays visible above the error. */}
        {error && (
          <div className="flex items-center gap-3 rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm text-destructive">
            <AlertCircle className="h-4 w-4 shrink-0" />
            <span className="flex-1">{error}</span>
            {needsSignIn && (
              <Button size="sm" variant="outline" onClick={() => signInWithGoogle()}>
                Sign in
              </Button>
            )}
          </div>
        )}

        {/* Evidence — shown after done. Split on the backend's `cited`
            flag: passages the answer actually cited vs. passages that were
            retrieved and supplied to the model but went unused. Both are
            disclosed; only the labelling distinguishes them. */}
        {stage === "done" && citedSources.length > 0 && (
          <div className="space-y-3">
            <div className="text-[10px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
              Sources
            </div>
            {citedGroups.map(({ citation: c, passages }, i) => (
              <div
                key={i}
                className="flex items-start gap-3 rounded-xl border border-border bg-surface p-4"
              >
                <FileText className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
                <div>
                  <div className="text-sm font-medium leading-snug">{labelFor(c.paper)}</div>
                  <div className="mt-0.5 text-xs text-muted-foreground">
                    Page {c.page}
                    {passageCount(passages)}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}

        {stage === "done" && alsoRetrieved.length > 0 && (
          <div className="space-y-3 opacity-60">
            <div className="text-[10px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
              Also retrieved · not cited in this answer
            </div>
            {alsoRetrievedGroups.map(({ citation: c, passages }, i) => (
              <div
                key={i}
                className="flex items-start gap-3 rounded-xl border border-dashed border-border bg-surface p-4"
              >
                <FileText className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
                <div>
                  <div className="text-sm font-medium leading-snug">{labelFor(c.paper)}</div>
                  <div className="mt-0.5 text-xs text-muted-foreground">
                    Page {c.page}
                    {passageCount(passages)}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </AppShell>
  );
}
