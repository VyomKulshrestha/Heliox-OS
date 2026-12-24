/** The largest message the daemon takes, in bytes: the limit of the library it listens with (websockets, 1 MiB). A
 * larger one closes the connection, with this code. */
export const MAX_MESSAGE_BYTES = 1024 * 1024;
export const MESSAGE_TOO_BIG_CODE = 1009;

/** What the documents of one message may take of it. The rest is for the typed words (up to 20,000 characters). */
export const MAX_ATTACHED_BYTES = MAX_MESSAGE_BYTES - 128 * 1024;

export function bytesOf(text: string): number {
  return new TextEncoder().encode(text).length;
}
