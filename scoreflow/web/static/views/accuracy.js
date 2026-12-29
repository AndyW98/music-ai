import { api, el, fault, field, fileLinks, filePick, follow, formData, lead, post, select } from "/lib.js";
import { reportBody } from "/views/reports.js";

const is = (...ends) => (f) => ends.some((end) => f.name.toLowerCase().endsWith(end));

/** One command: its form, its progress and its report, in place. */
function tool(kind, title, text, button, controls, read, signal) {
  const place = el("div", { "aria-live": "polite" });
  const form = el("form", { onsubmit: async (event) => {
    event.preventDefault();
    const go = form.querySelector("button[type=submit]");
    go.disabled = true;
    try {
      const job = await follow((await post(`/api/${kind}`, read(form))).id, place, signal);
      if (job?.state === "done") place.append(...[await reportBody(job.files)].flat(), fileLinks(job.files));
    } catch (error) {
      place.replaceChildren(fault(error.message));
    }
    go.disabled = false;
  } }, controls, el("button", { type: "submit" }, button));
  return el("section", {}, el("h2", {}, title), el("p", {}, text), form, place);
}

export async function accuracyView({ query, signal }) {
  const [{ runs }, { files }] = await Promise.all([api("/api/runs"), api("/api/uploads")]);
  const made = runs.flatMap((run) => run.passes.flatMap((one) => [
    ...one.files.map((f) => ({ ...f, label: `${run.name}, ${f.name}` })),
    ...one.scores.flatMap((s) => s.files.map((f) => ({ ...f, label: `${run.name}, ${s.name}, ${f.name}` })))]));
  const performances = made.filter(is("performance.json"));
  const events = [...made.filter(is(".mid", "performance.json", "events.csv")), ...files.filter(is(".mid", ".midi", ".csv", ".json"))];
  const labels = files.filter(is(".mid", ".midi", ".csv"));
  const xml = is(".musicxml", ".xml");
  const scores = [...made.filter(xml), ...files.filter(xml)];
  const chosen = el("div", { class: "checks" }, scores.map((s) => el("label", { class: "check" },
    el("input", { type: "checkbox", value: s.path, checked: s.path === query.get("score") }), s.label || s.name)));
  return [el("h1", {}, "Accuracy"),
    lead("Compare a result with notes you know are right. Without those, nothing here can tell you how accurate a result is."),
    tool("evaluate", "Check notes", "Scores a transcription against labelled notes, in MIDI or CSV.", "Check notes", [
      field("Transcription", filePick("prediction", events, query.get("prediction"))),
      field("Correct notes", filePick("truth", labels)),
      field("Known delay, in seconds", el("input", { name: "latency_s", type: "number", step: "any", placeholder: "0" })),
      field("Score by part", select("group_by", [["", "No"], ["part", "Yes, every note is labelled"]]))], formData, signal),
    tool("benchmark", "Compare two transcriptions", "Both must come from the same recording.", "Compare transcriptions", [
      field("First", filePick("first", performances, query.get("prediction"))),
      field("Second", filePick("second", performances)),
      field("Correct notes, optional", filePick("truth", labels, null, true))], formData, signal),
    tool("compare-scores", "Check written scores", "Compares MusicXML scores with a correct one and estimates the edits needed.", "Check scores", [
      el("fieldset", {}, el("legend", {}, "Scores to check"), scores.length ? chosen : "No scores yet."),
      field("Correct score", filePick("truth", files.filter(xml)))],
    (form) => ({ truth: formData(form).truth, scores: [...chosen.querySelectorAll("input:checked")].map((b) => b.value) }), signal)];
}
