/**
 * last-answer.ts — the Ask answer kept in this tab across a refresh.
 *
 * Saved per user, read back only when it has the full expected shape, and
 * removed for every user at once on sign-out.
 */
import { describe, it, expect, beforeEach, vi, afterEach } from "vitest";
import { clearLastAnswers, loadLastAnswer, saveLastAnswer } from "@/lib/last-answer";

const KEY = "researchmind:last-answer:";
const SOURCES = [
  { paper: "paper_a.pdf", source: "chunk text", page: 3, cited: true },
  { paper: "paper_b.pdf", source: "other text", page: "7", cited: false },
];
const ENTRY = { question: "What is the method?", answer: "Two encoders.", citations: SOURCES };

beforeEach(() => {
  window.sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("saveLastAnswer / loadLastAnswer", () => {
  it("reads back exactly what was saved", () => {
    saveLastAnswer("user-a", ENTRY);
    expect(loadLastAnswer("user-a")).toEqual(ENTRY);
  });

  it("keeps each user's answer apart", () => {
    saveLastAnswer("user-a", ENTRY);
    expect(loadLastAnswer("user-b")).toBeNull();
  });

  it("does not save an empty answer or one with no user", () => {
    saveLastAnswer("user-a", { ...ENTRY, answer: "" });
    saveLastAnswer("", ENTRY);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("ignores an entry that is not valid JSON", () => {
    window.sessionStorage.setItem(KEY + "user-a", "{not json");
    expect(loadLastAnswer("user-a")).toBeNull();
  });

  it("ignores an entry from another version or with the wrong shape", () => {
    const bad = [
      { ...ENTRY, v: 2 },
      { v: 1, question: "q", answer: "", citations: [] },
      { v: 1, question: "q", answer: "a", citations: "none" },
      { v: 1, question: "q", answer: "a", citations: [{ paper: "x.pdf" }] },
      { v: 1, question: "q", answer: "a", citations: [{ ...SOURCES[0], cited: "yes" }] },
    ];
    for (const entry of bad) {
      window.sessionStorage.setItem(KEY + "user-a", JSON.stringify(entry));
      expect(loadLastAnswer("user-a")).toBeNull();
    }
  });

  it("does not throw when storage refuses to save", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("QuotaExceededError");
    });
    expect(() => saveLastAnswer("user-a", ENTRY)).not.toThrow();
  });

  it("does not throw when storage refuses to read", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    expect(loadLastAnswer("user-a")).toBeNull();
  });
});

describe("clearLastAnswers", () => {
  it("removes every user's saved answer and nothing else", () => {
    saveLastAnswer("user-a", ENTRY);
    saveLastAnswer("user-b", ENTRY);
    window.sessionStorage.setItem("unrelated", "keep me");

    clearLastAnswers();

    expect(loadLastAnswer("user-a")).toBeNull();
    expect(loadLastAnswer("user-b")).toBeNull();
    expect(window.sessionStorage.getItem("unrelated")).toBe("keep me");
  });
});
