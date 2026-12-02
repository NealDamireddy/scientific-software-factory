import { analysisViews } from "./analysis.js";

// Both the static reviewer and the research workspace mount the same reviewer controls.
export function mountReviewer(root, signal, sessionChanged = () => {}, skills = []) {

const byId = (id) => root.getElementById(id);
const workspace = byId("workspace");
const statuses = {open: "Open", in_progress: "In progress", in_review: "In review", released: "Released"};
const kinds = {run_plan: "Run plan", procedure: "Procedure", analysis_app: "B12 analysis app"};
const honeyGuide = {instrument: "hanna-hi96800", q: "Measure honey moisture"};
const isHoneyOrder = order => order.kind === "analysis_app" && order.experiment_id === "honey-moisture-sim-v1";
const isTabularOrder = order => order.kind === "analysis_app" && order.experiment_id.startsWith("tabular-");
const artifactName = order => isTabularOrder(order) ? "Tabular analysis" : isHoneyOrder(order) ? "Honey moisture analysis" : kinds[order.kind] || order.kind;
let reviewer = null;
let agentNames = [];
let generation = 0;
let filter = "all";
let decision = null;

const { analysisLink, tabularSubmission, renderTabularOrder, showTabularIntake, showTabularOrders, showTabularOrder } =
  analysisViews({ root, skills, element, button, formError, table, linkToOrder, status, statuses, workspace, heading,
    refreshButton, panel, handleForm, post: (...args) => post(...args), openOrder, api, definition, byId, navigate,
    notify, showOrder, latestOrder, currentPage: () => reviewer ? generation : -1, advancePage: () => ++generation });

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, className, action) {
  const node = element("button", label, className);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

function panel(title) {
  const section = element("section", undefined, "panel");
  const head = element("div", undefined, "section-bar");
  head.append(element("h2", title));
  section.append(head);
  return section;
}

function status(text, value) {
  return element("span", text, "status " + value);
}

function notify(message, isError = false) {
  const bar = byId("notice");
  bar.hidden = !message;
  bar.classList.toggle("error", isError);
  bar.textContent = message;
}

function showSignin() {
  if (signal.aborted) return;
  generation++;
  reviewer = null;
  agentNames = [];
  decision = null;
  filter = "all";
  for (const modal of root.querySelectorAll("dialog[open]")) modal.close();
  for (const form of root.querySelectorAll("form")) form.reset();
  for (const error of root.querySelectorAll(".form-error")) error.hidden = true;
  for (const id of ["decision-summary", "decision-title", "decision-digest", "decision-submit"]) {
    byId(id).textContent = "";
  }
  workspace.replaceChildren();
  byId("user-name").textContent = "";
  for (const node of [workspace, byId("nav"), byId("account"), byId("loading")]) node.hidden = true;
  byId("portal-label").hidden = false;
  byId("signin").hidden = false;
  document.title = "Reviewer sign-in · Lab Factory";
}

async function api(path, options = {}) {
  const headers = {Accept: "application/json"};
  if (options.method === "POST") headers["Content-Type"] = "application/json";
  const response = await fetch("/api/" + path, {
    credentials: "same-origin", cache: "no-store", signal, ...options, headers,
  });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error("Workspace unavailable (HTTP " + response.status + "). Please retry.");
  }
  if (response.status === 401 && reviewer) {
    showSignin();
    notify("Your session expired. Sign in again.", true);
  }
  if (!response.ok) throw Object.assign(new Error(data.error || "Request failed (HTTP " + response.status + ")."), {status: response.status});
  return data;
}

const post = (path, payload) => api(path, {method: "POST", body: JSON.stringify(payload)});

function formError(form, message) {
  const error = form.querySelector(".form-error");
  if (!error) return;
  error.hidden = !message;
  error.textContent = message;
}

function handleForm(form, action) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button[type=submit]");
    if (submit.disabled) return;
    submit.disabled = true;
    formError(form, "");
    const modal = form.closest("dialog");
    if (modal) for (const close of modal.querySelectorAll("[data-close]")) close.disabled = true;
    try {
      await action(new FormData(form));
    } catch (error) {
      formError(form, error.message);
    } finally {
      submit.disabled = false;
      if (modal) for (const close of modal.querySelectorAll("[data-close]")) close.disabled = false;
    }
  });
}

function openForm(dialog) {
  const form = dialog.querySelector("form");
  form.reset();
  formError(form, "");
  dialog.showModal();
}

function refreshButton() {
  return button("Refresh", "secondary", () => navigate());
}

function actions(...items) {
  const bar = element("div", undefined, "page-actions");
  bar.append(...items);
  return bar;
}

function heading(title, ...controls) {
  const row = element("div", undefined, "title-row");
  row.append(element("h1", title), actions(...controls));
  return row;
}

function table(headings) {
  const wrapper = element("div", undefined, "table-wrap");
  const grid = element("table");
  const row = grid.createTHead().insertRow();
  for (const title of headings) {
    const th = element("th", title);
    th.scope = "col";
    row.append(th);
  }
  const body = grid.createTBody();
  wrapper.append(grid);
  return {wrapper, grid, body};
}

function definition(list, name, value, className) {
  const group = element("div", undefined, className);
  group.append(element("dt", name), element("dd", value));
  list.append(group);
}

function linkToOrder(id) {
  const link = element("a", id, "order-link");
  link.href = "#order/" + encodeURIComponent(id);
  link.setAttribute("aria-label", "Review work order " + id);
  return link;
}

function openOrder(id) {
  const hash = "#order/" + encodeURIComponent(id);
  if (location.hash === hash) navigate();
  else location.hash = hash;
}

function latestOrder(id) {
  return api("orders/" + encodeURIComponent(id) + "?submission=latest");
}

function showOrders(orders) {
  const mainHeading = heading("Work orders", refreshButton(),
    analysisLink("Procedure drafts", "/#procedures"), analysisLink("New analysis", "#analysis/new"),
    button("New procedure or run plan", "primary", () => openForm(byId("create-dialog"))));
  const summary = element("dl", undefined, "stats");
  for (const [key, label] of Object.entries(statuses)) {
    definition(summary, label, orders.filter((order) => order.status === key).length, "stat");
  }

  const list = panel("Order queue");
  const select = element("select");
  const selectLabel = element("label", "Status");
  for (const [value, label] of Object.entries({all: "All statuses", ...statuses})) {
    const option = element("option", label);
    option.value = value;
    select.append(option);
  }
  select.value = filter;
  selectLabel.append(select);
  list.firstChild.append(selectLabel);
  const results = element("div");
  list.append(results);
  function renderRows() {
    const selected = orders.filter((order) => filter === "all" || order.status === filter);
    if (!selected.length) {
      results.replaceChildren(element("p", orders.length ? "No orders with this status." : "No work orders yet.", "empty"));
      return;
    }
    const {wrapper, grid, body} = table(["Order", "Artifact", "Objective", "Worker", "Status"]);
    grid.classList.add("orders-table");
    for (const order of selected.slice().reverse()) {
      const row = body.insertRow();
      row.insertCell().append(linkToOrder(order.id));
      row.insertCell().textContent = artifactName(order);
      const objective = row.insertCell();
      objective.className = "objective-cell";
      objective.textContent = order.objective;
      row.insertCell().textContent = order.worker || "Unclaimed";
      row.insertCell().append(status(statuses[order.status] || order.status, order.status));
    }
    results.replaceChildren(wrapper);
  }
  select.addEventListener("change", () => { filter = select.value; renderRows(); });
  renderRows();
  workspace.replaceChildren(mainHeading, summary, list);
  if (!orders.length) workspace.append(examplePanel());
}

function configureDecision(kind, order, number, digest) {
  decision = {kind, order: order.id, number, reviewer};
  const approve = kind === "approve";
  const requeue = kind === "requeue";
  byId("decision-digest-label").hidden = requeue;
  byId("decision-digest").hidden = requeue;
  byId("decision-digest").textContent = digest;
  byId("reason-field").hidden = approve;
  byId("reason-label").textContent = requeue ? "Reason for requeue" : "Reason for rejection";
  byId("reason").required = !approve;
  byId("decision-submit").textContent = requeue ? "Requeue order" : approve ? "Approve and release" : "Reject and reopen";
  byId("decision-submit").className = approve ? "primary" : "danger";
  byId("decision-submit").disabled = false;
  byId("signoff-steps").replaceChildren();
  byId("signoff-steps").hidden = true;
  byId("decision-dialog").classList.remove("signoff-dialog");
}

