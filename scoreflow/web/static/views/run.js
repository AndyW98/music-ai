import { api, clock, count, el, fault, field, fileLinks, filePick, fileText, fileURL, follow, formData, grid, lead,
  markdown, post, select, table } from "/lib.js";
import { player } from "/player.js";
import { COLOURS, pitchName, roll } from "/roll.js";
import { runLink, scoreFacts } from "/views/runs.js";

const PAGE = 100;
const seconds = (value) => (typeof value === "number" ? `${value.toFixed(1)} s` : null);
const memory = (value) => (typeof value === "number" ? `${(value / 2 ** 30).toFixed(2)} GB` : null);

export async function runView({ parts, query, signal }) {
  const [name, pass, tab = "notes"] = parts;
  const run = await api(`/api/runs/${encodeURIComponent(name)}/${encodeURIComponent(pass)}`);
  const tabs = el("nav", { class: "tabs", "aria-label": "Views of this run" }, [["notes", "Notes"], ["score", "Score"]].map(([id, text]) =>
    el("a", { href: runLink(name, pass, id), "aria-current": tab === id ? "page" : null }, text)));
  const head = [el("h1", {}, name), run.error ? null : el("p", { class: "lead" },
    `${count(run.notes, "note")} by ${run.engine} from ${run.source}`), run.error ? fault(run.error) : tabs];
  if (run.error) return [head, fileLinks(run.files)];
  return [head, tab === "score" ? await scoreTab(run, query, signal) : notesTab(run, signal)];
}

function listen(notes, signal, onTime) {
  const button = el("button", { type: "button", onclick: () => (sound.playing() ? sound.stop() : sound.play(0)) }, "Listen to the notes");
  const sound = player(notes, signal, (time) => {
    button.textContent = time === null ? "Listen to the notes" : `Stop, ${clock(time)}`;
    onTime(time);
  });
  return { button, sound };
}

/** Rubato writes its own score, which needed fewer edits than ours in tests. */
function ownScore(run, signal) {
  const file = run.files.find((f) => f.name === "rubato.musicxml");
  if (!file) return null;
  const place = el("div", { "aria-live": "polite" }), pdfs = el("div", {}, run.pdfs.length ? fileLinks(run.pdfs) : null);
  const button = el("button", { type: "button", onclick: async () => {
    button.disabled = true;
    try {
      const job = await follow((await post("/api/engrave", { score: file.path })).id, place, signal);
      if (job?.state === "done") pdfs.append(fileLinks(job.files));
    } catch (error) { place.replaceChildren(fault(error.message)); }
    button.disabled = false;
  } }, "Make a PDF");
  return el("section", { class: "own" }, el("h2", {}, "Rubato's own score"),
    el("p", {}, "Start with this one. In our piano tests it needed fewer corrections than the score that Scoreflow writes from the same notes."),
    el("div", { class: "row" }, el("a", { class: "button", href: fileURL(file.path, true) }, "Download MusicXML"), button), pdfs, place);
}

