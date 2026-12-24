/**
 * One line of the record of what Heliox may read by itself (`live_consent_record`, pilot/live/consent_record.py), in words:
 * when, what changed, what Live may read after it, and how it was done.
 */
export type ConsentChange = { what?: string; to?: string; list?: string; app?: string };
export type ConsentEntry = {
  at: string;
  changed: ConsentChange[];
  live?: string;
  "screen reading"?: string;
  "may read"?: string;
  "only these apps"?: string[];
  "every app except these"?: string[];
  how?: string;
  /** Set on a change after which Heliox reads less: what happens to the window names recorded before. */
  "recorded before"?: string;
};
type Translate = (id: string, options?: { values: Record<string, string> }) => string;

const DID: Record<string, string> = {
  "live turned on": "did_live_on",
  "live turned off": "did_live_off",
  "live was already on": "did_already",
  "screen reading turned on": "did_screen_on",
  "screen reading turned off": "did_screen_off",
  "mode changed": "did_mode",
  "mode kept": "did_kept",
  "app added": "did_added",
  "app removed": "did_removed",
};
const HOW: Record<string, string> = {
  "a click in the window": "by_click",
  "a spoken request": "by_voice",
  "a spoken request, approved in the window": "by_voice_approved",
  "a typed request": "by_typing",
  "a typed request, approved in the window": "by_typing_approved",
  "an edit of the settings file": "by_file",
  "an edit of the settings file, found at start": "by_file_start",
  "resetting the settings, in the window": "by_reset",
  "carried over from before this version": "by_carried",
  "already set when this record began": "by_start",
};

/** "24 Dec 2026, 14:02" in the person's language and time zone; the text as written when it is not a time. */
export function consentTime(at: string, locale: string, timeZone?: string): string {
  const when = new Date(at);
  if (Number.isNaN(when.getTime())) return at;
  const day = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short", year: "numeric", timeZone });
  const clock = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone });
  return `${day.format(when)}, ${clock.format(when)}`;
}

export function consentLine(entry: ConsentEntry, translate: Translate, language: string, timeZone?: string): string {
  const locale = language.startsWith("en") ? "en-GB" : language; // day before month, as the record's lines are written
  const t = (key: string, values: Record<string, string> = {}) => translate(`live_access.${key}`, { values });
  const listed = (names: string[] | undefined) => new Intl.ListFormat(locale).format((names ?? []).map(String));
  const MODES: Record<string, string> = {
    "only these apps": "only",
    "every app except these": "except",
    "none for now": "none",
  };
  const mode = (words: string | undefined) => t(MODES[words ?? ""] ?? "mode_none");

  const did = entry.changed
    .filter((change) => DID[change.what ?? ""])
    .map((change) =>
      t(DID[change.what ?? ""], { mode: mode(change.to), list: mode(change.list), app: change.app ?? "" }),
    );

  // With Live off the choice still holds for the other readers, so a change of it says what may be read.
  const changedApps = entry.changed.some((change) => /^(mode|app) /.test(change.what ?? ""));

  function mayRead(): string {
    if (entry.live !== "on" && !changedApps) return t("reads_off");
    const only = entry["only these apps"] ?? [];
    const never = entry["every app except these"] ?? [];
    switch (entry["may read"]) {
      case "only these apps":
        return only.length ? t("reads_only", { apps: listed(only) }) : t("reads_empty");
      case "every app except these":
        return never.length ? t("reads_except", { apps: listed(never) }) : t("reads_every");
      case "none for now":
        return t("reads_none");
      case "not chosen yet":
        return t("reads_unchosen");
      default:
        return t("reads_unknown");
    }
  }

  const reads = entry.live !== "on" && changedApps ? `${t("reads_off")} ${mayRead()}` : mayRead();
  const turnedOff = entry.changed.length === 1 && entry.changed[0].what === "live turned off";
  const readsSome =
    entry.live === "on" &&
    (entry["may read"] === "every app except these" ||
      (entry["may read"] === "only these apps" && Boolean(entry["only these apps"]?.length)));
  const screen = readsSome && entry["screen reading"] === "on" ? t("reads_screen") : "";
  const how = HOW[entry.how ?? ""];
  const kept = entry["recorded before"] ? t("kept_names") : "";
  return [
    `${consentTime(entry.at, locale, timeZone)}.`,
    ...did,
    turnedOff ? "" : reads,
    screen,
    how ? t(how) : "",
    kept,
  ]
    .filter(Boolean)
    .join(" ");
}