function actionText(action) {
  if (action === undefined || action === null || action === "") return "";
  if (typeof action !== "object") return String(action);
  if (Array.isArray(action)) return JSON.stringify(action);
  const part = value => value === undefined || value === null || value === "" ? ""
    : typeof value === "object" ? JSON.stringify(value) : String(value);
  const settings = Array.isArray(action.settings)
    ? action.settings.map(item => [item?.parameter, item?.value, item?.unit].map(part).filter(Boolean).join(" ")).filter(Boolean).join(", ")
    : "";
  const command = part(action.command), instrument = part(action.instrument_id);
  if (!command && !instrument) return settings;
  return (instrument && command ? "On " + instrument + ": " + command : instrument || command) + (settings ? " (" + settings + ")" : "");
}

// Unsourced steps keep their original 1-based step number.
function unsourcedSteps(artifact) {
  const steps = (Array.isArray(artifact?.steps) ? artifact.steps : [])
    .map((step, index) => ({step, number: index + 1})).filter(({step}) => step?.unsourced === true);
  return steps.length ? steps : null;
}

// Every step of an unsourced draft must be ticked before the reviewer can approve it.
function showSignoffs(steps) {
  const list = byId("signoff-steps");
  const submit = byId("decision-submit");
  const rows = [];
  const refresh = () => {
    const checked = rows.filter(row => row.box.checked).length;
    submit.textContent = "Approve and release (" + checked + " of " + rows.length + " checked)";
    submit.disabled = checked !== rows.length;
  };
  steps.forEach(({step, number}) => {
    const item = element("li", undefined, "signoff-step");
    const head = element("div", undefined, "signoff-head");
    head.append(element("strong", "Step " + number), element("span", "Unsourced", "status unsourced"));
    item.append(head, element("p", String(step?.text ?? ""), "signoff-text"));
    const detail = actionText(step?.action);
    if (detail) item.append(element("p", detail, "signoff-action mono"));
    const check = element("label", undefined, "signoff-check");
    const box = element("input");
    box.type = "checkbox";
    box.addEventListener("change", refresh);
    check.append(box, document.createTextNode("I've checked this step"));
    const note = element("input");
    note.type = "text";
    note.maxLength = 500;
    note.placeholder = "Optional note";
    note.setAttribute("aria-label", "Note for step " + number + " (optional)");
    item.append(check, note);
    list.append(item);
    rows.push({box, note, number});
  });
  list.hidden = false;
  byId("decision-dialog").classList.add("signoff-dialog");
  decision.signoffRows = rows;
  refresh();
}

function claimAge(claimedAt) {
  const timestamp = Date.parse(claimedAt);
  if (!Number.isFinite(timestamp)) return element("span", "Claim time unavailable", "muted");
  const minutes = Math.max(0, Math.floor((Date.now() - timestamp) / 60000));
  let age = "just now";
  if (minutes > 0) {
    const [amount, unit] = minutes < 60 ? [minutes, "minute"]
      : minutes < 1440 ? [Math.floor(minutes / 60), "hour"]
        : [Math.floor(minutes / 1440), "day"];
    age = amount + " " + unit + (amount === 1 ? "" : "s") + " ago";
  }
  const precise = claimedAt.replace("T", " ").replace(/Z$/, " UTC");
  const time = element("time", "Claimed " + age + " (" + precise + ")", "muted");
  time.dateTime = claimedAt;
  return time;
}

function openClaimRecovery(order) {
  configureDecision("requeue", order, order.claim_id, "");
  byId("decision-title").textContent = "Requeue claim " + order.claim_id + "?";
  byId("decision-summary").textContent = "Return " + order.id + " to the queue and release " + order.worker + "'s claim.";
  openForm(byId("decision-dialog"));
}

function openDecision(kind, order, submission) {
  configureDecision(kind, order, submission.number, submission.artifact_digest);
  const approve = kind === "approve";
  const label = approve ? "Approve submission" : "Reject submission";
  byId("decision-title").textContent = label + " " + submission.number + "?";
  byId("decision-summary").textContent = approve
    ? "Release " + order.id + " submission " + submission.number + " as " + reviewer + "."
    : "Reopen " + order.id + " as " + reviewer + " and send feedback on submission " + submission.number + " to the next worker.";
  openForm(byId("decision-dialog"));
  const steps = approve ? unsourcedSteps(submission.artifact) : null;
  if (steps) showSignoffs(steps);
  if (!approve && isTabularOrder(order)) byId("decision-summary").textContent = "Reopen " + order.id + " submission " + submission.number + " as " + reviewer + ". Keep blind control values out of feedback for the worker.";
}

function honeySubmission(artifact, brief) {
  const content = document.createDocumentFragment();
  content.append(element("h3", "Agent’s analysis"));
  if (Array.isArray(artifact.algorithm)) {
    const steps = element("ol", undefined, "analysis-steps");
    for (const step of artifact.algorithm) {
      let instruction = JSON.stringify(step);
      if (step?.op === "mean") instruction = "Average the two refractive index readings at 20 °C.";
      if (step?.op === "interpolate") instruction = "Look up the current index in the submitted “" + step.table + "” and interpolate linearly between adjacent rows.";
      if (step?.op === "round") instruction = "Round the current value half up to " + step.places + (step.places === 1 ? " decimal place." : " decimal places.");
      steps.append(element("li", instruction));
    }
    content.append(steps, element("p", "Output unit · g water per 100 g honey", "analysis-unit"));
  }
  if (Array.isArray(artifact.citations)) {
    const sources = element("dl", undefined, "analysis-evidence");
    for (const citation of artifact.citations) {
      if (!citation) continue;
      const finding = brief?.findings.find(row => row.id === citation.id);
      const title = element("dt");
      if (finding) {
        const link = element("a", finding.title);
        link.href = finding.url; link.target = "_blank"; link.rel = "noopener noreferrer";
        title.append(link);
      } else title.textContent = citation.id;
      sources.append(title, element("dd", citation.use));
    }
    content.append(element("h3", "How the agent used the sources"), sources);
  }
  if (Array.isArray(artifact.table) && artifact.table.every(pair => Array.isArray(pair) && pair.length === 2 && pair.every(Number.isFinite))) {
    const disclosure = element("details", undefined, "analysis-disclosure");
    const {wrapper, body} = table(["Refractive index at 20 °C", "Water (g per 100 g honey)"]);
    for (const [index, moisture] of artifact.table) {
      const row = body.insertRow();
      row.insertCell().textContent = Number(index.toFixed(4)) === index ? index.toFixed(4) : index;
      row.insertCell().textContent = Number(moisture.toFixed(1)) === moisture ? moisture.toFixed(1) : moisture;
    }
    disclosure.append(element("summary", "Submitted conversion table (" + artifact.table.length + " rows)"), wrapper);
    content.append(disclosure);
  }
  if (Array.isArray(artifact.tests)) {
    const disclosure = element("details", undefined, "analysis-disclosure");
    const {wrapper, body} = table(["Test", "Input readings (nD20)", "Expected (g/100 g)"]);
    for (const test of artifact.tests) {
      if (!test || !Array.isArray(test.readings)) continue;
      const row = body.insertRow();
      row.insertCell().textContent = test.label;
      row.insertCell().textContent = test.readings.join(" · ");
      row.insertCell().textContent = test.expected ?? "Withheld";
    }
    disclosure.append(element("summary", "Agent’s test cases (" + artifact.tests.length + ")"), wrapper);
    content.append(disclosure);
  }
  const exact = element("details", undefined, "analysis-disclosure");
  exact.append(element("summary", "Exact submitted analysis and agent tests (JSON)"),
    element("pre", JSON.stringify(artifact, null, 2), "analysis-source"));
  content.append(exact);
  return content;
}

