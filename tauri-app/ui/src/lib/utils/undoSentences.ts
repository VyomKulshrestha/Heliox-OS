/**
 * What an undo did, and the sentences said about it. `undone`, `skipped` and `failed` count undo-journal entries;
 * `notUndoable` counts what the task did that undo cannot put back (a zip a shell step made), with its names where
 * the journal knows them. A card restored from an older history has no `notUndoable`: none.
 */
export interface UndoCounts {
  undone: number;
  skipped: number;
  failed: number;
  notUndoable?: number;
  leftNames?: string[];
}

/** Every change the task made: put back, left alone, failed, and the ones undo cannot put back. */
export function undoTotal(counts: UndoCounts): number {
  return counts.undone + counts.skipped + counts.failed + (counts.notUndoable ?? 0);
}

const NAMES_SHOWN = 3;

function namesText(names: string[], count: number): string {
  const shown = names.slice(0, NAMES_SHOWN);
  const more = count - shown.length;
  if (!shown.length) return "";
  if (more <= 0) return shown.length === 1 ? shown[0] : `${shown.slice(0, -1).join(", ")} and ${shown.at(-1)}`;
  return `${shown.join(", ")} and ${more} more`;
}

/**
 * `lead`: the whole reply in one sentence, saying what was left when something was. `notes`: one line for each kind of
 * change that was left, in the order the card's bar draws them.
 */
export function undoSentences(counts: UndoCounts): { lead: string; notes: string[] } {
  const { undone, skipped, failed } = counts;
  const notUndoable = counts.notUndoable ?? 0;
  const clauses: string[] = [];
  if (skipped) {
    clauses.push(
      skipped === 1
        ? "1 was left alone because it changed since"
        : `${skipped} were left alone because they changed since`,
    );
  }
  if (failed) clauses.push(`${failed} failed when Heliox tried to put ${failed === 1 ? "it" : "them"} back`);
  if (notUndoable) {
    const named = namesText(
      (counts.leftNames ?? []).filter((name) => name.trim()),
      notUndoable,
    );
    const stays = notUndoable === 1 ? "stays" : "stay";
    clauses.push(
      named
        ? `${notUndoable} could not be undone: ${named} ${stays}`
        : `${notUndoable} could not be undone and ${notUndoable === 1 ? "stays as it is" : "stay as they are"}`,
    );
  }
  const notes = clauses.map((clause) => `${clause}.`);
  if (!clauses.length) return { lead: `Undid ${undone} change${undone === 1 ? "" : "s"}.`, notes };
  const total = undoTotal(counts);
  return { lead: `Undid ${undone} of ${total} change${total === 1 ? "" : "s"}; ${clauses.join("; ")}.`, notes };
}
