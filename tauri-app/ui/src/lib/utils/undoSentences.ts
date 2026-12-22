/** What an undo did, and the sentences said about it: the count first, then what was left alone or failed. */
export interface UndoCounts {
  undone: number;
  skipped: number;
  failed: number;
}

export function undoSentences({ undone, skipped, failed }: UndoCounts): { lead: string; notes: string[] } {
  const notes: string[] = [];
  if (skipped) notes.push(`Left ${skipped} alone because ${skipped === 1 ? "it" : "they"} changed since.`);
  if (failed) notes.push(`${failed} could not be undone.`);
  return { lead: `Undid ${undone} change${undone === 1 ? "" : "s"}.`, notes };
}