function submissionView(order, submission, latest, brief) {
  const section = element(latest ? "section" : "details", undefined, "panel submission");
  const title = "Submission " + submission.number;
  if (!latest) section.append(element("summary", title + " · " + submission.worker + (submission.passed ? " · Checks passed" : " · Checks failed")));
  if (latest) {
    const head = element("div", undefined, "submission-head");
    const name = element("h2", title);
    name.id = "latest-submission";
    name.tabIndex = -1;
    name.append(element("small", "by " + submission.worker));
    head.append(name, status(submission.passed ? "Checks passed" : "Checks failed", submission.passed ? "passed" : "failed"));
    section.append(head);
  }
  const body = element("div", undefined, "details-content");
  if (isTabularOrder(order)) {
    body.append(tabularSubmission(submission));
  } else if (isHoneyOrder(order)) {
    body.append(honeySubmission(submission.artifact, brief));
  } else if (order.kind === "analysis_app") {
    const source = element("pre", undefined, "analysis-source");
    source.append(element("code", submission.artifact.source));
    body.append(element("h3", "Agent’s Python source"), source);
  } else {
    body.append(element("h3", "Submitted artifact"), element("pre", submission.rendered, "rendered"));
  }
  if (submission.source_passages?.length) {
    const sources = element("details");
    sources.append(element("summary", "Read the cited passages in context"));
    for (const passage of submission.source_passages) {
      sources.append(element("h4", passage.title + " · passage " + passage.passage),
        element("p", passage.source, "muted"), element("blockquote", passage.text));
    }
    body.append(sources);
  }
  body.append(element("p", "Artifact SHA-256", "field-caption"), element("p", submission.artifact_digest, "digest mono"));
  body.append(element("h3", order.kind === "analysis_app" ? "Factory verification" : "Recorded checks"));
  const checks = element("ul", undefined, "checks");
  for (const check of submission.results) {
    const item = element("li");
    item.append(status(check.passed ? "Pass" : "Fail", check.passed ? "passed" : "failed"),
      element("span", check.name), element("span", check.detail, "check-detail"));
    checks.append(item);
  }
  body.append(checks);
  if (latest && order.status === "in_review" && submission.passed) {
    const buttons = element("div", undefined, "review-actions");
    buttons.append(button("Approve submission " + submission.number, "primary", () => openDecision("approve", order, submission)),
      button("Reject submission " + submission.number, "danger-outline", () => openDecision("reject", order, submission)));
    body.append(buttons);
  }
  section.append(body);
  return section;
}

function draftForm(label, operation) {
  const form = element("form", undefined, "details-content");
  const error = element("p", undefined, "form-error");
  error.setAttribute("role", "alert");
  error.hidden = true;
  const submit = element("button", label, "primary");
  submit.type = "submit";
  form.append(error, submit);
  handleForm(form, async () => {
    const version = generation;
    const result = await operation();
    if (version === generation) openOrder(result.id);
  });
  return form;
}

function showDraftSource(data) {
  const {draft, order, submissions} = data;
  if (draft.previous_order || draft.next_order) {
    const related = element("p");
    related.append(document.createTextNode(draft.next_order ? "Continue with " : "Previous draft: "),
      linkToOrder(draft.next_order || draft.previous_order));
    workspace.append(related);
    if (draft.next_order) return;
  }
  const question = submissions[0]?.artifact.needs_input;
  if (!question || order.status !== "in_progress") return;
  const section = panel("Method source needed");
  const title = element("input");
  const text = element("textarea");
  text.rows = 4;
  const source = element("select");
  const form = draftForm(draft.demo ? "Add example method and redraft" : "Save source and start a new draft", () =>
    post("procedures/" + encodeURIComponent(order.id) + "/source", {
      title: title.value, text: text.value, ...(source.value ? {source_id: source.value} : {}),
    }));
  const fields = [element("p", question)];
  if (!draft.demo) {
    const suggestions = draft.suggested_sources || [];
    if (suggestions.length) {
      const label = element("label", "This text comes from");
      label.htmlFor = source.id = "method-source";
      source.add(new Option("Another source", ""));
      for (const item of suggestions) source.add(new Option(item.title + " · " + item.locator, item.id));
      fields.push(label, source);
    }
    for (const [field, name, labelText] of [[title, "method-title", "Source title"], [text, "method-text", "Method passage"]]) {
      const label = element("label", labelText);
      label.htmlFor = field.id = name;
      field.required = true;
      fields.push(label, field);
    }
  } else {
    fields.push(element("blockquote", "For the simulated vial A teaching example, read absorbance at 550 nm."));
  }
  form.prepend(...fields);
  section.append(form);
  workspace.append(section);
}


function showOrder(data, assay) {
  const {order, submissions, history, reference_brief: brief} = data;
  const honey = isHoneyOrder(order);
  const tabular = isTabularOrder(order);
  const back = element("div", undefined, "nav-back");
  const link = element("a", tabular ? "← Analysis workspace" : honey ? "← Honey moisture" : brief ? "← Reference library" : assay ? "← B12 analysis" : "← Work orders");
  link.href = tabular ? "#analysis" : honey ? "#honey" : brief ? "#references?" + new URLSearchParams({instrument: brief.instrument.id, q: brief.query}) :
    assay ? "#b12" : "#orders";
  back.append(link);
  const statusLine = element("div", undefined, "order-title");
  statusLine.append(element("span", order.id), status(statuses[order.status], order.status));
  const meta = element("dl", undefined, "order-meta");
  definition(meta, "Artifact", artifactName(order));
  definition(meta, "Experiment", order.experiment_id + " · revision " + order.experiment_revision);
  definition(meta, "Lab", order.lab_id + " · revision " + order.lab_revision);
  definition(meta, "Worker", order.worker || "Unclaimed");
  if (order.claim_id != null) definition(meta, "Claim", order.claim_id);
  workspace.replaceChildren(back, statusLine, heading(order.objective, refreshButton()), meta);
  const context = element("details", undefined, "analysis-disclosure");
  context.append(element("summary", "Pinned lab and experiment context"));
  context.addEventListener("toggle", async () => {
    if (!context.open || context.childElementCount > 1) return;
    const content = element("pre", "Loading…", "rendered");
    context.append(content);
    try {
      const record = await api("orders/" + encodeURIComponent(order.id) + "/context");
      content.textContent = JSON.stringify(record, null, 2);
    } catch (error) {
      content.textContent = error.message;
      context.addEventListener("toggle", () => { if (!context.open) content.remove(); }, {once:true});
    }
  });
  workspace.append(context);
  if (data.draft?.automatic) workspace.append(analysisLink("Open procedure and answer questions", "/#procedures/" + encodeURIComponent(order.id)));
  else if (data.draft) showDraftSource(data);
  if (tabular) renderTabularOrder(data);
  if (brief && !honey) workspace.append(referenceBrief(brief));
  if (order.claim_id != null) {
    const actions = element("div", undefined, "review-actions");
    actions.append(
      button("Requeue claim " + order.claim_id, "danger-outline", () => openClaimRecovery(order)),
      claimAge(order.claimed_at),
    );
    workspace.append(actions);
  }
  if (honey && order.status === "released") {
    workspace.append(honeyReadingEntry(order));
    if (data.runs.length) workspace.append(honeyRuns(data.runs));
  } else if (assay) {
    workspace.append(readingEntry(order, assay));
    if (order.status === "released") workspace.append(readingResults(order, assay.readings));
  }
  const sorted = submissions.slice().sort((a,b) => b.number - a.number);
  if (!sorted.length) {
    const empty = panel("Submissions");
    empty.append(element("p", tabular ? (order.status === "open" ? "Queued for a coding worker. This page updates when the worker claims the order." : "The worker has claimed the order and is preparing a submission.") : order.status === "open"
      ? "This order is open for an agent to claim." : "Waiting for the claiming agent to submit an artifact.", "empty"));
    if (assay || honey) {
      const connect = element("a", "Connect a coding agent");
      connect.href = "#agents";
      const connection = element("div", undefined, "details-content");
      connection.append(connect);
      empty.append(connection);
    }
    workspace.append(empty);
  }
  sorted.forEach((submission, i) => workspace.append(submissionView(order, submission, i === 0, brief)));
  const path = "orders/" + encodeURIComponent(order.id);
  const pageVersion = generation;
  let older = data.older_submission;
  if (older) {
    const previous = button("View earlier submission " + older, "secondary older", async () => {
      previous.disabled = true;
      try {
        const page = await api(path + "?submission=" + older);
        if (pageVersion !== generation) return;
        const detail = submissionView(order, page.submissions[0], false, brief);
        detail.open = true;
        previous.before(detail);
        older = page.older_submission;
        if (older) previous.textContent = "View earlier submission " + older;
        else previous.remove();
      } catch (error) { if (pageVersion === generation) notify(error.message, true); }
      finally { previous.disabled = false; }
    });
    workspace.append(previous);
  }
  if (assay && order.status !== "released") workspace.append(readingResults(order, assay.readings));
  if (honey && brief) workspace.append(referenceBrief(brief));
  const events = panel("Order history");
  events.classList.add("history");
  const {wrapper, body} = table(["Event", "Actor", "Time", "Submission", "Note"]);
  function appendHistory(records) {
    for (const event of records.slice().reverse()) {
      const row = body.insertRow();
      for (const value of [event.event, event.actor, event.at, event.submission ?? "—", event.note || "—"]) {
        row.insertCell().textContent = value;
      }
    }
  }
  appendHistory(history);
  wrapper.tabIndex = 0;
  wrapper.setAttribute("role", "region");
  wrapper.setAttribute("aria-label", "Order history table");
  events.append(wrapper);
  let cursor = data.before_event;
  if (cursor) {
    const more = button("View earlier events", "secondary older", async () => {
      more.disabled = true;
      try {
        const page = await api(path + "?before_event=" + cursor);
        if (pageVersion !== generation) return;
        appendHistory(page.history);
        cursor = page.before_event;
        if (!cursor) more.remove();
      } catch (error) { if (pageVersion === generation) notify(error.message, true); }
      finally { more.disabled = false; }
    });
    events.append(more);
  }
  workspace.append(events);
}