function notesTab(run, signal) {
  const drums = new Set(run.tracks.filter((t) => t.is_drum).map((t) => t.track));
  const names = new Map(run.tracks.map((t) => [t.track, t.part]));
  const words = run.settings?.words || [];
  const asked = (part) => words.some((word) => part.toLowerCase().includes(word));
  const length = Math.max(run.rows.reduce((most, r) => Math.max(most, r[3]), 0), 0.1);
  const view = roll(run.rows, run.tracks, length, signal, (time) => sound.sound.play(time));
  const played = run.rows.map(([, track, start, end, pitch, velocity]) => ({ start, end, pitch, velocity, drum: drums.has(track) }));
  const sound = listen(played, signal, (time) => view.at(time));
  const original = run.settings?.form?.audio;
  const recording = original ? el("audio", { controls: true, preload: "none", src: fileURL(original), "aria-label": "Original recording" }) : null;
  recording?.addEventListener("error", () => recording.remove());

  const place = el("div", {});
  let page = 0;
  function showTable() {
    const rows = run.rows.filter((r) => view.shown(r[1]));
    const pages = Math.max(1, Math.ceil(rows.length / PAGE));
    page = Math.min(Math.max(page, 0), pages - 1);
    const move = (by, text, off) => el("button", { type: "button", class: "quiet", disabled: off, onclick: () => { page += by; showTable(); } }, text);
    place.replaceChildren(grid(["Id", "Part", "Pitch", "Start", "End", "Velocity"], rows.slice(page * PAGE, (page + 1) * PAGE).map(
      ([id, track, start, end, pitch, velocity]) => [id, names.get(track), drums.has(track) ? `Drum ${pitch}` : pitchName(pitch),
        start.toFixed(3), end.toFixed(3), velocity])),
    el("div", { class: "row" }, move(-1, "Previous", page === 0), el("span", {}, `Page ${page + 1} of ${pages}`), move(1, "Next", page >= pages - 1)));
  }
  showTable();

  const parts = el("div", { class: "scroll" }, el("table", {}, el("thead", {}, el("tr", {}, ["Show", "Part", "Notes", "Range"].map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, run.tracks.map((t) => el("tr", {},
      el("td", {}, el("input", { type: "checkbox", checked: true, "aria-label": `Show ${t.part}`,
        onchange: (event) => { view.visible(t.track, event.target.checked); page = 0; showTable(); } })),
      el("td", {}, el("span", { class: "swatch" }), t.part, asked(t.part) ? el("strong", {}, " (you ticked this)") : null),
      el("td", {}, t.notes.toLocaleString()), el("td", {}, t.is_drum ? "Percussion" : `${pitchName(t.low)} to ${pitchName(t.high)}`))))));
  parts.querySelectorAll(".swatch").forEach((s, i) => { s.style.background = COLOURS[run.tracks[i].track % COLOURS.length]; });

  const f = run.facts, o = f.original;
  return [ownScore(run, signal),
    el("section", {}, el("div", { class: "row" }, sound.button, recording), view.node),
    el("section", {}, el("h2", {}, "Parts"), words.length && run.tracks.length > 1 && !run.tracks.some((t) => asked(t.part))
      ? el("p", { class: "note" }, "No part carries the name of an instrument you ticked.") : null, parts),
    el("details", {}, el("summary", {}, "All notes"), place),
    el("details", {}, el("summary", {}, "How it was made"), table(null, [
      ["Engine", `${run.engine} ${f.version || ""}`], ["Ran on", run.device], f.fallback_reason ? ["Moved to CPU because", f.fallback_reason] : null,
      ["Recording length", seconds(run.duration_s)], o && (o.start_s || run.source !== o.name) ? ["Excerpt", `${seconds(o.start_s)} to ${seconds(o.end_s)} of ${o.name}`] : null,
      ["Loading the model", seconds(f.load_s)], ["Transcribing", seconds(f.inference_s)], ["Peak memory", memory(f.peak_process_bytes)],
      ["Peak GPU memory", memory(f.peak_cuda_bytes)], f.separation ? ["Separated stems", f.separation.sha256 ? Object.keys(f.separation.sha256).join(", ") : "Yes"] : null,
      ...Object.entries(run.info).map(([k, v]) => [k.replaceAll("_", " "), String(v)])].filter((row) => row && row[1]))),
    el("h2", {}, "Files"), fileLinks(run.files),
    el("p", {}, el("a", { href: `#/accuracy?prediction=${encodeURIComponent(run.files.find((x) => x.name === "performance.json").path)}` }, "Check these notes against correct ones"))];
}

function readCSV(text) {
  // events.csv quotes a cell only when it holds a comma, quote or line break.
  return text.trim().split(/\r?\n/).map((line) => [...`${line},`.matchAll(/("(?:[^"]|"")*"|[^,]*),/g)]
    .map((m) => m[1].replace(/^"|"$/g, "").replaceAll('""', '"')));
}

/** One written score: page, checks by ear, sound and files. */
async function showScore(score, signal, reuse) {
  const file = (end) => score.files.find((f) => f.name === end);
  if (score.error) return [fault(score.error), fileLinks(score.files)];
  const rows = readCSV(await fileText(file("events.csv").path));
  const at = Object.fromEntries(rows[0].map((h, i) => [h, i]));
  const notes = rows.slice(1).map((r) => ({ start: Number(r[at.time_s]), end: Number(r[at.time_s]) + Number(r[at.duration_s]), pitch: Number(r[at.pitch]), velocity: 80 }));
  const pdf = file("score.pdf");
  const lazy = (title, make) => {
    const node = el("details", {}, el("summary", {}, title));
    node.addEventListener("toggle", async () => {
      if (node.open && node.children.length === 1) {
        try { node.append(await make()); } catch (error) { node.append(fault(error.message)); }
      }
    });
    return node;
  };
  return [
    score.review.length ? el("section", { class: "own" }, el("h3", {}, "Check by ear"), el("ul", {}, score.review.map((r) => el("li", {}, r))),
      el("button", { type: "button", class: "quiet", onclick: reuse }, "Copy these estimates into the form")) : null,
    el("div", { class: "row" }, listen(notes, signal, () => {}).button),
    pdf ? el("iframe", { class: "pdf", src: fileURL(pdf.path), title: `Pages of ${score.name}` }) : null,
    fileLinks(score.files),
    lazy("Report", async () => markdown(await fileText(file("report.md").path), true)),
    lazy("Written notes", async () => {
      const box = grid(rows[0], rows.slice(1, 501));
      return rows.length > 501 ? el("div", {}, el("p", {}, "The first 500 notes. Download events.csv for all."), box) : box;
    }),
    lazy("MusicXML", async () => {
      const lines = (await fileText(file("score.musicxml").path)).replaceAll("><", ">\n<").split("\n");
      return el("pre", { class: "xml", tabindex: "0" }, lines.slice(0, 1500).flatMap((line) =>
        [...line.split(/(<[^>]*>)/).filter(Boolean).map((p) => (p.startsWith("<") ? el("span", {}, p) : p)), "\n"]),
      lines.length > 1500 ? "The rest is in the file." : null);
    })];
}

async function scoreTab(run, query, signal) {
  const performance = run.files.find((f) => f.name === "performance.json").path;
  const uploads = (await api("/api/uploads")).files;
  const [catalogue, setup] = await Promise.all([api("/api/interview"), api("/api/settings")]);
  const scores = [...run.scores].reverse();
  const last = scores.find((s) => !s.error);
  const known = run.settings?.score || {};
  const input = (name, hint, type = "text") => el("input", { name, type, step: type === "number" ? "any" : null, placeholder: hint ?? "Estimated", autocomplete: "off" });
  const place = el("div", { "aria-live": "polite" }), shown = el("div", {});
  const button = el("button", { type: "submit" }, "Write the score");
  const layout = known.layout || (run.engine === "rubato" ? "piano" : "parts");
  const form = el("form", { class: "settings", onsubmit: async (event) => {
    event.preventDefault();
    button.disabled = true;
    try {
      const job = await follow((await post("/api/score", { ...formData(form), performance })).id, place, signal);
      if (job?.state === "done") {
        const made = job.folder.split("/").pop();
        const fresh = await api(`/api/runs/${encodeURIComponent(run.run)}/${run.name}`);
        scores.splice(0, scores.length, ...[...fresh.scores].reverse());
        await open(made);
      }
    } catch (error) { place.replaceChildren(fault(error.message)); }
    button.disabled = false;
  } },
  el("div", { class: "row" }, field("Title", input("title", "performance")),
    field("Staves", select("layout", [["parts", "One per part"], ["piano", "Piano, two hands"]], layout), layout === "piano" ? null : "Piano merges every part into one."),
    field("PDF", select("engrave", [["pdf", "Make one with MuseScore"], ["none", "No PDF"]], "pdf"))),
  el("div", { class: "row" }, field("Tempo, in quarter notes per minute", input("qpm", null, "number")),
    field("First downbeat, in seconds", input("phase_s", null, "number")),
    field("Time signature", select("meter", [["", "Estimated"], ...catalogue.meters.filter((m) => !m.reason).map((m) => m.name)], known.meter || "")),
    field("Key", select("key", [["", "Estimated"], ...catalogue.keys.flat()], known.key || ""))),
  el("details", {}, el("summary", {}, "More options"), el("div", { class: "row" },
    field("Tempo changes", select("tempo", [["auto", "Follow when it fits better"], ["follow", "Always follow"], ["steady", "Keep one tempo"]])),
    field("Beat analysis", select("beat_tracker", [["auto", "Audio + MIDI (default)"], ["dsp", "Audio DSP"], ["midi", "Notes only"], ["beat-this", "Beat This! (if installed)"]])),
    field("Automatic quantization", select("quantizer", [["context", "Use nearby notes"], ["legacy", "Legacy rounding"]])),
    field("Shortest note", select("grid", [["auto", "Estimated"], ["1", "Quarter"], ["1/2", "Eighth"], ["1/4", "Sixteenth"], ["1/8", "Thirty-second"], ["1/3", "Eighth triplet"]])),
    field("Pickup, in quarters", input("pickup_q")),
    field("PDF time limit, in seconds", input("engrave_timeout", "120", "number"))),
  field("Tapped beats, CSV", filePick("beats", uploads.filter((f) => f.name.endsWith(".csv")), null, true), "For sudden tempo changes and pauses. One time_s per quarter note, optional downbeat 0 or 1."),
  el("label", { class: "check" }, el("input", { type: "checkbox", name: "reduce" }), "Simplify to one voice per staff")),
  el("p", {}, button));

  const picker = el("div", { class: "tabs small" });
  async function open(name) {
    const score = scores.find((s) => s.name === name) || scores[0];
    if (!score) return;
    picker.replaceChildren(...scores.map((s) => el("button", { type: "button", "aria-pressed": String(s === score), onclick: () => open(s.name) }, s.name)));
    const reuse = () => {
      const f = form.elements;
      f.qpm.value = Math.round(score.qpm * 100) / 100;
      f.phase_s.value = Math.round(score.phase_s * 1000) / 1000;
      f.meter.value = score.meter;
      f.key.value = score.key;
      form.scrollIntoView();
      f.qpm.focus({ preventScroll: true });
    };
    shown.replaceChildren(...[el("h2", {}, score.name), el("p", { class: "facts" }, scoreFacts(score)), await showScore(score, signal, reuse)].flat(Infinity).filter(Boolean));
  }
  if (last || scores.length) await open(query.get("score") || scores[0].name);
  return [run.files.some((f) => f.name === "rubato.musicxml") ? el("p", { class: "note" }, "Rubato already wrote a score for this run. ",
    el("a", { href: runLink(run.run, run.name) }, "See it with the notes")) : null,
  el("section", {}, el("h2", {}, "Write a score"), lead("Leave a box alone to let Scoreflow estimate it."), form, place),
  el("section", {}, picker, shown)];
}
