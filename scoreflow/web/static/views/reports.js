import { api, count, el, fault, fileLinks, fileText, grid, lead, markdown, when } from "/lib.js";

const KINDS = { evaluation: "Accuracy check", benchmark: "Engine comparison", scores: "Score comparison",
  engraving: "PDF test", comparison: "Audio comparison", render: "Rendered score", "detector-check": "Detector check" };

export async function reportsView() {
  const { outputs } = await api("/api/outputs");
  return [el("h1", {}, "Reports"), lead(outputs.length ? `${count(outputs.length, "report")}, newest first.`
    : "No reports yet. Check a result under Accuracy."),
  outputs.map((o) => el("article", { class: "run" }, el("header", {}, el("h2", {},
    el("a", { href: `#/report/${encodeURIComponent(o.name)}` }, KINDS[o.kind] || o.kind)), when(o.modified)),
  el("p", { class: "facts" }, o.name)))];
}

const share = (value) => (typeof value === "number" ? value.toFixed(3) : "Not scored");

function benchmark(data) {
  const line = (name, get) => [name, ...data.performances.map(get)];
  const rows = [line("Notes with pitch", (p) => p.pitched), line("Drum notes", (p) => p.drums),
    line("Tracks", (p) => p.pitched_tracks), line("Notes heard in two tracks", (p) => p.duplicates),
    line("Seconds to transcribe", (p) => p.inference_s?.toFixed(1) ?? "")];
  if (data.truth) {
    rows.push(line("F1", (p) => share(p.accuracy.onset_pitch.f1)),
      line("F1 with ends", (p) => share(p.accuracy.onset_pitch_offset?.f1)));
    if (data.performances.every((p) => p.part_aware)) rows.push(line("F1 by part", (p) => share(p.part_aware.onset_pitch.f1)));
  }
  return [el("p", {}, `The two agree with an F1 of ${share(data.agreement_f1)}. `,
    data.truth ? `Correct notes come from ${data.truth}.` : "Agreement is not accuracy, because neither is known to be right."),
  grid(["", ...data.performances.map((p, i) => `${i + 1}. ${p.engine}`)], rows)];
}

export async function reportBody(files) {
  const named = (end) => files.find((f) => f.name.endsWith(end));
  if (named("benchmark.json")) return benchmark(JSON.parse(await fileText(named("benchmark.json").path)));
  if (named(".md")) return markdown(await fileText(named(".md").path), true);
  return el("p", {}, "This folder has no readable report. Its files are listed below.");
}

export async function reportView({ parts }) {
  const found = (await api("/api/outputs")).outputs.find((o) => o.name === parts[0]);
  if (!found) return [el("h1", {}, "Report"), fault("No such report.")];
  return [el("h1", {}, KINDS[found.kind] || found.kind), el("p", { class: "facts" }, when(found.modified)),
    await reportBody(found.files), fileLinks(found.files), el("p", {}, el("a", { href: "#/reports" }, "All reports"))];
}