function showAnalysisOrders(data, tab) {
  const honey = tab === "honey";
  const create = button(honey ? "Create honey analysis order" : "Start B12 example", "primary", async () => {
    const page = generation;
    create.disabled = true;
    try {
      const result = await post(tab + "/orders", {});
      if (page === generation) openOrder(result.id);
    } catch (error) { if (page === generation) notify(error.message, true); }
    finally { create.disabled = false; }
  });
  const list = panel("Analysis orders");
  if (data.orders.length) {
    const {wrapper, body} = table(["Order", "Objective", "Status"]);
    for (const order of data.orders.slice().reverse()) {
      const row = body.insertRow();
      row.insertCell().append(linkToOrder(order.id));
      row.insertCell().textContent = order.objective;
      row.insertCell().append(status(statuses[order.status], order.status));
    }
    list.append(wrapper);
  } else {
    list.append(element("p", honey ? "No honey analysis orders yet." : "Start the B12 example to open your first analysis order.", "empty"));
  }
  const references = element("a", honey ? "View honey references" : "Find B12 references");
  references.href = honey ? "#references?" + new URLSearchParams(honeyGuide) : "#references?q=B12";
  const intro = honey
    ? "Open an order to review the agent’s calculation and its tests. Once you approve a submission, enter two simulated Hanna HI96800 readings to estimate grams of water per 100 grams of honey."
    : "Start a fresh review of the agent-written Python, or reopen an existing order. Each new example tests the source again before you approve it and calculate a concentration from simulated readings.";
  const description = element("p", intro, "assay-intro");
  if (!honey) {
    const archive = element("a", "View the recorded EVOLVE dilution experiment");
    archive.href = "/evolve/b12/";
    description.append(" ", archive, ".");
  }
  workspace.replaceChildren(heading(honey ? "Honey moisture analysis" : "Vitamin B12 analysis", references, refreshButton(), create),
    description, list);
}

const sourceTypes = {manual: "Instrument manuals", procedure: "Published procedures", paper: "Research papers"};
const matchTypes = {instrument_manual: "Manual for this model", model_method: "Procedure for this model", same_model_study: "Uses this model", related_method: "Related method",
  catalog_manual: "Catalog manual", technique_manual: "Manual for this technique"};

function modelName(instrument) {
  return [instrument.manufacturer, instrument.model].filter(Boolean).join(" ");
}

function modelSearchKey(value) {
  return value.toLowerCase().normalize("NFKD").replace(/[^\p{Letter}\p{Number}]/gu, "");
}

function sourceTextForm(source, badge) {
  const details = element("details", undefined, "source-version source-text");
  const summary = element("summary", source.library_text ? "Revise source text" : "Add source text");
  details.append(summary);
  const form = element("form");
  const label = element("label", "Source text");
  const text = element("textarea");
  text.rows = 6;
  text.required = true;
  label.htmlFor = text.id = "source-text-" + source.id;
  const error = element("p", "", "form-error");
  error.hidden = true;
  const submit = element("button", "Save to library", "primary");
  submit.type = "submit";
  form.append(label, text, element("p", "Shared with every lab. Workers can cite it on new procedure work. Paste only text you may share.", "muted"), error, submit);
  details.append(form);
  // Search can omit the text badge when storage is unavailable. Always check on opening.
  let loaded = false;
  text.disabled = submit.disabled = true;
  let loading = false;
  details.addEventListener("toggle", async () => {
    if (!details.open || loaded || loading) return;
    loading = true;
    formError(form, "");
    try {
      const {entries} = await api("library");
      const entry = entries.find(item => item.source_id === source.id);
      if (entry) {
        text.value = (await api("library/" + encodeURIComponent(entry.id))).text;
        summary.textContent = "Revise source text";
        badge.hidden = false;
      }
      loaded = true;
      text.disabled = submit.disabled = false;
    } catch (failure) {
      formError(form, failure.message);
    } finally {
      loading = false;
    }
  });
  handleForm(form, async data => {
    await post("library", {source_id: source.id, text: data.get("text") ?? text.value});
    summary.textContent = "Revise source text";
    badge.hidden = false;
    if (form.isConnected) notify("Source text saved.");
  });
  text.name = "text";
  return details;
}

function sourceCard(source, number, choose, editable) {
  const article = element("article", undefined, "source-card");
  article.id = "source-" + source.id;
  article.tabIndex = -1;
  const caption = element("div", undefined, "source-caption");
  caption.append(element("span", "Source " + number, "source-number"),
    element("span", matchTypes[source.match] || "Related evidence", "source-match"));
  article.append(caption);
  const title = element("h3");
  const url = new URL(source.url);
  if (url.protocol === "https:") {
    const link = element("a", source.title);
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    title.append(link);
  } else title.textContent = source.title;
  if (choose) {
    const head = element("div", undefined, "source-choice");
    const check = element("input");
    check.type = "checkbox";
    check.setAttribute("aria-label", "Select " + source.title);
    check.addEventListener("change", () => choose(source, check.checked));
    head.append(check, title);
    article.append(head);
  } else article.append(title);
  article.append(element("p", [source.publisher, source.year].filter(Boolean).join(" · "), "source-publisher"),
    element("p", source.summary, "source-summary"));
  const record = element("dl", undefined, "source-info");
  definition(record, "Why it matches", source.reason);
  definition(record, "Applicability", source.scope);
  definition(record, "Where to look", source.locator);
  article.append(record);
  const details = element("details", undefined, "source-version");
  const metadata = element("dl", undefined, "source-info");
  definition(metadata, "Edition or identifier", source.version);
  definition(metadata, "Source access", source.rights);
  definition(metadata, "Library record SHA-256", source.digest, "mono");
  details.append(element("summary", "Source details"), metadata);
  article.append(details);
  if (source.library_text || editable) {
    const badge = status("Text in library", "released");
    badge.hidden = !source.library_text;
    article.append(badge);
    if (editable) article.append(sourceTextForm(source, badge));
  }
  return article;
}

function sourceGroups(findings, choose, editable = false) {
  const fragment = document.createDocumentFragment();
  for (const [kind, label] of Object.entries(sourceTypes)) {
    const sources = findings.filter(source => source.kind === kind);
    if (!sources.length) continue;
    const group = panel(label);
    group.classList.add("source-group");
    group.dataset.kind = kind;
    const grid = element("div", undefined, "source-grid");
    for (const source of sources) grid.append(sourceCard(source, findings.indexOf(source) + 1, choose, editable));
    group.append(grid);
    fragment.append(group);
  }
  return fragment;
}

function evidenceBrief(brief, revealAll) {
  const section = element("section", undefined, "evidence-brief");
  section.append(element("h3", "Evidence brief"));
  const items = element("dl");
  for (const item of brief.brief || []) {
    const line = element("div");
    const body = element("dd", item.text);
    for (const id of item.source_ids) {
      const index = brief.findings.findIndex(f => f.id === id);
      if (index === -1) continue;
      const source = brief.findings[index];
      const cite = button("[" + (index + 1) + "]", "source-citation", () => {
        if (revealAll) revealAll();
        byId("source-" + id)?.focus();
      });
      cite.title = source.title;
      cite.setAttribute("aria-label", "View source " + (index + 1) + ", " + source.title);
      body.append(" ", cite);
    }
    line.append(element("dt", item.label), body);
    items.append(line);
  }
  section.append(items);
  return section;
}

