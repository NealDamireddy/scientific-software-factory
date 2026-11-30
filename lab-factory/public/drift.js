"use strict";

function driftStatus(state) {
  return {open: "Queued for author", in_progress: "Authoring", needs_input: "Waiting for your answer",
    ready: "App ready"}[state] || state;
}

function showDriftRequest(experiments) {
  const form = element("form", undefined, "panel-body tabular-form");
  const project = analysisInput("Research project", "project", "select");
  project.input.add(new Option("Stage alignment · saved simulated configurations", "archive"));
  for (const [index, exp] of experiments.entries()) project.input.add(new Option(exp.lab.name + " · " + exp.title, String(index)));
  const docs = element("div");
  project.input.addEventListener("change", () => {
    docs.replaceChildren();
    if (project.input.value === "archive") return;
    const exp = experiments[Number(project.input.value)];
    for (const [scope, records] of [["lab",exp.lab.documents],["experiment",exp.documents]]) {
      for (const record of records) {
        const label = element("label");
        const input = element("input");
        input.type = "checkbox"; input.name = scope; input.value = record.id;
        label.append(input, " Include " + scope + " document · " + record.title);
        docs.append(label, element("br"));
      }
    }
  });
  const objective = analysisInput("What would you like to plot?", "objective", "textarea");
  objective.input.placeholder = "Build a drift plot across my stage runs.";
  objective.input.maxLength = 4000;
  const requestId = crypto.randomUUID();
  form.append(project.label, docs, objective.label, analysisError(), analysisSubmit("Ask the worker"));
  handleForm(form, async values => {
    let source = "stage-example";
    if (project.input.value !== "archive") {
      const exp = experiments[Number(project.input.value)];
      source = {experiment_id:exp.id, lab_revision:exp.lab.revision, experiment_revision:exp.revision,
        lab_document_ids:values.getAll("lab"), experiment_document_ids:values.getAll("experiment")};
    }
    const reply = await post("analysis/drift", {request_id:requestId, objective:objective.input.value, project:source});
    if (form.isConnected) location.hash = "#analysis/drift/" + reply.id;
  });
  const box = panel("Request");
  box.append(form);
  workspace.replaceChildren(analysisLink("← Analysis workspace", "#analysis"), heading("Request a drift plot"), box);
}

function showDriftDetail(data, generationAtLoad) {
  const path = "analysis/drift/" + encodeURIComponent(data.id);
  const body = element("div", undefined, "panel-body");
  body.append(element("p", data.objective), element("strong", driftStatus(data.status)));
  const options = element("ol");
  for (const snapshot of data.contexts) {
    const instruments = snapshot.lab.instruments.map(i => i.name + " · " + i.model + " · firmware " + i.firmware);
    const fields = snapshot.stage_calibration;
    const calibration = fields ? " · " + fields.origin_mm + " mm origin · " +
      (fields.reading_unit === "ticks" ? fields.ticks_per_mm + " ticks/mm" : fields.reading_unit || "export mode unknown") : "";
    options.append(element("li", snapshot.experiment.title + " · " + instruments.join(", ") + calibration));
  }
  body.append(element("h3", "Project configurations"), options);
  for (const entry of data.history) {
    body.append(element("p", entry.submission.summary));
    if (entry.submission.question) body.append(element("h3", entry.submission.question));
    if (entry.answer) body.append(element("p", entry.answered_by + " · " + entry.answer));
  }
  if (data.status === "needs_input") {
    const form = element("form");
    const answer = analysisInput("Your answer", "answer", "textarea");
    answer.input.maxLength = 6000;
    form.append(answer.label, analysisError(), analysisSubmit("Continue building"));
    handleForm(form, async () => {
      await post(path + "/answers", {turn:data.turn, answer:answer.input.value});
      if (form.isConnected) await navigate();
    });
    body.append(form);
  } else if (data.status === "ready") {
    const download = analysisLink("Download the offline plot app", "/api/" + path + "/app");
    download.download = "drift-plot.html";
    body.append(download, analysisDetails("Review the plotting recipe",
      element("pre", JSON.stringify(data.history.at(-1).submission, null, 2), "rendered")),
      element("p", "App SHA-256 · " + data.artifact_digest, "mono"));
  } else {
    setTimeout(() => { if (generation === generationAtLoad) navigate(); }, 3000);
  }
  body.append(analysisDetails("Pinned project records", element("pre", JSON.stringify(data.contexts,null,2), "rendered")));
  const box = panel("Conversation"); box.append(body);
  workspace.replaceChildren(analysisLink("← Analysis workspace", "#analysis"), heading("Drift plot", refreshButton()), box);
}
