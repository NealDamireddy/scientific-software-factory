import type { Investigation, Resource } from "./project-investigations.tsx";

type ExperimentWork = {requests: Investigation[]; resources: Resource[]};

// Ids a resource has gone by: a revised procedure draft keeps its earlier order ids in `previous_orders`,
// and the request history still names the first one.
export const resourceIds = (item: Pick<Resource, "id" | "previous_orders">) => [item.id, ...(item.previous_orders ?? [])];

export function workStatus(status: string) {
  const labels: Record<string, string> = {
    open: "Queued", in_progress: "In progress", in_review: "Ready for review", ready: "Ready to use",
    released: "Released", needs_input: "Needs your input", drafting: "Drafting", failed: "Failed",
  };
  return labels[status] || status.replaceAll("_", " ");
}

export function experimentStatus(experiment: ExperimentWork) {
  // Show the state of the most recent request when the researcher has yet to record a finding.
  const request = experiment.requests[0];
  const newest = request?.resources.find(item => item.reused === false) || request?.resources[0];
  const item = experiment.resources.find(resource => resourceIds(resource).includes(newest?.id ?? "")) || experiment.resources[0];
  if (!item) return request ? "Your work has been requested." : "You can add data or request work.";
  if (item.kind === "data") return "The dataset is attached.";
  const subject = item.kind === "procedure" ? "Your procedure" : "Your analysis app";
  switch (item.status) {
    case "open": return subject + " is waiting for a worker.";
    case "drafting":
    case "in_progress": return item.kind === "procedure" ? "A worker is drafting your procedure." : "A worker is building your analysis app.";
    case "in_review": return subject + (item.kind === "procedure" ? " draft" : "") + " is ready for review.";
    case "released":
    case "ready": return subject + " is ready to use.";
    case "needs_input": return subject + " needs your input.";
    case "failed": return "The worker could not complete your " + (item.kind === "procedure" ? "procedure." : "analysis app.");
    default: return subject + " is attached.";
  }
}

