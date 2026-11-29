export type AuthorState = {
  state: "queued" | "running" | "failed";
  attempts: number;
  error: string | null;
} | null;

export function draftStatus(
  state: string,
  author: AuthorState,
  connected: boolean,
): { text: string; polling: boolean; canRetry: boolean } {
  if (state !== "drafting") return { text: "", polling: false, canRetry: false };
  if (author?.state === "failed") {
    return {
      text: "Drafting failed after 3 attempts: " + (author.error || "no details were recorded"),
      polling: false,
      canRetry: true,
    };
  }
  if (author?.state === "running") {
    return { text: "A worker is drafting this procedure.", polling: true, canRetry: false };
  }
  return {
    text: connected
      ? "Queued for a drafting worker."
      : "Queued. No drafting worker has checked in during the last 5 minutes, so this draft will wait until one is running.",
    polling: true,
    canRetry: false,
  };
}
