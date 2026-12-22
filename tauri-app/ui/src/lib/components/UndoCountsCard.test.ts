import { render, screen } from "@testing-library/svelte";
import { describe, expect, it } from "vitest";
import "../../i18n";
import UndoCountsCard from "./UndoCountsCard.svelte";

function kinds(container: HTMLElement): Array<[string, string]> {
  return Array.from(container.querySelectorAll<HTMLElement>(".undo-segment")).map((segment) => [
    segment.dataset.kind ?? "",
    segment.style.flexGrow,
  ]);
}

describe("UndoCountsCard", () => {
  it("reads 60 of 60 changes put back with one full mint bar", () => {
    const { container } = render(UndoCountsCard, { counts: { undone: 60, skipped: 0, failed: 0 } });
    expect(screen.getByText("60 of 60")).toBeTruthy();
    expect(screen.getByText("changes put back")).toBeTruthy();
    expect(kinds(container)).toEqual([["back", "60"]]);
    expect(container.querySelector(".undo-note")).toBeNull();
  });

  it("splits the bar by what was put back, left alone and failed, with the sentences under it", () => {
    const { container } = render(UndoCountsCard, { counts: { undone: 5, skipped: 2, failed: 1 }, fresh: true });
    expect(screen.getByText("5 of 8")).toBeTruthy();
    expect(kinds(container)).toEqual([
      ["back", "5"],
      ["left", "2"],
      ["failed", "1"],
    ]);
    expect(screen.getByText("Left 2 alone because they changed since.")).toBeTruthy();
    expect(screen.getByText("1 could not be undone.")).toBeTruthy();
    expect(container.querySelector(".undo-card")?.classList.contains("fresh")).toBe(true);
  });

  it("says change in the singular for one", () => {
    render(UndoCountsCard, { counts: { undone: 1, skipped: 0, failed: 0 } });
    expect(screen.getByText("change put back")).toBeTruthy();
  });
});
