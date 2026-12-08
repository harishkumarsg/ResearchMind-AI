/**
 * The two evidence checks shared by both Ask screens: one entry per page,
 * and a plain warning for pages an answer cites but never read.
 */
import { describe, it, expect } from "vitest";

import { describeUnsupportedPages, groupByPage, readUnsupportedPages } from "@/lib/citation-check";

interface TestSource {
  paper: string;
  source: string;
  page: number | string;
  paper_id?: string;
}

const source = (page: number | string, extra: Partial<TestSource> = {}): TestSource => ({
  paper: "p.pdf",
  source: "p.pdf",
  page,
  ...extra,
});

describe("groupByPage", () => {
  it("merges passages from the same page and counts them", () => {
    // The production case: pages 8, 3, 12 and 3.
    const groups = groupByPage([source(8), source(3), source(12), source(3)]);

    expect(groups.map((g) => [g.citation.page, g.passages])).toEqual([
      [8, 1],
      [3, 2],
      [12, 1],
    ]);
  });

  it("keeps the order in which each page first appears", () => {
    const groups = groupByPage([source(5), source(2), source(5), source(9)]);

    expect(groups.map((g) => g.citation.page)).toEqual([5, 2, 9]);
  });

  it("never merges the same page number from different papers", () => {
    const groups = groupByPage([source(3), { ...source(3), paper: "q.pdf" }]);

    expect(groups).toHaveLength(2);
  });

  it("tells apart two PDFs that share a file name by their id", () => {
    const groups = groupByPage([
      source(3, { paper_id: "id-a" }),
      source(3, { paper_id: "id-b" }),
      source(3, { paper_id: "id-a" }),
    ]);

    expect(groups.map((g) => [g.citation.paper_id, g.passages])).toEqual([
      ["id-a", 2],
      ["id-b", 1],
    ]);
  });

  it("treats a page sent as text like the same page sent as a number", () => {
    expect(groupByPage([source("3"), source("3")])).toHaveLength(1);
  });

  it("returns nothing for no sources", () => {
    expect(groupByPage([])).toEqual([]);
  });
});

describe("readUnsupportedPages", () => {
  it("reads the backend's list", () => {
    expect(readUnsupportedPages([4])).toEqual([4]);
  });

  it("gives an empty list when an older backend sends no field", () => {
    expect(readUnsupportedPages(undefined)).toEqual([]);
    expect(readUnsupportedPages(null)).toEqual([]);
    expect(readUnsupportedPages("4")).toEqual([]);
  });

  it("keeps only whole pages from 1 up, once each, in order", () => {
    expect(readUnsupportedPages([9, 4, "7", 0, -2, 2.5, Number.NaN, 4, null])).toEqual([4, 9]);
  });
});

describe("describeUnsupportedPages", () => {
  it("says nothing when every cited page was read", () => {
    expect(describeUnsupportedPages([])).toBeNull();
  });

  it("names a single page", () => {
    expect(describeUnsupportedPages([4])).toBe(
      "This answer cites page 4, but none of the passages it read came from that page. " +
        "Check that point in the paper before relying on it.",
    );
  });

  it("names two pages", () => {
    expect(describeUnsupportedPages([4, 9])).toContain(
      "cites pages 4 and 9, but none of the passages it read came from those pages.",
    );
  });

  it("names three or more pages", () => {
    expect(describeUnsupportedPages([2, 4, 9])).toContain("cites pages 2, 4 and 9,");
  });
});
