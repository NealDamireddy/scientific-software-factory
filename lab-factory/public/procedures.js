// Procedure orders use the same signed-in reviewer and numbered submission view as other artifacts.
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

function showProcedures(data) {
  workspace.replaceChildren(heading("Procedure drafting", refreshButton()));
  const intake = panel("Draft from a saved experiment");
  if (data.experiments.length) {
    const select = element("select");
    select.id = "draft-experiment";
    const label = element("label", "Experiment");
    label.htmlFor = select.id;
    for (const experiment of data.experiments) {
      const option = element("option", experiment.title + " · " + experiment.id);
      option.value = experiment.id;
      select.append(option);
    }
    const goal = element("p");
    const update = () => { goal.textContent = data.experiments[select.selectedIndex].goal; };
    select.addEventListener("change", update);
    update();
    const form = draftForm("Start procedure draft", () => post("procedures", {experiment_id: select.value}));
    form.prepend(label, select, goal);
    intake.append(form);
  } else {
    const body = element("div", undefined, "details-content");
    const link = element("a", "Add lab and experiment context");
    link.href = "#context";
    body.append(element("p", "Save an experiment with a goal, instruments and method documents to start drafting."), link);
    intake.append(body);
  }
  const library = element("a", "Choose sources from the reference library");
  library.href = "#references";
  intake.append(actions(library));
  workspace.append(intake);
  const demo = panel("B12 teaching demo");
  const demoForm = draftForm("Open the walkthrough", () => post("procedures", {demo: true}));
  demoForm.prepend(element("p", "See a missing wavelength stop a simulated draft. Add the example method to inspect the cited steps before review."));
  demo.append(demoForm);
  workspace.append(demo);
  if (data.orders.length) {
    const history = panel("Procedure drafts");
    const list = element("ul");
    for (const order of data.orders) {
      const item = element("li");
      item.append(linkToOrder(order.id), document.createTextNode(" · " + order.objective + " · " + statuses[order.status]));
      list.append(item);
    }
    history.append(list);
    workspace.append(history);
  }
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
  const form = draftForm(draft.demo ? "Add example method and redraft" : "Save source and start a new draft", () =>
    post("procedures/" + encodeURIComponent(order.id) + "/source", {title: title.value, text: text.value}));
  const fields = [element("p", question)];
  if (!draft.demo) {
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
