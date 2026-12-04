/* eslint-disable @typescript-eslint/no-explicit-any -- test mocks are loosely typed by convention */
/**
 * Re-indexing one paper from its page: the click, the real API client and
 * the HTTP response, and what the page shows afterwards.
 *
 * Only the network is replaced. `fetch` is answered by a small in-memory
 * backend shaped like the FastAPI routes, including
 * POST /papers/{paper_id}/reindex's 502 and 409 `detail` bodies and the
 * usage-limit 429 body ({status, code, message}). A successful re-index
 * changes what /paper-details returns, so the test sees whether the page
 * really reads the paper again.
 *
 * Offline. Nothing here reaches a network, a provider or a database.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const nav = vi.hoisted(() => ({ path: "/paper/Paper_A.pdf", navigate: vi.fn() }));

vi.mock("@tanstack/react-router", () => ({
  createFileRoute: () => (options: any) => ({
    options,
    useParams: () => ({ paperName: decodeURIComponent(nav.path.replace(/^\/paper\//, "")) }),
    useSearch: () => ({}),
  }),
  Link: ({ children, to, params }: any) => (
    <a href={params?.paperName ? `/paper/${params.paperName}` : to}>{children}</a>
  ),
  useNavigate: () => nav.navigate,
  useRouterState: ({ select }: any) => select({ location: { pathname: nav.path } }),
}));

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({
    session: { access_token: "user-1-token" },
    user: { id: "user-1" },
    isLoading: false,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }),
}));

vi.mock("@/lib/supabase", () => ({
  getSupabaseClient: () => ({
    auth: {
      getSession: async () => ({ data: { session: { access_token: "user-1-token" } } }),
    },
  }),
}));

// The page's panels are not part of re-indexing; everything it touches is the real client.
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<any>("@/lib/api");
  return {
    ...actual,
    getPaperFileUrl: vi.fn(),
    getPaperIntelligence: vi.fn(),
    getPaperEvidence: vi.fn(),
    generatePaperIntelligence: vi.fn(),
    streamAskQuestion: vi.fn(),
    summarizePaper: vi.fn(),
  };
});

import { Route as PaperRoute } from "@/routes/paper.$paperName";
import {
  getPaperEvidence,
  getPaperFileUrl,
  getPaperIntelligence,
  reindexPaper,
  type PaperDetail,
} from "@/lib/api";

const PaperPage = (PaperRoute as any).options.component;

// Verbatim from backend/app/api/index_document.py.
const REINDEX_KEPT_DETAIL =
  "Re-indexing failed, so the paper keeps its existing index. Please try again.";
const BUSY_INDEXING_DETAIL = "This paper is already being indexed — try again shortly";

const A: PaperDetail = {
  paper_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  title: "Paper_A.pdf",
  status: "indexed",
  status_detail: null,
};
const COPY_ONE: PaperDetail = {
  ...A,
  paper_id: "c1c1c1c1-1111-4111-8111-111111111111",
  title: "paper.pdf",
};
const COPY_TWO: PaperDetail = {
  ...A,
  paper_id: "c2c2c2c2-2222-4222-8222-222222222222",
  title: "paper.pdf",
};

const OLD_AUTHORS = "EIAD: Explainable Industrial Anomaly Detection";
const NEW_AUTHORS = "Zongyun Zhang, Jiacheng Ruan";

const server = {
  rows: [] as PaperDetail[],
  authors: OLD_AUTHORS,
  /** When set, POST .../reindex answers with this and changes nothing. */
  reindexReply: null as null | (() => Response),
  /** When set, POST .../reindex waits for this before answering. */
  reindexGate: null as null | Promise<void>,
  requests: [] as { method: string; path: string; authorization: string | null }[],
  unexpected: [] as string[],
};

const reply = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

async function backend(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const url = new URL(String(input));
  const method = (init?.method ?? "GET").toUpperCase();
  server.requests.push({
    method,
    path: url.pathname + url.search,
    authorization: new Headers(init?.headers).get("Authorization"),
  });
  const indexed = server.rows.filter((row) => row.status === "indexed");

  if (method === "GET" && url.pathname === "/papers") {
    return reply(200, {
      status: "success",
      papers: indexed.map((row) => row.title),
      papers_detailed: server.rows.map((row) => ({ ...row })),
    });
  }
  if (method === "GET" && url.pathname === "/stats") {
    return reply(200, {
      status: "success",
      total_papers: indexed.length,
      total_chunks: 0,
      recent_papers: [],
    });
  }
  if (method === "GET" && url.pathname === "/paper-details") {
    const title = url.searchParams.get("paper_name") ?? "";
    const matches = indexed.filter((row) => row.title === title);
    if (matches.length > 1) {
      return reply(409, { status: "error", code: "ambiguous_title", message: "ambiguous" });
    }
    const row = matches[0];
    if (!row)
      return reply(200, { status: "error", code: "paper_not_found", message: "Paper not found" });
    return reply(200, {
      status: "success",
      paper: row.title,
      paper_id: row.paper_id,
      source: row.title,
      authors: server.authors,
      keywords: "",
      abstract: `ABSTRACT-OF-${row.title}`,
      total_chunks: 10,
      preview: "",
    });
  }
  const reindex = url.pathname.match(/^\/papers\/([^/]+)\/reindex$/);
  if (method === "POST" && reindex) {
    if (server.reindexGate) await server.reindexGate;
    if (server.reindexReply) return server.reindexReply();
    const id = decodeURIComponent(reindex[1]);
    if (!server.rows.some((row) => row.paper_id === id))
      return reply(404, { detail: "Paper not found" });
    server.authors = NEW_AUTHORS;
    return reply(200, { status: "success", paper_id: id, points: 12 });
  }

  server.unexpected.push(`${method} ${url.pathname}`);
  return reply(500, { detail: "unexpected request in test" });
}