function referenceBrief(brief) {
  const block = element("section", undefined, "reference-brief");
  block.append(element("h2", "Pinned references"),
    element("p", modelName(brief.instrument) + " · " + brief.query, "brief-query"),
    element("p", brief.overview, "muted"));
  if (brief.requirements) block.append(element("p", brief.requirements, "findings-overview"));
  if (brief.brief?.length) block.append(evidenceBrief(brief));
  if (brief.catalog_digest) {
    const provenance = element("details", undefined, "source-version");
    const metadata = element("dl", undefined, "source-info");
    definition(metadata, "Catalog SHA-256", brief.catalog_digest, "mono");
    provenance.append(element("summary", "Catalog version used for this order"), metadata);
    block.append(provenance);
  }
  block.append(sourceGroups(brief.findings));
  return block;
}

function showReferenceLibrary(catalog, initial) {
  const page = generation;
  let request = 0;
  const form = element("form", undefined, "library-search");
  const filterLabel = element("label", "Filter models");
  const filterInput = element("input");
  filterInput.type = "search";
  filterInput.placeholder = "Model, maker or technique";
  filterLabel.append(filterInput);
  const modelLabel = element("label", "Instrument or technique");
  const select = element("select");
  select.name = "instrument";
  const techniqueLabel = id => catalog.technique_names?.[id] || id;
  function fillModels(chosen) {
    const terms = filterInput.value.trim().split(/\s+/).map(modelSearchKey).filter(Boolean);
    select.replaceChildren();
    const groups = new Map();
    for (const item of catalog.instruments) {
      const techniques = item.techniques?.length ? item.techniques : [item.technique];
      const fields = [modelName(item), ...techniques, ...techniques.map(techniqueLabel), ...(item.aliases || [])];
      const haystack = modelSearchKey(fields.join(" "));
      if (!terms.every(term => haystack.includes(term))) continue;
      const option = element("option", modelName(item));
      option.value = item.id;
      if (item.id === "all") select.append(option);
      else {
        const matched = techniques.find(id => terms.some(term => modelSearchKey(techniqueLabel(id)).includes(term)));
        const family = techniqueLabel(matched || item.technique);
        if (!groups.has(family)) {
          const group = element("optgroup"); group.label = family;
          groups.set(family, group); select.append(group);
        }
        groups.get(family).append(option);
      }
    }
    if ([...select.options].some(option => option.value === chosen)) select.value = chosen;
  }
  const initialModel = initial.get("instrument") || "all";
  fillModels(initialModel);
  if (select.value !== initialModel) select.selectedIndex = -1;
  const queryLabel = element("label", "Experiment objective", "query-field");
  const query = element("input");
  query.type = "search";
  query.name = "q";
  query.maxLength = 300;
  query.value = initial.get("q") || "";
  query.placeholder = "What do you want to measure?";
  const submit = element("button", "Find sources", "primary");
  submit.type = "submit";
  modelLabel.append(select); queryLabel.append(query);
  form.append(filterLabel, modelLabel, queryLabel, submit);
  const results = element("section", undefined, "library-results");
  results.setAttribute("aria-label", "Search results");
  const counts = catalog.counts;
  const collection = element("p", "Curated collection · " + counts.manual + " manuals · " +
    counts.procedure + " published procedures · " + counts.paper + " papers", "library-counts");
  const examples = element("div", undefined, "library-examples");
  const experimentLabel = element("label", "Browse experiments", "library-experiment");
  const experimentSelect = element("select");
  experimentLabel.append(experimentSelect);
  function fillExperiments() {
    const model = catalog.instruments.find(item => item.id === select.value);
    experimentSelect.replaceChildren(element("option", "Choose an experiment…"));
    experimentSelect.options[0].value = "";
    for (const [index, experiment] of (catalog.experiments || []).entries()) {
      if (!model || (model.scope !== "all" && !model.techniques.some(t => experiment.techniques.includes(t)))) continue;
      const option = element("option", experiment.label);
      option.value = String(index);
      option.selected = experiment.q === query.value.trim();
      experimentSelect.append(option);
    }
    experimentLabel.hidden = experimentSelect.options.length === 1;
  }
  experimentSelect.addEventListener("change", () => {
    if (!experimentSelect.value) return;
    const experiment = catalog.experiments[Number(experimentSelect.value)];
    if (select.value === "all") {
      filterInput.value = ""; fillModels(experiment.instrument);
    }
    query.value = experiment.q;
    search();
  });
  if (catalog.examples?.length) {
    examples.append(element("span", "Example searches"));
    for (const example of catalog.examples) {
      examples.append(button(example.label, "query-example", () => {
        filterInput.value = ""; fillModels(example.instrument || "all"); query.value = example.q; search();
      }));
    }
  }
  workspace.replaceChildren(heading("Reference library"), collection, form, experimentLabel, examples, results);

  async function search() {
    const revision = ++request;
    fillExperiments();
    if (!select.value) {
      results.replaceChildren(element("p", "No instrument matches that filter. Try its manufacturer or technique.", "muted"));
      results.removeAttribute("aria-busy");
      return;
    }
    notify("");
    results.replaceChildren(element("p", "Finding sources…", "muted"));
    results.setAttribute("aria-busy", "true");
    try {
      const params = new URLSearchParams({instrument: select.value, q: query.value.trim()});
      const data = await api("references/search?" + params);
      if (generation !== page || revision !== request) return;
      history.replaceState(history.state, "", "#references?" + params);
      results.replaceChildren(element("h2", "Findings for " + modelName(data.instrument)));
      if (!data.findings.length) {
        results.append(element("p", "No matching sources. Try another experiment, topic or instrument.", "muted"));
        if (data.incompatible_terms?.length) results.append(element("p", data.overview, "muted"));
        return;
      }
      results.append(element("p", data.overview, "findings-overview"));
      if (data.requirements) results.append(element("p", data.requirements, "findings-overview"));
      if (data.instrument.id === honeyGuide.instrument && data.query.toLowerCase() === honeyGuide.q.toLowerCase()) {
        const honey = element("a", "Open honey moisture analysis");
        honey.href = "#honey";
        results.append(honey);
      }
      const selected = new Map();
      const bar = element("div", undefined, "selection-bar");
      const typeFilter = element("select");
      typeFilter.setAttribute("aria-label", "Filter source type");
      for (const [value, label] of Object.entries({all: "All source types", ...sourceTypes})) {
        if (value !== "all" && !data.findings.some(f => f.kind === value)) continue;
        const option = element("option", label); option.value = value; typeFilter.append(option);
      }
      function applyFilter() {
        for (const group of results.querySelectorAll(".source-group")) {
          group.hidden = typeFilter.value !== "all" && group.dataset.kind !== typeFilter.value;
        }
      }
      typeFilter.addEventListener("change", applyFilter);
      if (data.brief?.length) results.append(evidenceBrief(data, () => {
        typeFilter.value = "all"; applyFilter();
      }));
      const canPin = Boolean(data.query?.trim());
      const count = element("span", canPin ? "0 sources selected" : "Search an objective to create an order.");
      count.setAttribute("role", "status");
      const drafting = element("input"); drafting.type = "checkbox";
      const draftLabel = element("label", "Ask the worker for a source-grounded draft");
      draftLabel.prepend(drafting);
      const pin = button("Create order with sources", "primary", async () => {
        if (pin.disabled) return;
        pin.disabled = true;
        for (const input of form.elements) input.disabled = true;
        for (const control of examples.querySelectorAll("button")) control.disabled = true;
        experimentSelect.disabled = true;
        for (const check of results.querySelectorAll("input")) check.disabled = true;
        try {
          const order = await post(drafting.checked ? "procedures/references" : "references/orders", {instrument: data.instrument.id, q: data.query,
            catalog_digest: data.catalog_digest, selections: Array.from(selected, ([id, digest]) => ({id, digest}))});
          if (generation === page && request === revision) openOrder(order.id);
        } catch (error) {
          if (generation === page && request === revision) notify(error.message, true);
        } finally {
          for (const input of form.elements) input.disabled = false;
          for (const control of examples.querySelectorAll("button")) control.disabled = false;
          experimentSelect.disabled = false;
          for (const check of results.querySelectorAll("input")) check.disabled = false;
          pin.disabled = !canPin || selected.size === 0;
        }
      });
      pin.disabled = true;
      bar.append(typeFilter, count, draftLabel, pin);
      results.append(bar);
      if (canPin) results.append(element("p", "Creating an order pins the current shared text for each selected source that has it.", "muted"));
      results.append(sourceGroups(data.findings, canPin ? (source, checked) => {
        if (checked) selected.set(source.id, source.digest);
        else selected.delete(source.id);
        count.textContent = selected.size + (selected.size === 1 ? " source selected" : " sources selected");
        pin.disabled = selected.size === 0;
      } : null, true));
    } catch (error) {
      if (generation === page && revision === request) {
        results.replaceChildren(element("p", error.message, "form-error"));
      }
    } finally {
      if (revision === request) results.removeAttribute("aria-busy");
    }
  }
  form.addEventListener("submit", event => { event.preventDefault(); search(); });
  select.addEventListener("change", search);
  filterInput.addEventListener("input", () => {
    const chosen = select.value;
    fillModels(chosen);
    if (chosen !== select.value) search();
  });
  query.addEventListener("input", () => {
    request++;
    experimentSelect.value = "";
    results.removeAttribute("aria-busy");
    results.replaceChildren(element("p", "Select Find sources to search this objective.", "muted"));
  });
  search();
}

