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
    expect(screen.getByText("2 were left alone because they changed since.")).toBeTruthy();
    expect(screen.getByText("1 failed when Heliox tried to put it back.")).toBeTruthy();
    expect(container.querySelector(".undo-card")?.classList.contains("fresh")).toBe(true);
  });

  it("says change in the singular for one", () => {
    render(UndoCountsCard, { counts: { undone: 1, skipped: 0, failed: 0 } });
    expect(screen.getByText("change put back")).toBeTruthy();
  });

  it("never reads N of N when something the task did stays: it is counted, named and drawn in amber", () => {
    const { container } = render(UndoCountsCard, {
      counts: { undone: 4, skipped: 0, failed: 0, notUndoable: 1, leftNames: ["launch-release.zip"] },
    });
    expect(screen.getByText("4 of 5")).toBeTruthy();
    expect(screen.getByText("changes put back")).toBeTruthy();
    expect(kinds(container)).toEqual([
      ["back", "4"],
      ["stays", "1"],
    ]);
    const notes = Array.from(container.querySelectorAll(".undo-note")).map((note) => note.textContent);
    expect(notes).toEqual(["1 could not be undone: launch-release.zip stays."]);
  });

  it("says what stays without a name when the journal has none", () => {
    const { container } = render(UndoCountsCard, { counts: { undone: 2, skipped: 0, failed: 0, notUndoable: 2 } });
    expect(screen.getByText("2 of 4")).toBeTruthy();
    expect(container.querySelector(".undo-note")?.textContent).toBe("2 could not be undone and stay as they are.");
  });

  it("names each kind that was left, in the bar's order", () => {
    const { container } = render(UndoCountsCard, {
      counts: { undone: 3, skipped: 1, failed: 1, notUndoable: 1, leftNames: ["build-log.txt"] },
    });
    expect(screen.getByText("3 of 6")).toBeTruthy();
    expect(kinds(container).map(([kind]) => kind)).toEqual(["back", "left", "failed", "stays"]);
    expect(Array.from(container.querySelectorAll(".undo-note")).map((note) => note.textContent)).toEqual([
      "1 was left alone because it changed since.",
      "1 failed when Heliox tried to put it back.",
      "1 could not be undone: build-log.txt stays.",
    ]);
  });

  it("a card restored from an older history, with no count of what stays, reads as before", () => {
    const { container } = render(UndoCountsCard, { counts: { undone: 60, skipped: 0, failed: 0 } });
    expect(screen.getByText("60 of 60")).toBeTruthy();
    expect(kinds(container)).toEqual([["back", "60"]]);
  });
});
