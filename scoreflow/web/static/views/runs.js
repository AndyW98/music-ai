import { api, clock, count, el, fault, fileLinks, lead, when } from "/lib.js";
import { sketch } from "/roll.js";

export const runLink = (run, pass, tab = "notes") => `#/run/${encodeURIComponent(run)}/${pass}/${tab}`;

export function scoreFacts(score) {
  return [score.qpm && `${Math.round(score.qpm)} BPM${score.tempo_followed ? " on average" : ""}`, score.meter,
    score.key, score.bars && count(score.bars, "bar")].filter(Boolean).join(", ");
}

function showPass(run, one, alone) {
  const facts = one.error ? null : [one.engine, count(one.notes, "note"),
    clock(one.duration_s) && `${clock(one.duration_s)} long`,
    one.parts.length > 6 ? count(one.parts.length, "part") : one.parts.join(", ")].filter(Boolean).join("; ");
  return el("div", {},
    alone ? null : el("p", {}, el("strong", {}, one.name)),
    one.error ? fault(one.error) : [el("p", { class: "facts" }, facts),
      one.sketch.length ? sketch(one.sketch) : null,
      el("p", { class: "row" }, el("a", { class: "button", href: runLink(run.name, one.name) }, "See the notes"),
        el("a", { class: "button quiet", href: runLink(run.name, one.name, "score") },
          one.scores.length ? "See the scores" : "Write a score"))],
    [...one.scores].reverse().map((score) => el("div", { class: "score" },
      el("p", {}, el("strong", {}, score.name), score.error ? null : ` ${scoreFacts(score)}`),
      score.error ? fault(score.error) : null, fileLinks(score.files))));
}

function showRun(run) {
  const again = run.settings && !run.running;
  return el("article", { class: "run" },
    el("header", {}, el("h2", {}, run.name), run.modified ? when(run.modified) : null),
    run.error ? fault(run.error) : null,
    run.passes.map((one) => showPass(run, one, run.passes.length === 1)),
    run.running ? el("p", { class: "facts" }, "Working on this now. ", el("a", { href: "#/activity" }, "See its progress"))
      : run.passes.length ? null : el("p", { class: "facts" },
        "No finished transcription here. The run stopped early, or the folder holds other files. "),
    run.incomplete && again ? el("p", {}, el("a", { class: "button quiet",
      href: `#/new?again=${encodeURIComponent(run.name)}` }, "Try again")) : null);
}

export async function runsView() {
  const { runs } = await api("/api/runs");
  return [el("h1", {}, "Runs"), runs.length
    ? [lead(`${count(runs.length, "folder")} in runs, newest first.`), runs.map(showRun)]
    : [lead("No transcriptions yet."), el("a", { class: "button", href: "#/new" }, "Transcribe a recording")]];
}
