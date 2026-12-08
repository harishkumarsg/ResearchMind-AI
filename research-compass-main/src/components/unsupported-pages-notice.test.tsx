/**
 * The caution shown under an answer that cites pages it never read.
 */
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import { UnsupportedPagesNotice } from "@/components/unsupported-pages-notice";

describe("UnsupportedPagesNotice", () => {
  it("renders nothing when every cited page was read", () => {
    const { container } = render(<UnsupportedPagesNotice pages={[]} />);

    expect(container).toBeEmptyDOMElement();
  });

  it("says which page was cited but not read", () => {
    render(<UnsupportedPagesNotice pages={[4]} />);

    const note = screen.getByRole("note", { name: "Citation check" });
    expect(note).toHaveTextContent(
      "This answer cites page 4, but none of the passages it read came from that page.",
    );
  });

  it("offers no button where a page number cannot name a paper", () => {
    render(<UnsupportedPagesNotice pages={[4]} />);

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("opens each page to check it, where the paper is known", () => {
    const onOpenPage = vi.fn();
    render(<UnsupportedPagesNotice pages={[4, 9]} onOpenPage={onOpenPage} />);

    fireEvent.click(screen.getByRole("button", { name: "Open page 9" }));
    fireEvent.click(screen.getByRole("button", { name: "Open page 4" }));

    expect(onOpenPage.mock.calls).toEqual([[9], [4]]);
  });
});