const reindexRequests = () =>
  server.requests.filter(
    (request) => request.method === "POST" && request.path.endsWith("/reindex"),
  );

const clients: QueryClient[] = [];

function renderPaper(row: PaperDetail) {
  nav.path = `/paper/${encodeURIComponent(row.title)}`;
  const client = new QueryClient();
  clients.push(client);
  render(
    <QueryClientProvider client={client}>
      <PaperPage />
    </QueryClientProvider>,
  );
}

const reindexButton = () => screen.getByRole("button", { name: /^re-index/i });

async function enabledReindexButton() {
  const button = reindexButton();
  await waitFor(() => expect(button).toBeEnabled());
  return button;
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 30));

let confirmSpy: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.clearAllMocks();
  server.rows = [];
  server.authors = OLD_AUTHORS;
  server.reindexReply = null;
  server.reindexGate = null;
  server.requests = [];
  server.unexpected = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(backend as typeof fetch);
  confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
  (URL as any).revokeObjectURL = vi.fn();
  vi.mocked(getPaperFileUrl).mockImplementation(async (id: string) => `blob:${id}`);
  vi.mocked(getPaperIntelligence).mockResolvedValue(null);
  vi.mocked(getPaperEvidence).mockResolvedValue({ items: [] } as any);
});

afterEach(() => {
  cleanup();
  clients.splice(0).forEach((client) => client.clear());
  vi.restoreAllMocks();
  expect(server.unexpected).toEqual([]);
  for (const request of server.requests) {
    expect(request.authorization).toBe("Bearer user-1-token");
  }
});

describe("re-indexing from the paper page", () => {
  it("sends POST /papers/<paper_id>/reindex for the library's id, then shows the new details", async () => {
    server.rows = [{ ...A }];
    renderPaper(A);
    expect(await screen.findByText(OLD_AUTHORS)).toBeInTheDocument();

    fireEvent.click(await enabledReindexButton());

    await waitFor(() => expect(reindexRequests()).toHaveLength(1));
    expect(reindexRequests()[0].path).toBe(`/papers/${A.paper_id}/reindex`);
    expect(await screen.findByText(NEW_AUTHORS)).toBeInTheDocument();
    expect(screen.queryByText(OLD_AUTHORS)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Re-indexed: 12 passages.");
    expect(String(confirmSpy.mock.calls[0][0])).toContain("indexing runs");
  });

  it("sends nothing when the confirmation is declined", async () => {
    confirmSpy.mockReturnValue(false);
    server.rows = [{ ...A }];
    renderPaper(A);
    await screen.findByText(OLD_AUTHORS);

    fireEvent.click(await enabledReindexButton());
    await settle();

    expect(reindexRequests()).toHaveLength(0);
  });

  it("is not offered for a title shared by two papers", async () => {
    server.rows = [{ ...COPY_ONE }, { ...COPY_TWO }];
    renderPaper(COPY_ONE);
    await screen.findByText(/More than one paper in your library/);

    expect(reindexButton()).toBeDisabled();
  });

  it("is disabled while it runs, so one click is one request", async () => {
    let open = () => {};
    server.reindexGate = new Promise<void>((resolve) => {
      open = resolve;
    });
    server.rows = [{ ...A }];
    renderPaper(A);
    await screen.findByText(OLD_AUTHORS);

    fireEvent.click(await enabledReindexButton());

    await waitFor(() => expect(reindexButton()).toBeDisabled());
    expect(reindexButton()).toHaveTextContent("Re-indexing…");
    fireEvent.click(reindexButton());
    await act(async () => open());
    await screen.findByText(NEW_AUTHORS);
    expect(reindexRequests()).toHaveLength(1);
  });

  it("shows the backend's message when it fails, and keeps showing the paper", async () => {
    server.reindexReply = () => reply(502, { detail: REINDEX_KEPT_DETAIL });
    server.rows = [{ ...A }];
    renderPaper(A);
    await screen.findByText(OLD_AUTHORS);

    fireEvent.click(await enabledReindexButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(REINDEX_KEPT_DETAIL);
    expect(screen.getByText(OLD_AUTHORS)).toBeInTheDocument();
    expect(screen.getByText("ABSTRACT-OF-Paper_A.pdf")).toBeInTheDocument();
  });

  it("shows a busy refusal's detail", async () => {
    server.reindexReply = () => reply(409, { detail: BUSY_INDEXING_DETAIL });
    server.rows = [{ ...A }];
    renderPaper(A);
    await screen.findByText(OLD_AUTHORS);

    fireEvent.click(await enabledReindexButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(BUSY_INDEXING_DETAIL);
  });
});

describe("reindexPaper and error bodies", () => {
  it("passes a usage-limit refusal's own message through", async () => {
    server.reindexReply = () =>
      reply(429, {
        status: "error",
        code: "quota_exceeded",
        message: "Daily indexing limit reached.",
        retry_after_seconds: 3600,
      });

    await expect(reindexPaper(A.paper_id)).rejects.toThrow("Daily indexing limit reached.");
  });

  it("uses its own wording for a body that is not the backend's JSON", async () => {
    server.reindexReply = () => new Response("<html>Bad gateway</html>", { status: 502 });

    await expect(reindexPaper(A.paper_id)).rejects.toThrow("Re-indexing failed. Please try again.");
  });

  it("resolves with the backend's success body", async () => {
    server.rows = [{ ...A }];

    await expect(reindexPaper(A.paper_id)).resolves.toEqual({
      status: "success",
      paper_id: A.paper_id,
      points: 12,
    });
  });
});
