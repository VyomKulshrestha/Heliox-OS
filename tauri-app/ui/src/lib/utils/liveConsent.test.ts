import { get } from "svelte/store";
import { _ } from "svelte-i18n";
import { describe, expect, it } from "vitest";
import "../../i18n";
import { consentLine, type ConsentEntry } from "./liveConsent";

const base: ConsentEntry = {
  at: "2026-12-24T14:02:11+00:00",
  changed: [{ what: "live turned on" }],
  live: "on",
  "screen reading": "off",
  "may read": "only these apps",
  "only these apps": ["Notepad", "Code"],
  "every app except these": ["Slack"],
  how: "a click in the window",
};
const line = (change: Partial<ConsentEntry>) => consentLine({ ...base, ...change }, get(_), "en-US", "UTC");

describe("a line of the record", () => {
  it("says when, what, which apps and how", () => {
    expect(line({})).toBe(
      "24 Dec 2026, 14:02. Live turned on. May read: only Notepad and Code. By a click in the window.",
    );
  });

  it("covers every kind of change", () => {
    expect(
      line({
        changed: [
          { what: "mode changed", to: "every app except these" },
          { what: "app added", list: "every app except these", app: "Slack" },
        ],
        "may read": "every app except these",
        "screen reading": "on",
        how: "a spoken request, approved in the window",
      }),
    ).toBe(
      'Changed to "Every app except these". Added Slack to "Every app except these". May read: every app except Slack. It may also read the screen, for errors. By a spoken request, approved in the window.'.replace(
        /^/,
        "24 Dec 2026, 14:02. ",
      ),
    );
    expect(line({ changed: [{ what: "live turned off" }], live: "off", how: "a spoken request" })).toBe(
      "24 Dec 2026, 14:02. Live turned off. By a spoken request.",
    );
    expect(
      line({ changed: [{ what: "live was already on" }], how: "carried over from before this version" }),
    ).toContain("Live was already on. May read: only Notepad and Code. Carried over from before this version.");
  });

  it("says when nothing may be read", () => {
    expect(line({ "only these apps": [], "screen reading": "on" })).toContain(
      "May read: nothing, because the list is empty. By a click",
    );
    expect(line({ "may read": "not chosen yet" })).toContain("May read: nothing until you choose which apps.");
    expect(line({ "may read": "??" })).toContain("because the setting could not be read.");
  });

  it("says a carried-over choice and none for now with Live off", () => {
    expect(
      line({
        changed: [{ what: "mode kept", to: "every app except these" }],
        live: "off",
        "may read": "every app except these",
        how: "carried over from before this version",
      }),
    ).toBe(
      '24 Dec 2026, 14:02. Kept "Every app except these". Live is off. May read: every app except Slack. Carried over from before this version.',
    );
    const none = line({
      changed: [{ what: "mode changed", to: "none for now" }],
      live: "off",
      "may read": "none for now",
      "recorded before": "x",
    });
    expect(none).toContain('Changed to "None for now". Live is off. May read: no app, as you chose. By a click');
    expect(none).toMatch(/kept until you clear them, .*"Apps and windows Heliox noted"/);
  });

  it("keeps a time it cannot read as it was written", () => {
    expect(line({ at: "yesterday" })).toMatch(/^yesterday\. Live turned on/);
  });
});