function honeyReadingEntry(order) {
  const section = panel("Simulated refractive index readings");
  section.id = "honey-readings";
  section.tabIndex = -1;
  const form = element("form", undefined, "panel-body");
  form.append(element("p", "Enter two readings of the same simulated honey sample on the Hanna HI96800 nD20 scale at 20 °C. The supported interval is 1.4740–1.5040. An out-of-range reading withholds the estimate.", "muted"));
  const fields = element("div", undefined, "replicates honey-replicates");
  const examples = ["1.4914", "1.4916"];
  const inputs = examples.map((example, index) => {
    const label = element("label", "Reading " + (index + 1) + " (nD20)");
    const input = element("input");
    input.type = "number"; input.name = "replicate"; input.step = "0.0001";
    input.required = true; input.placeholder = example;
    label.append(input); fields.append(label);
    return input;
  });
  const fill = button("Use example readings", "secondary", () => {
    inputs.forEach((input, index) => { input.value = examples[index]; });
    formError(form, "");
  });
  const calculate = element("button", "Calculate honey moisture", "primary");
  calculate.type = "submit";
  const error = element("p", "", "form-error");
  error.hidden = true; error.setAttribute("role", "alert");
  form.append(fields, error, actions(fill, calculate));
  handleForm(form, async values => {
    const page = generation;
    const receipt = await post("honey/orders/" + encodeURIComponent(order.id) + "/run",
      {submission: order.released_submission, readings: values.getAll("replicate").map(Number)});
    if (page !== generation) return;
    await navigate();
    if (reviewer && location.hash === "#order/" + encodeURIComponent(order.id)) byId("honey-result-" + receipt.id)?.focus();
  });
  section.append(form);
  return section;
}

function honeyRuns(runs) {
  const section = panel("Saved moisture results");
  section.id = "honey-results"; section.tabIndex = -1;
  section.classList.add("space-top");
  for (const run of runs) {
    const article = element("article", undefined, "dataset panel-body");
    article.id = "honey-result-" + run.id; article.tabIndex = -1;
    article.append(element("p", run.readings.map(value => value.toFixed(4)).join(" · ") + " nD20 at 20 °C", "dataset-readings"));
    const estimated = run.status === "estimated";
    const outcome = element("div", undefined, "b12-outcome" + (estimated ? "" : " withheld"));
    if (estimated) {
      const value = element("p", run.moisture_pct.toFixed(1), "concentration");
      value.append(element("span", " g water / 100 g honey"));
      outcome.append(element("p", "Simulated honey moisture", "field-caption"), value);
    } else outcome.append(element("h3", "Moisture estimate withheld"), element("p", run.reason));
    outcome.append(element("p", "Mean refractive index at 20 °C · " + run.mean_refractive_index, "mean"));
    const trace = element("details", undefined, "result-trace");
    const metadata = element("dl", undefined, "order-meta");
    definition(metadata, "Approved source", run.work_order_id + " · submission " + run.submission);
    definition(metadata, "Written by", run.worker);
    definition(metadata, "Approved by", run.approved_by);
    definition(metadata, "Run by", run.actor + " · " + run.created_at);
    definition(metadata, "Artifact SHA-256", run.artifact_digest, "mono");
    definition(metadata, "Readings SHA-256", run.readings_digest, "mono");
    definition(metadata, "Pinned references SHA-256", run.reference_brief_digest, "mono");
    trace.append(element("summary", "Result provenance"), metadata);
    article.append(outcome, trace); section.append(article);
  }
  return section;
}

function readingEntry(order, assay) {
  const section = panel("Simulated absorbance readings");
  const body = element("div", undefined, "panel-body assay-entry");
  const form = element("form");
  const caption = element("p", "Enter three replicate readings for the same simulated vial.", "muted");
  const fields = element("div", undefined, "replicates");
  const inputs = assay.sample_readings.map((value, index) => {
    const label = element("label", "Reading " + (index + 1) + " (AU)");
    const input = element("input");
    input.type = "number";
    input.name = "replicate";
    input.step = "any";
    input.required = true;
    input.placeholder = String(value);
    label.append(input);
    fields.append(label);
    return input;
  });
  const fill = button("Use example readings", "secondary", () => {
    inputs.forEach((input, i) => { input.value = assay.sample_readings[i]; });
    formError(form, "");
  });
  const save = element("button", "Save readings", "primary");
  save.type = "submit";
  const error = element("p", "", "form-error");
  error.hidden = true;
  error.setAttribute("role", "alert");
  form.append(caption, fields, error, actions(fill, save));
  const path = "b12/orders/" + encodeURIComponent(order.id) + "/readings";
  handleForm(form, async (values) => {
    const page = generation;
    const readings = values.getAll("replicate").map(Number);
    if (readings.length !== 3 || !readings.every(Number.isFinite)) throw new Error("Enter three finite numeric readings.");
    await post(path, {readings});
    if (page !== generation) return;
    await navigate();
    if (reviewer && location.hash === "#order/" + encodeURIComponent(order.id)) {
      notify("Readings saved for " + order.id + ".");
      const next = order.status === "in_review" ? byId("latest-submission") : byId("b12-datasets");
      next?.focus();
    }
  });
  const cal = assay.calibration;
  const calibration = element("aside", undefined, "assay-calibration");
  const label = element("h3", "Pinned calibration");
  const dl = element("dl", undefined, "calibration-data");
  definition(dl, "Wavelength", cal.wavelength_nm + " nm");
  definition(dl, "Calibrated interval", cal.min_au + "–" + cal.max_au + " AU");
  definition(dl, "Slope", cal.slope_au_per_mg_l + " AU per mg/L");
  definition(dl, "Intercept", cal.intercept_au + " AU");
  calibration.append(label, dl, element("p", cal.id, "mono calibration-id"));
  body.append(form, calibration);
  section.append(body);
  return section;
}

function readingResults(order, datasets) {
  const section = panel("Saved readings and results");
  section.id = "b12-datasets";
  section.tabIndex = -1;
  section.classList.add("space-top");
  if (!datasets.length) {
    section.append(element("p", "Save three readings above to add a dataset.", "empty"));
    return section;
  }
  for (const dataset of [...datasets].sort((a,b) => b.id - a.id)) {
    const body = element("article", undefined, "dataset panel-body");
    const caption = element("div", undefined, "dataset-head");
    caption.append(element("h3", "Dataset " + dataset.id),
      element("span", dataset.actor + " · " + dataset.created_at, "dataset-byline"));
    body.append(caption, element("p", dataset.readings.join(" · ") + " AU", "dataset-readings"));
    const result = dataset.result;
    if (result) {
      const estimated = result.status === "estimated";
      const outcome = element("div", undefined, "b12-outcome" + (estimated ? "" : " withheld"));
      if (estimated) {
        const concentration = element("p", String(Number(result.concentration_mg_l.toPrecision(10))), "concentration");
        concentration.append(element("span", " mg/L"));
        outcome.append(element("p", "B12 concentration", "field-caption"), concentration);
        concentration.title = String(result.concentration_mg_l) + " mg/L";
      } else {
        outcome.append(element("h3", "Concentration withheld"), element("p", result.reason));
      }
      outcome.append(element("p", "Mean absorbance " + Number(result.mean_absorbance_au.toPrecision(10)) + " AU", "mean"));
      const trace = element("details", undefined, "result-trace");
      trace.append(element("summary", "Result provenance"));
      const dl = element("dl", undefined, "order-meta");
      definition(dl, "Approved source", order.id + " · submission " + result.submission);
      definition(dl, "Written by", result.worker);
      definition(dl, "Approved by", result.approved_by);
      definition(dl, "Calibration", result.calibration_id);
      definition(dl, "Run by", result.actor + " · " + result.created_at);
      definition(dl, "Artifact SHA-256", result.artifact_digest, "mono");
      definition(dl, "Readings SHA-256", result.readings_digest, "mono");
      trace.append(dl);
      body.append(outcome, trace);
    } else if (order.status === "released") {
      const run = button("Run analysis", "primary", async () => {
        const page = generation;
        run.disabled = true;
        try {
          await post("b12/orders/" + encodeURIComponent(order.id) + "/readings/" + encodeURIComponent(dataset.id) + "/run",
            {submission: order.released_submission});
          if (generation !== page) return;
          await navigate();
          if (reviewer && location.hash === "#order/" + encodeURIComponent(order.id)) byId("dataset-" + dataset.id)?.focus();
        } catch (error) { if (generation === page) notify(error.message, true); }
        finally { run.disabled = false; }
      });
      run.setAttribute("aria-label", "Run analysis on dataset " + dataset.id);
      body.append(run);
    } else {
      body.append(element("p", "Available to run once a reviewer releases the analysis.", "muted"));
    }
    body.id = "dataset-" + dataset.id;
    body.tabIndex = -1;
    section.append(body);
  }
  return section;
}

