export type AuthorState = {
  state: "queued" | "running" | "failed";
  attempts: number;
  error: string | null;
  retry_in?: number;
} | null;

export function draftStatus(
  state: string,
  author: AuthorState,
  connected: boolean | undefined,
  sourceTier?: number | null,
): { text: string; polling: boolean; canRetry: boolean } {
  if (state === "in_review" && sourceTier === 4) {
    return { text: "Unsourced draft. A reviewer must confirm each step.", polling: false, canRetry: false };
  }
  const finding = state === "finding_sources";
  if (state !== "drafting" && !finding) return { text: "", polling: false, canRetry: false };
  if (author?.state === "failed") {
    return {
      text: (finding ? "Finding sources" : "Drafting") + " failed after 3 attempts: " + (author.error || "no details were recorded"),
      polling: false,
      canRetry: true,
    };
  }
  if (finding) {
    // Unknown is treated as connected, as for a queued draft.
    const failedBefore = author?.state === "queued" && author.attempts > 0
      ? `Attempt ${author.attempts} of 3 failed: ${author.error ? author.error.replace(/\.$/, "") : "no details were recorded"}. It will be tried again in a few minutes.`
      : "";
    return {
      text: connected === false ? "Waiting for a worker to look for sources." : failedBefore || "Looking for published methods…",
      polling: true,
      canRetry: false,
    };
  }
  if (author?.state === "running") {
    return {
      // Unknown is treated as connected, as for a queued draft.
      text: connected === false
        ? "A worker started this draft, but no worker has checked in during the last 5 minutes. The draft returns to the queue if the worker does not come back."
        : "A worker is drafting this procedure.",
      polling: true,
      canRetry: false,
    };
  }
  // Unknown (the draft does not say) is treated as connected.
  const failedBefore = author && author.attempts > 0
    ? `Attempt ${author.attempts} of 3 failed: ${author.error ? author.error.replace(/\.$/, "") : "no details were recorded"}. It will be tried again in a few minutes.`
    : "Queued for a drafting worker.";
  return {
    text: connected === false
      ? "Queued. No drafting worker has checked in during the last 5 minutes, so this draft will wait until one is running."
      : failedBefore,
    polling: true,
    canRetry: false,
  };
}

const FIRST_POLL = 3000;
const LAST_POLL = 30000;

/** The wait before the next poll: 3 seconds first, then 1.5 times the previous wait, up to 30 seconds. */
export function nextPollDelay(previous?: number): number {
  return previous === undefined ? FIRST_POLL : Math.min(LAST_POLL, Math.round(previous * 1.5));
}
