import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../i18n";

// Today's research panel, replaced by a stand-in that only counts its mounts: it asks the daemon for its status every
// 1.5 s from the moment it mounts, so mounting is what must wait for the disclosure.
const research = vi.hoisted(() => ({ mounts: 0 }));
vi.mock("./NeuralControlPanel.svelte", () => ({
  default: () => {
    research.mounts += 1;
    return {};
  },
}));

import BrainSection from "./BrainSection.svelte";

describe("BrainSection", () => {
  beforeEach(() => {
    research.mounts = 0;
  });

  it("names the section and says it comes with the hardware", () => {
    render(BrainSection);
    expect(screen.getByRole("heading", { name: "Brain interface" })).toBeTruthy();
    expect(screen.getByText("Comes with the hardware")).toBeTruthy();
  });

  it("offers no control that could turn neural input on, and nothing that takes data", () => {
    const { container } = render(BrainSection);
    expect(container.querySelectorAll("input, select, textarea").length).toBe(0);
    expect(screen.queryAllByRole("switch")).toHaveLength(0);
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
    // The only button is the disclosure; the only links open the plan and the sponsoring page.
    expect(screen.getAllByRole("button").map((button) => button.textContent?.trim())).toEqual(["Show"]);
    expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
      "https://github.com/VyomKulshrestha/Heliox-OS/blob/main/docs/NEURAL_INTENT.md",
      "https://github.com/VyomKulshrestha/Heliox-OS/blob/main/docs/SPONSORING.md",
    ]);
  });

  it("labels the figure as an illustration inside its own frame", () => {
    const { container } = render(BrainSection);
    const figure = screen.getByTestId("brain-figure");
    expect(figure.querySelector("figcaption")?.textContent).toBe("Illustration, not a reading");
    expect(figure.querySelector("svg")?.getAttribute("aria-label")).toBe("Illustration, not a reading");
    // A fixed formula: two renders draw the same traces.
    const first = Array.from(container.querySelectorAll("path")).map((path) => path.getAttribute("d"));
    const again = render(BrainSection).container.querySelectorAll("path");
    expect(Array.from(again).map((path) => path.getAttribute("d"))).toEqual(first);
  });

  it("claims no accuracy and uses the word thought only to say it never reads free thought", () => {
    const { container } = render(BrainSection);
    const text = container.textContent ?? "";
    expect(text).not.toMatch(/\d+(\.\d+)?\s*%/);
    expect(text).not.toMatch(/mind reading|telepathy/i);
    expect(text.match(/thought/gi)).toEqual(["thought"]);
    expect(text).toContain("It never reads free thought");
  });

  it("lists the six stages from the roadmap with what is built and what waits for a headset", () => {
    const { container } = render(BrainSection);
    const rows = Array.from(container.querySelectorAll("tbody tr")).map((row) =>
      Array.from(row.querySelectorAll("th, td")).map((cell) => cell.textContent?.trim()),
    );
    expect(rows).toEqual([
      ["Simulator and data contract", "Works", "Not needed"],
      ["Watch only: read the signal, act on nothing", "Built", "Waiting for a headset"],
      ["Move around Heliox's own screen", "Built", "Waiting for a headset"],
      ["Start safe desktop goals you prepared", "Built", "Waiting for a headset"],
      ["Suggest physical actions without doing them", "Not built", "Not started"],
      ["Supervised physical research", "Not built", "Needs a safety review"],
    ]);
  });

  it("mounts the research panel only when the disclosure opens", async () => {
    render(BrainSection);
    const disclosure = screen.getByRole("button", { name: "Show" });
    expect(disclosure.getAttribute("aria-expanded")).toBe("false");
    expect(research.mounts).toBe(0);

    await fireEvent.click(disclosure);
    await waitFor(() => expect(research.mounts).toBe(1));
    expect(screen.getByRole("button", { name: "Hide" }).getAttribute("aria-expanded")).toBe("true");
  });
});
