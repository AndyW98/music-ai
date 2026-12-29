"use strict";

const main = document.getElementById("main");

/** Build an element. Text always goes in as text, never as HTML. */
function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value !== null && value !== false) node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined));
  return node;
}

async function api(path) {
  let response;
  try {
    response = await fetch(path);
  } catch {
    throw new Error("The Scoreflow server is not answering. Start it again and use the new link.");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

const count = (n, noun) => `${n.toLocaleString()} ${noun}${n === 1 ? "" : "s"}`;
const fault = (text) => el("p", { class: "fault", role: "alert" }, text);

function clock(seconds) {
  if (typeof seconds !== "number") return null;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

function fileLinks(files) {
  return el("ul", { class: "links" }, files.map((file) => {
    const pdf = file.name.endsWith(".pdf");
    const address = `/api/file?path=${encodeURIComponent(file.path)}${pdf ? "" : "&download=1"}`;
    return el("li", {}, el("a", { href: address, target: pdf ? "_blank" : null,
      "aria-label": `${pdf ? "Open" : "Download"} ${file.name}` }, file.name));
  }));
}

/** The run's own notes over five staff lines, so a take is recognised by its shape. */
function sketch(points) {
  const NS = "http://www.w3.org/2000/svg";
  const draw = (tag, attributes) => {
    const node = document.createElementNS(NS, tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    return node;
  };
  const pitches = points.map((point) => point[1]);
  const low = Math.min(...pitches), high = Math.max(...pitches);
  const svg = draw("svg", { class: "sketch", viewBox: "0 0 1000 100", preserveAspectRatio: "none",
    role: "img", "aria-label": `Outline of the notes, from MIDI pitch ${low} to ${high}` });
  for (let i = 0; i < 5; i++) {
    svg.append(draw("line", { x1: 0, x2: 1000, y1: 22 + 14 * i, y2: 22 + 14 * i }));
  }
  const y = (pitch) => (high === low ? 50 : 94 - 88 * (pitch - low) / (high - low));
  svg.append(draw("path", { d: points.map(([x, pitch]) =>
    `M${(5 + x * 985).toFixed(1)} ${y(pitch).toFixed(1)}h4`).join("") }));
  return svg;
}

function showScore(score) {
  const facts = score.error ? null : [score.qpm && `${Math.round(score.qpm)} BPM`, score.meter,
    score.key, score.bars && count(score.bars, "bar")].filter(Boolean).join(", ");
  const review = score.review || [];
  return el("div", { class: "score" },
    el("p", {}, el("strong", {}, score.name), facts ? ` ${facts}` : ""),
    score.error ? fault(score.error) : null,
    fileLinks(score.files),
    review.length ? el("details", {}, el("summary", {}, `${count(review.length, "thing")} to check by ear`),
      el("ul", {}, review.map((item) => el("li", {}, item)))) : null);
}

function showPass(one, alone) {
  const facts = one.error ? null : [one.engine, count(one.notes, "note"),
    clock(one.duration_s) && `${clock(one.duration_s)} long`,
    one.parts.length > 6 ? count(one.parts.length, "part") : one.parts.join(", ")]
    .filter(Boolean).join("; ");
  return el("div", {},
    alone ? null : el("p", {}, el("strong", {}, one.name)),
    one.error ? fault(one.error) : el("p", { class: "facts" }, facts),
    one.sketch && one.sketch.length ? sketch(one.sketch) : null,
    fileLinks(one.files), [...one.scores].reverse().map(showScore));
}

function showRun(run) {
  const when = new Date(run.modified * 1000);
  return el("article", { class: "run" },
    el("header", {}, el("h2", {}, run.name), run.modified ? el("time", { datetime: when.toISOString() },
      when.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })) : null),
    run.error ? fault(run.error) : null,
    run.passes.length ? run.passes.map((one) => showPass(one, run.passes.length === 1))
      : el("p", { class: "facts" }, "No finished transcription here. The run stopped early, or the " +
        "folder holds other files. Use a new name to try again."));
}

async function runsView() {
  const { runs } = await api("/api/runs");
  if (!runs.length) {
    return [el("h1", {}, "Runs"), el("p", { class: "lead" },
      "No transcriptions yet. Start one from a terminal, then reload this page."),
    el("p", {}, el("code", {}, "python -m scoreflow transcribe take.wav --run my-take --engine basic-pitch"))];
  }
  return [el("h1", {}, "Runs"),
    el("p", { class: "lead" }, `${count(runs.length, "folder")} in runs, newest first.`),
    runs.map(showRun)];
}

function table(caption, rows) {
  return [el("h2", {}, caption), el("table", {}, el("tbody", {}, rows.map(([name, value, bad]) =>
    el("tr", {}, el("th", { scope: "row" }, name), el("td", { class: bad ? "fault" : null }, value)))))];
}

const REQUIRED = ["numpy", "scipy", "soundfile", "pyloudnorm", "mir_eval", "pretty_midi"];

function report(info) {
  const packages = Object.keys(info.packages).filter((name) => !REQUIRED.includes(name));
  const models = Object.entries(info.models_sha256);
  const device = info.device.selected === "cuda" ? `GPU, ${info.device.gpu}`
    : `CPU${info.device.reason ? ` (${info.device.reason})` : ""}`;
  return [
    info.errors.length ? el("ul", { class: "fault", role: "alert" }, info.errors.map((e) => el("li", {}, e)))
      : el("p", {}, "Scoring and evaluation are ready."),
    table("Tools", [["Python", info.python], ["Runs on", device],
      ["MuseScore, for PDF", info.musescore || "Not found. Scores still come as MusicXML and MIDI."],
      ["FFmpeg", info.ffmpeg || "Not found. Only needed to convert audio."],
      ...(info.pdf ? [["PDF test", `Worked, ${info.pdf}`]] : [])]),
    table("Transcription engines and their libraries", [
      ...packages.map((name) => [name, info.packages[name] || "Not installed"]),
      ["rubato", "Runs in its own environment, which this page cannot check yet."]]),
    table("Required packages", REQUIRED.map((name) =>
      [name, info.packages[name] || "Missing", !info.packages[name]])),
    models.length ? table("Model files", models.map(([name, hash]) => [name, el("code", {}, hash)])) : null,
  ];
}

async function setupView() {
  const result = el("div", { "aria-live": "polite" });
  const button = el("button", {}, "Check setup");
  const form = el("form", {},
    el("label", {}, "Device", el("select", { name: "device" },
      [["auto", "Automatic"], ["cpu", "CPU"], ["cuda", "GPU (CUDA)"]].map(([value, text]) =>
        el("option", { value }, text)))),
    el("label", { class: "wide" }, "Models folder, optional", el("input", { name: "models_dir",
      autocomplete: "off", spellcheck: "false" })),
    el("label", {}, "PDF", el("select", { name: "probe_pdf" }, el("option", { value: "0" }, "Find MuseScore"),
      el("option", { value: "1" }, "Make a test PDF"))),
    button);
  async function check(event) {
    if (event) event.preventDefault();
    button.disabled = true;
    result.replaceChildren(el("p", {}, "Checking. This can take a while with large model files."));
    try {
      result.replaceChildren(...report(await api(`/api/doctor?${new URLSearchParams(new FormData(form))}`))
        .flat().filter(Boolean));
    } catch (error) {
      result.replaceChildren(fault(error.message));
    }
    button.disabled = false;
  }
  form.addEventListener("submit", check);
  check();
  return [el("h1", {}, "Setup"), el("p", { class: "lead" },
    "What this computer has ready. Nothing is downloaded. A test PDF is saved in outputs."), form, result];
}

const views = { "#/runs": runsView, "#/setup": setupView };
let latest = 0;

async function show(moved) {
  const mine = ++latest;
  const address = views[location.hash] ? location.hash : "#/runs";
  for (const link of document.querySelectorAll(".side nav a")) {
    if (link.getAttribute("href") === address) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  let content;
  try {
    content = await views[address]();
  } catch (error) {
    content = [fault(error.message)];
  }
  if (mine !== latest) return; // the person has moved on
  main.replaceChildren(...content.flat(Infinity).filter(Boolean));
  document.title = `${address === "#/setup" ? "Setup" : "Runs"} | Scoreflow`;
  if (moved) {
    main.focus({ preventScroll: true });
    scrollTo(0, 0);
  }
}

// "#main" is the skip link, not a section.
addEventListener("hashchange", () => { if (location.hash !== "#main") show(true); });
show(false);
api("/api/state").then((state) => {
  document.getElementById("where").textContent = state.root;
}).catch(() => {});