function examplePanel() {
  const section = panel("Example work order");
  section.classList.add("space-top");
  const body = element("div", undefined, "panel-body");
  const create = button("Create example order", "secondary", async () => {
    create.disabled = true;
    try {
      const data = await post("example", {});
      sessionChanged();
      openOrder(data.id);
    } catch (error) {
      notify(error.message, true);
    } finally { create.disabled = false; }
  });
  body.append(element("p", "Load the UV-visible spectrophotometer and B12 experiment, then open a run plan for an agent to claim.", "muted"), create);
  section.append(body);
  return section;
}

function showContext() {
  const split = element("div", undefined, "split");
  for (const kind of ["lab", "experiment"]) {
    const label = kind === "lab" ? "Lab record" : "Experiment record";
    const section = panel(label);
    const body = element("div", undefined, "panel-body");
    body.append(element("p", kind === "lab" ? "Save a revision of the instruments, limits, and reference documents." :
      "Save an experiment after importing the lab and instruments it references.", "muted"));
    const form = element("form");
    form.method = "post";
    const file = element("input");
    file.type = "file"; file.accept = ".json,application/json"; file.name = "record"; file.required = true;
    file.id = "import-" + kind;
    const fileLabel = element("label", "JSON file");
    fileLabel.htmlFor = file.id;
    const error = element("p", "", "form-error");
    error.hidden = true; error.setAttribute("role", "alert");
    const submit = element("button", "Import " + kind, "primary");
    submit.type = "submit";
    form.append(fileLabel, file, error, submit);
    handleForm(form, async (fields) => {
      // Preserve the original JSON for duplicate-field detection on the server.
      const data = await api("context/" + kind, {method: "POST", body: await fields.get("record").text()});
      sessionChanged();
      form.reset();
      notify(label + " " + data.id + " saved at revision " + data.revision + ".");
    });
    body.append(form);
    section.append(body);
    split.append(section);
  }
  workspace.replaceChildren(heading("Lab context"), split, examplePanel());
}

function copyButton(value, label) {
  return button(label, "secondary", async () => {
    try {
      await navigator.clipboard.writeText(value);
      notify("Copied to clipboard.");
    } catch {
      notify("Clipboard access is unavailable. Select and copy the text above.", true);
    }
  });
}

function memoryText(node) {
  const body = node.body || {};
  return body.text || [node.kind, ...Object.values(body).filter(value => typeof value === "string")].join(" · ");
}

function memoryFailure(error) {
  notify(error.status === 403 ? "Only a lab steward can do this." : error.message, true);
}

// A small inline form that collects a required reason or note before posting.
function reasonForm(label, submitLabel, action) {
  const form = element("form", undefined, "inline-form");
  const input = element("input");
  input.name = "reason"; input.required = true; input.maxLength = 4000;
  input.setAttribute("aria-label", label);
  const submit = element("button", submitLabel, "primary");
  submit.type = "submit";
  form.append(input, submit);
  handleForm(form, async (fields) => {
    try { await action(String(fields.get("reason")).trim()); } catch (error) { memoryFailure(error); }
  });
  return form;
}

function memoryItem(node, ...controls) {
  const item = element("li", undefined, "memory-item");
  item.append(element("p", memoryText(node)));
  if (node.label) item.append(element("p", node.label, "muted"));
  const bar = element("div", undefined, "page-actions");
  bar.append(...controls);
  item.append(bar);
  return item;
}

function memoryList(title, items, empty) {
  const section = panel(title);
  section.setAttribute("aria-label", title);
  const body = element("div", undefined, "panel-body");
  const list = element("ul", undefined, "memory-list");
  list.append(...items);
  body.append(items.length ? list : element("p", empty, "muted"));
  section.append(body);
  return {section, body};
}

function showMemory(labs, lab, overview, queue) {
  const mainHeading = heading("Lab memory", refreshButton());
  if (!lab) {
    workspace.replaceChildren(mainHeading, element("p", "Register a lab in Lab context first.", "muted"));
    return;
  }
  const picker = element("select");
  picker.id = "memory-lab";
  for (const entry of labs) {
    const option = element("option", entry.name || entry.id);
    option.value = entry.id;
    option.selected = entry.id === lab;
    picker.append(option);
  }
  picker.addEventListener("change", () => { location.hash = "#memory?lab=" + encodeURIComponent(picker.value); });
  const pickerLabel = element("label", "Lab");
  pickerLabel.htmlFor = picker.id;
  const act = async (path, payload, message) => {
    try {
      await post(path, payload);
      await navigate();
      notify(message);
    } catch (error) { memoryFailure(error); }
  };
  const node = id => "memory/nodes/" + encodeURIComponent(id);
  const sections = [];

  // A shared or built-in lab keeps memory per project: no stewards, so nothing here can be reviewed.
  const shared = Boolean(overview.shared);
  const people = memoryList("Stewards", overview.stewards.map(person => element("li", person)), shared
    ? "This lab is shared by unrelated projects, so its memory stays with each project and nobody reviews it here. Register a lab for a project to keep lab memory."
    : "No stewards yet. The first steward added can then review items.");
  const steward = element("form", undefined, "inline-form");
  const person = element("input");
  person.name = "person"; person.required = true; person.setAttribute("aria-label", "Steward name");
  const add = element("button", "Add steward", "primary");
  add.type = "submit";
  steward.append(person, add);
  handleForm(steward, fields => act("memory/labs/" + encodeURIComponent(lab) + "/stewards",
    {person: String(fields.get("person")).trim()}, "Steward added."));
  if (!shared) people.body.append(steward);
  sections.push(people.section);

  const observed = memoryList("Observed items", queue.observed.map(entry => {
    const slot = element("div");
    if (shared) return memoryItem(entry);
    return memoryItem(entry,
      button("Verify", "primary", () => act(node(entry.id) + "/promote", {}, "Item verified.")),
      button("Dismiss", "secondary", () => slot.replaceChildren(reasonForm("Reason for dismissing", "Confirm dismiss",
        reason => act(node(entry.id) + "/dismiss", {reason}, "Item dismissed.")))),
      slot);
  }), "Nothing is waiting for review.");
  sections.push(observed.section);

  const reuse = memoryList("Reuse requests", queue.reuse.map(request => {
    const slot = element("div");
    const item = element("li", undefined, "memory-item");
    const origin = request.origin_project_title ? " from " + request.origin_project_title : "";
    item.append(element("p", (request.resource_title || request.resource_id) + origin + " for " +
      (request.target_project_title || request.target_project) + ", requested by " + request.requested_by));
    item.append(element("p", request.resource_id + " · project " + request.target_project, "muted"));
    const warnings = element("ul");
    for (const warning of request.warnings) warnings.append(element("li", warning.detail || warning.code));
    const decide = (decision, label) => button(label, decision === "allow" ? "primary" : "secondary", () => slot.replaceChildren(
      reasonForm("Note for " + decision, "Confirm " + decision, note => act("memory/reuse", {
        resource_id: request.resource_id, project_id: request.target_project, decision, note}, "Reuse " + (decision === "allow" ? "allowed." : "denied.")))));
    const bar = element("div", undefined, "page-actions");
    bar.append(decide("allow", "Allow"), decide("deny", "Deny"));
    item.append(warnings, bar, slot);
    return item;
  }), "No pending reuse requests.");
  sections.push(reuse.section);

  const verified = memoryList("Verified items", queue.verified.map(entry => {
    const slot = element("div");
    if (shared) return memoryItem(entry);
    return memoryItem(entry, button("Retire", "secondary", () => slot.replaceChildren(reasonForm("Reason for retiring", "Confirm retire",
      reason => act(node(entry.id) + "/retire", {reason}, "Item retired.")))), slot);
  }), "No verified items yet.");
  sections.push(verified.section);

  const top = element("div", undefined, "page-actions");
  top.append(pickerLabel, picker);
  workspace.replaceChildren(mainHeading, top, ...sections);
}

