import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { writable } from "svelte/store";

const mocks = vi.hoisted(() => ({ answer: vi.fn(), state: null as unknown }));

vi.mock("../stores/session", async () => {
  const { writable } = await import("svelte/store");
  const state = writable({ messages: [] as unknown[], loading: false, daemonConnected: true });
  mocks.state = state;
  return { session: { subscribe: state.subscribe, answerQuestion: mocks.answer } };
});

import "../../i18n";
import QuestionCard from "./QuestionCard.svelte";

const TEXT = "Which report do you mean, report-march.docx or report-april.docx?";
const question = {
  id: "q1",
  text: TEXT,
  request: "Delete the report",
  candidates: [
    { index: 0, label: "report-march.docx", detail: "in Documents, changed 12 March" },
    { index: 1, label: "report-april.docx", detail: "in Documents, changed 14 April" },
  ],
};

function setState(value: Record<string, unknown>) {
  (mocks.state as ReturnType<typeof writable>).set({ messages: [], loading: false, daemonConnected: true, ...value });
}

describe("the question Heliox waits on", () => {
  beforeEach(() => {
    mocks.answer.mockReset();
    setState({});
  });
  afterEach(cleanup);

  it("shows the question and a button for each choice, told apart by folder and date", () => {
    render(QuestionCard, { question });
    expect(screen.getByRole("group", { name: TEXT })).toBeTruthy();
    expect(screen.getAllByRole("button")).toHaveLength(2);
    expect(screen.getByRole("button", { name: /report-april\.docx.*in Documents, changed 14 April/ })).toBeTruthy();
  });

  it("answers with the choice whose button is pressed, reached and pressed by keyboard", async () => {
    render(QuestionCard, { question });
    const second = screen.getByRole("button", { name: /report-april/ }) as HTMLButtonElement;
    expect(second.tagName).toBe("BUTTON"); // Enter and Space press a native button
    expect(second.tabIndex).toBe(0);
    expect(document.activeElement).toBe(document.body); // it does not take the focus from the message box
    second.focus();
    expect(document.activeElement).toBe(second);
    await fireEvent.click(second);
    expect(mocks.answer).toHaveBeenCalledWith(question.candidates[1]);
  });

  it("tells a screen reader the question and every choice", async () => {
    render(QuestionCard, { question });
    const status = screen.getByRole("status");
    expect(status.getAttribute("aria-live")).toBe("polite");
    await waitFor(() => expect(status.textContent).toContain(TEXT));
    expect(status.textContent).toContain("report-march.docx, in Documents, changed 12 March");
    expect(status.textContent).toContain("report-april.docx, in Documents, changed 14 April");
  });

  it("does not repeat the question on screen when it is the reply just above", () => {
    setState({ messages: [{ type: "result", text: TEXT }] });
    render(QuestionCard, { question });
    const group = screen.getByRole("group", { name: TEXT });
    expect(group.querySelector("p")?.classList.contains("sr-only")).toBe(true);
  });

  it("cannot be pressed while a task runs", () => {
    setState({ loading: true });
    render(QuestionCard, { question });
    for (const button of screen.getAllByRole("button")) expect((button as HTMLButtonElement).disabled).toBe(true);
  });
});
