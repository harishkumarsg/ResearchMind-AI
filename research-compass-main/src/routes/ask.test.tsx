/* eslint-disable @typescript-eslint/no-explicit-any -- test mocks are loosely typed by convention */
/**
 * Ask page — how a streamed answer that fails partway is shown.
 *
 * Answer text that has already arrived is kept, and the error frame that
 * ended the stream is shown beneath it, so the reader sees both what was
 * written and why it stopped.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

vi.mock("@tanstack/react-router", () => ({
  createFileRoute: () => (options: any) => ({ options }),
  useNavigate: () => vi.fn(),
}));

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({
    session: { access_token: "t" },
    user: { id: "user-1" },
    isLoading: false,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }),
}));

vi.mock("@/components/app-shell", () => ({
  AppShell: ({ children }: any) => <div>{children}</div>,
}));

// Sources show a paper's real title when the library list has one.
const labels: Record<string, string> = {};
vi.mock("@/lib/paper-labels", () => ({
  usePaperLabels: () => (fileName: string) => labels[fileName] ?? fileName.replace(/_/g, " "),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  streamAskQuestion: vi.fn(),
}));

import { Route } from "@/routes/ask";
import { streamAskQuestion } from "@/lib/api";

const AskPage = (Route as any).options.component;

const INCOMPLETE = "The answer could not be completed. Please try again.";

function askQuestion() {
  render(<AskPage />);
  fireEvent.change(screen.getByPlaceholderText(/ask a question/i), {
    target: { value: "What is the method?" },
  });
  fireEvent.click(screen.getByRole("button", { name: /ask/i }));
}

beforeEach(() => {
  vi.clearAllMocks();
  window.sessionStorage.clear();
});

describe("Ask page — a stream that fails after answer text arrived", () => {
  it("keeps the partial answer visible, with the error beneath it", async () => {
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "status", text: "Generating answer…" });
      onEvent({ type: "token", text: "The method combines " });
      onEvent({ type: "token", text: "two encoders" });
      onEvent({ type: "error", code: "generation_incomplete", text: INCOMPLETE });
    });

    askQuestion();

    const error = await screen.findByText(INCOMPLETE);
    const partial = screen.getByText("The method combines two encoders");
    expect(partial.compareDocumentPosition(error) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The stream is over: no spinner, and the Ask button is usable again.
    expect(screen.queryByText("Generating answer…")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /ask/i })).toBeEnabled();
  });

  it("shows an error with no answer when nothing arrived first", async () => {
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "error", code: "provider_timeout", text: "Took too long." });
    });

    askQuestion();

    expect(await screen.findByText("Took too long.")).toBeInTheDocument();
    expect(screen.queryByText("ResearchMind Answer")).not.toBeInTheDocument();
  });
});

describe("Ask page — sources are named by their real title", () => {
  it("shows the title found in the PDF, and the file name when there is none", async () => {
    labels["2503.14162v2.pdf"] = "EIAD: Explainable Industrial Anomaly Detection";
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "token", text: "It uses six datasets [Page 4]." });
      onEvent({
        type: "done",
        citations: [
          { paper: "2503.14162v2.pdf", source: "2503.14162v2.pdf", page: 4, cited: true },
          { paper: "ETASR_18859.pdf", source: "ETASR_18859.pdf", page: 3, cited: false },
        ],
      });
    });

    askQuestion();

    expect(
      await screen.findByText("EIAD: Explainable Industrial Anomaly Detection"),
    ).toBeInTheDocument();
    expect(screen.getByText("ETASR 18859.pdf")).toBeInTheDocument();
    expect(screen.queryByText("2503.14162v2.pdf")).not.toBeInTheDocument();
    delete labels["2503.14162v2.pdf"];
  });
});

describe("Ask page — the answer is Markdown", () => {
  it("renders headings, lists and bold instead of the raw syntax", async () => {
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "token", text: "### Method\n\n" });
      onEvent({ type: "token", text: "The model uses **two encoders**:\n\n" });
      onEvent({ type: "token", text: "- a text encoder\n- an image encoder\n" });
      onEvent({ type: "done", citations: [] });
    });

    askQuestion();

    expect(await screen.findByRole("heading", { name: "Method" })).toBeInTheDocument();
    expect(screen.getByText("two encoders").tagName).toBe("STRONG");
    const items = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(items).toEqual(["a text encoder", "an image encoder"]);
    // No Markdown markers leak into the page.
    expect(screen.queryByText(/###|\*\*/)).not.toBeInTheDocument();
  });
});