function showAgents() {
  const endpoint = location.origin + "/mcp";
  const cmd = "codex mcp add lab-factory --url " + endpoint + " --bearer-token-env-var LAB_FACTORY_AGENT_TOKEN";
  const section = panel("Remote MCP connection");
  const body = element("div", undefined, "panel-body");
  body.append(element("h3", "Endpoint"), element("pre", endpoint, "snippet"), copyButton(endpoint, "Copy endpoint"),
    element("p", "Transport", "field-caption"), element("p", "Streamable HTTP"),
    element("p", "Agent names", "field-caption"), element("p", agentNames.length ? agentNames.join(", ") : "No agents configured."),
    element("p", "Connect with Codex", "field-caption"),
    element("p", "Set LAB_FACTORY_AGENT_TOKEN in your agent’s environment to its issued bearer token. Use the corresponding agent name as the worker when claiming and submitting."),
    element("pre", cmd, "snippet"), copyButton(cmd, "Copy command"));
  section.append(body);
  workspace.replaceChildren(heading("Agent access"), section);
}

async function navigate() {
  if (!reviewer) return;
  const request = ++generation;
  for (const modal of root.querySelectorAll("dialog[open]")) modal.close();
  const hash = location.hash.slice(1);
  const route = hash.split("?")[0];
  const isOrder = hash.startsWith("order/");
  const tab = route === "analysis/new" ? "analysis" : ["context","memory","agents","b12","honey","references","analysis"].includes(route) ? route : "orders";
  function selectTab(active) {
    for (const link of byId("nav").querySelectorAll("a")) {
      if (link.dataset.tab === active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  }
  selectTab(tab);
  notify("");
  const page = {orders:"Work orders",context:"Lab context",memory:"Lab memory",agents:"Agent access",b12:"Vitamin B12 analysis",honey:"Honey moisture analysis",analysis:"Analysis workspace",references:"Reference library"}[tab];
  document.title = page + " · Lab Factory";
  workspace.setAttribute("aria-busy","true");
  try {
    if (isOrder || tab === "orders") {
      workspace.replaceChildren(element("p", "Loading work orders…", "muted"));
      const id = isOrder ? decodeURIComponent(hash.slice(6)) : "";
      const data = isOrder ? await latestOrder(id) : await api("orders");
      if (generation !== request) return;
      if (isOrder) {
        if (isTabularOrder(data.order)) {
          selectTab("analysis");
          showTabularOrder(data, request);
          document.title = id + " · Lab Factory";
          return;
        }
        const honey = isHoneyOrder(data.order);
        const assay = data.order.kind === "analysis_app" && !honey ? await api("b12/orders/" + encodeURIComponent(id) + "/readings") : null;
        if (generation !== request) return;
        if (honey) selectTab("honey");
        else if (assay) selectTab("b12");
        else if (data.reference_brief) selectTab("references");
        showOrder(data, assay); document.title = data.order.id + " · Lab Factory";
      }
      else showOrders(data.orders);
    } else if (tab === "analysis") {
      if (route === "analysis/new") {
        const procedure = new URLSearchParams(hash.split("?")[1]).get("procedure");
        const [directory, evidence, released] = await Promise.all([api("research-projects"), api("analysis/experiments"),
          procedure ? latestOrder(procedure) : null]);
        if (released && released.order.status !== "released") throw new Error("Choose a released procedure.");
        if (generation === request) showTabularIntake(directory.projects, evidence.experiments, released?.submissions[0]);
      }
      else {
        const data = await api("analysis");
        if (generation === request) showTabularOrders(data);
      }
    } else if (tab === "b12" || tab === "honey") {
      workspace.replaceChildren(element("p", "Loading analysis orders…", "muted"));
      const data = await api(tab);
      if (generation === request) showAnalysisOrders(data, tab);
    } else if (tab === "references") {
      workspace.replaceChildren(element("p", "Opening the reference library…", "muted"));
      const catalog = await api("references");
      if (generation === request) showReferenceLibrary(catalog, new URLSearchParams(hash.slice("references?".length)));
    } else if (tab === "memory") {
      workspace.replaceChildren(element("p", "Loading lab memory…", "muted"));
      const labs = (await api("research-projects")).labs;
      const lab = new URLSearchParams(hash.split("?")[1]).get("lab") || (labs[0] && labs[0].id);
      const [overview, queue] = lab ? await Promise.all([api("memory/labs/" + encodeURIComponent(lab)),
        api("memory/labs/" + encodeURIComponent(lab) + "/queue")]) : [null, null];
      if (generation === request) showMemory(labs, lab, overview, queue);
    } else if (tab === "context") showContext();
    else showAgents();
  } catch (error) {
    if (request !== generation) return;
    notify(error.message, true);
    const back = element("a", "Back to work orders"); back.href = "#orders";
    workspace.replaceChildren(actions(refreshButton(), back));
  } finally {
    if (request === generation) workspace.removeAttribute("aria-busy");
  }
}

async function loadSession() {
  const session = await api("session");
  if (!session.reviewer) { showSignin(); return; }
  reviewer = session.reviewer;
  agentNames = Array.isArray(session.agent_names) ? session.agent_names : [];
  byId("signin").hidden = true;
  byId("loading").hidden = true;
  byId("portal-label").hidden = true;
  byId("user-name").textContent = reviewer;
  byId("logout").hidden = session.access_mode === "public";
  for (const node of [workspace,byId("nav"),byId("account")]) node.hidden = false;
  await navigate();
}

handleForm(byId("login-form"), async (fields) => {
  await post("login", {name: fields.get("name"), password: fields.get("password")});
  byId("login-form").reset();
  await loadSession();
  sessionChanged();
});
byId("logout").addEventListener("click", async () => {
  try {
    await post("logout", {});
    showSignin();
    sessionChanged();
    notify("You have signed out.");
  } catch (error) { notify(error.message, true); }
});
handleForm(byId("create-form"), async (fields) => {
  const result = await post("orders", Object.fromEntries(fields));
  byId("create-dialog").close();
  openOrder(result.id);
});
handleForm(byId("decision-form"), async (fields) => {
  const {kind, order, number, reviewer: expectedReviewer} = decision;
  const requeue = kind === "requeue";
  const payload = {[requeue ? "claim_id" : "submission"]: number, expected_reviewer: expectedReviewer};
  if (kind !== "approve") {
    payload.reason = String(fields.get("reason")).trim();
    if (!payload.reason) throw new Error(requeue ? "Enter the reason for requeue." : "Enter the reason for rejection.");
  }
  if (decision.signoffRows) {
    payload.signoffs = decision.signoffRows.flatMap(row => {
      if (!row.box.checked) return [];
      const note = row.note.value.trim();
      return [note ? {step: row.number, note} : {step: row.number}];
    });
    if (payload.signoffs.length !== decision.signoffRows.length) throw new Error("Confirm every unsourced step before approving.");
  }
  await post("orders/" + encodeURIComponent(order) + "/" + kind, payload);
  byId("decision-dialog").close();
  await navigate();
  notify(requeue ? order + " returned to the queue." :
    order + " submission " + number + (kind === "approve" ? " released." : " rejected. Order reopened."));
  if (kind === "approve" && location.hash === "#order/" + encodeURIComponent(order)) {
    (byId("tabular-run") || byId("honey-readings") || byId("b12-datasets"))?.focus();
  }
});
for (const close of root.querySelectorAll("[data-close]")) {
  close.addEventListener("click", () => close.closest("dialog").close());
}
for (const modal of root.querySelectorAll("dialog")) {
  modal.addEventListener("cancel", event => {
    if (modal.querySelector("button[type=submit]").disabled) event.preventDefault();
  });
}
root.querySelector(".skip").addEventListener("click", event => {
  event.preventDefault();
  byId("main").focus();
});
window.addEventListener("hashchange", navigate, {signal});
window.addEventListener("pageshow", event => {
  if (event.persisted) { showSignin(); loadSession().catch(error => notify(error.message, true)); }
}, {signal});
signal.addEventListener("abort", () => { generation++; reviewer = null; }, {once: true});
loadSession().catch(error => { if (!signal.aborted) { showSignin(); notify(error.message, true); } });
return navigate;
}
