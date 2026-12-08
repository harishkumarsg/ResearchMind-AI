/* eslint-disable @typescript-eslint/no-explicit-any -- test mocks are loosely typed by convention */
/**
 * Papers are shown by their real title, not their file name.
 *
 * The file name (`title`) stays the identity: routes, lookups and delete
 * still use it. The title read from the PDF (`display_title`) is only
 * rendered, through paperLabel / labelForFile, and the file name is still
 * one hover away.
 *
 * Papers uploaded before titles were stored are looked up once in the
 * background, and that lookup must never loop.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children, to, title, className }: any) => (
    <a href={to} title={title} className={className}>
      {children}
    </a>
  ),
  useNavigate: () => vi.fn(),
  useRouterState: ({ select }: any) => select({ location: { pathname: "/dashboard" } }),
  createFileRoute: () => (options: any) => ({ options }),
}));

const auth = vi.hoisted(() => ({ userId: "user-1" }));
vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({
    session: { access_token: "t" },
    user: { id: auth.userId },
    isLoading: false,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }),
}));

vi.mock("@/lib/api", async () => ({
  ...(await vi.importActual<any>("@/lib/api")),
  getPapers: vi.fn().mockResolvedValue([]),
  getPapersDetailed: vi.fn(),
  findPaperTitles: vi.fn(),
  deletePaper: vi.fn(),
  searchPapers: vi.fn().mockResolvedValue([]),
}));

import { AppShell } from "@/components/app-shell";
import {
  fileLabel,
  findPaperTitles,
  getPapersDetailed,
  needsTitleLookup,
  paperLabel,
  type PaperDetail,
} from "@/lib/api";
import { labelForFile, MAX_TITLE_LOOKUP_ROUNDS, resetTitleLookups } from "@/lib/paper-labels";

const EIAD: PaperDetail = {
  paper_id: "11111111-1111-4111-8111-111111111111",
  title: "2503.14162v2.pdf",
  display_title: "EIAD: Explainable Industrial Anomaly Detection",
  status: "indexed",
  status_detail: null,
};

const UNTITLED: PaperDetail = {
  paper_id: "22222222-2222-4222-8222-222222222222",
  title: "scanned_notes.pdf",
  display_title: "",
  status: "indexed",
  status_detail: null,
};

const NOT_LOOKED_UP: PaperDetail = {
  paper_id: "33333333-3333-4333-8333-333333333333",
  title: "ETASR_18859.pdf",
  display_title: null,
  status: "indexed",
  status_detail: null,
};

function renderShell(ui?: ReactNode) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <AppShell title="Dashboard">{ui ?? <div>content</div>}</AppShell>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  resetTitleLookups();
  auth.userId = "user-1";
});

describe("paperLabel and labelForFile", () => {
  it("uses the real title when one was found", () => {
    expect(paperLabel(EIAD)).toBe("EIAD: Explainable Industrial Anomaly Detection");
  });

  it("falls back to the file name, shown as before", () => {
    expect(paperLabel(UNTITLED)).toBe("scanned notes.pdf");
    expect(paperLabel(NOT_LOOKED_UP)).toBe("ETASR 18859.pdf");
    expect(paperLabel({ title: "a_b.pdf" })).toBe("a b.pdf");
    expect(fileLabel("a_b.pdf")).toBe("a b.pdf");
  });

  it("maps a file name from an answer or search result to its title", () => {
    expect(labelForFile([EIAD, UNTITLED], "2503.14162v2.pdf")).toBe(
      "EIAD: Explainable Industrial Anomaly Detection",
    );
    expect(labelForFile([EIAD], "unknown_file.pdf")).toBe("unknown file.pdf");
    expect(labelForFile(undefined, "2503.14162v2.pdf")).toBe("2503.14162v2.pdf");
  });

  it("keeps the file name when two same-named PDFs have different titles", () => {
    const twin = {
      ...EIAD,
      paper_id: "44444444-4444-4444-8444-444444444444",
      display_title: "Another Paper",
    };
    expect(labelForFile([EIAD, twin], "2503.14162v2.pdf")).toBe("2503.14162v2.pdf");
  });

  it("only papers at rest that were never looked up need a lookup", () => {
    expect(needsTitleLookup(NOT_LOOKED_UP)).toBe(true);
    expect(needsTitleLookup({ ...NOT_LOOKED_UP, status: "uploaded" })).toBe(true);
    expect(needsTitleLookup(EIAD)).toBe(false);
    expect(needsTitleLookup(UNTITLED)).toBe(false);
    expect(needsTitleLookup({ ...NOT_LOOKED_UP, status: "indexing" })).toBe(false);
    // An API that predates titles sends no field at all: not a lookup.
    const { display_title: _omitted, ...older } = NOT_LOOKED_UP;
    expect(needsTitleLookup(older as PaperDetail)).toBe(false);
  });
});

describe("sidebar names", () => {
  it("shows the real title, with the file name on hover", async () => {
    (getPapersDetailed as any).mockResolvedValue([EIAD]);

    renderShell();

    const entry = await screen.findByText("EIAD: Explainable Industrial Anomaly Detection");
    expect(entry.closest("a")).toHaveAttribute("title", "2503.14162v2.pdf");
    expect(screen.queryByText("2503.14162v2.pdf")).not.toBeInTheDocument();
  });

  it("cuts a long title with an ellipsis instead of widening the sidebar", async () => {
    // jsdom has no layout, so this pins the three classes that make the cut:
    // a flex child must be allowed to shrink (min-w-0) for truncate to work,
    // and the nav must not offer a sideways scrollbar. Seen in production on
    // 8 Dec 2026, once real titles replaced the short file names.
    (getPapersDetailed as any).mockResolvedValue([EIAD]);

    renderShell();

    const label = await screen.findByText("EIAD: Explainable Industrial Anomaly Detection");
    expect(label).toHaveClass("truncate");
    expect(label.closest("a")).toHaveClass("min-w-0");
    expect(label.closest("nav")).toHaveClass("overflow-x-hidden");
  });

  it("shows the file name when no title was found", async () => {
    (getPapersDetailed as any).mockResolvedValue([UNTITLED]);

    renderShell();

    expect(await screen.findByText("scanned notes.pdf")).toBeInTheDocument();
  });
});

describe("background title lookup", () => {
  it("does nothing when every paper has been looked at", async () => {
    (getPapersDetailed as any).mockResolvedValue([EIAD, UNTITLED]);

    renderShell();
    await screen.findByText("EIAD: Explainable Industrial Anomaly Detection");

    expect(findPaperTitles).not.toHaveBeenCalled();
  });

  it("looks up missing titles, then shows them", async () => {
    const titled = { ...NOT_LOOKED_UP, display_title: "Autonomous Defect Classification" };
    (getPapersDetailed as any).mockResolvedValueOnce([NOT_LOOKED_UP]).mockResolvedValue([titled]);
    (findPaperTitles as any).mockResolvedValue({ checked: 1, found: 1, remaining: 0 });

    renderShell();

    expect(await screen.findByText("Autonomous Defect Classification")).toBeInTheDocument();
    expect(findPaperTitles).toHaveBeenCalledTimes(1);
  });

  it("keeps asking while each request makes progress", async () => {
    (getPapersDetailed as any).mockResolvedValue([NOT_LOOKED_UP]);
    (findPaperTitles as any)
      .mockResolvedValueOnce({ checked: 10, found: 10, remaining: 12 })
      .mockResolvedValueOnce({ checked: 10, found: 9, remaining: 2 })
      .mockResolvedValueOnce({ checked: 2, found: 2, remaining: 0 });

    renderShell();

    await waitFor(() => expect(findPaperTitles).toHaveBeenCalledTimes(3));
  });

  it("stops when a request makes no progress, so it can never loop", async () => {
    (getPapersDetailed as any).mockResolvedValue([NOT_LOOKED_UP]);
    // Storage cannot serve the PDF: the paper stays not looked up.
    (findPaperTitles as any).mockResolvedValue({ checked: 1, found: 0, remaining: 1 });

    renderShell();

    await waitFor(() => expect(findPaperTitles).toHaveBeenCalledTimes(2));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(findPaperTitles).toHaveBeenCalledTimes(2);
    expect((findPaperTitles as any).mock.calls.length).toBeLessThanOrEqual(MAX_TITLE_LOOKUP_ROUNDS);
  });

  it("runs once per user, not on every page", async () => {
    (getPapersDetailed as any).mockResolvedValue([NOT_LOOKED_UP]);
    (findPaperTitles as any).mockResolvedValue({ checked: 1, found: 0, remaining: 0 });

    const first = renderShell();
    await waitFor(() => expect(findPaperTitles).toHaveBeenCalledTimes(1));
    first.unmount();

    renderShell();
    await screen.findByText("ETASR 18859.pdf");
    expect(findPaperTitles).toHaveBeenCalledTimes(1);
  });

  it("a failed lookup leaves the file names in place", async () => {
    (getPapersDetailed as any).mockResolvedValue([NOT_LOOKED_UP]);
    (findPaperTitles as any).mockRejectedValue(new Error("Failed to find paper titles"));

    renderShell();

    expect(await screen.findByText("ETASR 18859.pdf")).toBeInTheDocument();
    await waitFor(() => expect(findPaperTitles).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(/Failed to find/)).not.toBeInTheDocument();
  });
});