describe("Ask page — the last answer survives a refresh", () => {
  const CITED = { paper: "paper_a.pdf", source: "chunk", page: 4, cited: true };
  const UNCITED = { paper: "paper_b.pdf", source: "chunk", page: 9, cited: false };

  it("shows the last complete answer, its question and its sources after a remount", async () => {
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "token", text: "The method uses " });
      onEvent({ type: "token", text: "two encoders." });
      onEvent({ type: "done", citations: [CITED, UNCITED] });
    });
    askQuestion();
    expect(await screen.findByText("The method uses two encoders.")).toBeInTheDocument();

    // A refresh: the page is torn down and rendered again from nothing.
    cleanup();
    render(<AskPage />);

    expect(await screen.findByText("The method uses two encoders.")).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/ask a question/i)).toHaveValue("What is the method?");
    expect(screen.getByText("Sources")).toBeInTheDocument();
    expect(screen.getByText("Page 4")).toBeInTheDocument();
    expect(screen.getByText(/Also retrieved/)).toBeInTheDocument();
    expect(screen.getByText("Page 9")).toBeInTheDocument();
    expect(streamAskQuestion).toHaveBeenCalledTimes(1);
  });

  it("does not keep an answer that ended in an error", async () => {
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "token", text: "Half an answer" });
      onEvent({ type: "error", code: "generation_incomplete", text: INCOMPLETE });
    });
    askQuestion();
    await screen.findByText(INCOMPLETE);

    cleanup();
    render(<AskPage />);

    expect(screen.queryByText("Half an answer")).not.toBeInTheDocument();
    expect(screen.queryByText("ResearchMind Answer")).not.toBeInTheDocument();
  });

  it("keeps the answer under the signed-in user's id only", async () => {
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "token", text: "Saved answer" });
      onEvent({ type: "done", citations: [CITED] });
    });
    askQuestion();
    await screen.findByText("Saved answer");

    const keys = Object.keys(window.sessionStorage);
    expect(keys).toEqual(["researchmind:last-answer:user-1"]);
  });
});

describe("Ask page — pages the answer cites but never read", () => {
  // The production case of 8 Dec 2026: the answer cites pages 4 and 8, and
  // the passages it was given came from pages 8, 3, 12 and 3.
  const GIVEN = [
    { paper: "paper_a.pdf", source: "paper_a.pdf", page: 8, cited: true },
    { paper: "paper_a.pdf", source: "paper_a.pdf", page: 3, cited: false },
    { paper: "paper_a.pdf", source: "paper_a.pdf", page: 12, cited: false },
    { paper: "paper_a.pdf", source: "paper_a.pdf", page: 3, cited: false },
  ];

  function answerWith(unsupported?: number[]) {
    (streamAskQuestion as any).mockImplementation(async (_q: string, onEvent: any) => {
      onEvent({ type: "token", text: "It aggregates attention 【Page 4】【Page 8】." });
      onEvent({ type: "done", citations: GIVEN, unsupported_pages: unsupported });
    });
  }

  it("says plainly that page 4 was cited but not read", async () => {
    answerWith([4]);
    askQuestion();

    const note = await screen.findByRole("note", { name: "Citation check" });
    expect(note).toHaveTextContent(
      "This answer cites page 4, but none of the passages it read came from that page.",
    );
    // A page number alone cannot say which paper, so nothing to open here.
    expect(screen.queryByRole("button", { name: /open page/i })).not.toBeInTheDocument();
  });

  it("leaves the answer exactly as written", async () => {
    answerWith([4]);
    askQuestion();

    expect(
      await screen.findByText("It aggregates attention 【Page 4】【Page 8】."),
    ).toBeInTheDocument();
  });

  it("shows no warning when every cited page was read, or the backend sends none", async () => {
    answerWith([]);
    askQuestion();
    await screen.findByText("Sources");
    expect(screen.queryByRole("note")).not.toBeInTheDocument();

    cleanup();
    window.sessionStorage.clear();
    answerWith(undefined);
    askQuestion();
    await screen.findByText("Sources");
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("lists two passages from one page as one entry", async () => {
    answerWith([]);
    askQuestion();

    expect(await screen.findByText("Page 3 · 2 passages")).toBeInTheDocument();
    expect(screen.getAllByText(/^Page 3/)).toHaveLength(1);
    expect(screen.getByText("Page 8")).toBeInTheDocument();
    expect(screen.getByText("Page 12")).toBeInTheDocument();
  });

  it("keeps the warning when the answer is restored after a refresh", async () => {
    answerWith([4]);
    askQuestion();
    await screen.findByRole("note", { name: "Citation check" });

    cleanup();
    render(<AskPage />);

    expect(await screen.findByRole("note", { name: "Citation check" })).toHaveTextContent("page 4");
    expect(streamAskQuestion).toHaveBeenCalledTimes(1);
  });
});
