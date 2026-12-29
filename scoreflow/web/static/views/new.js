import { api, clock, el, fault, field, fileURL, follow, formData, lead, post, select, upload } from "/lib.js";

const KEEP = "scoreflow-new";
const fresh = () => ({ audio: null, name: "", start_s: "", end_s: "", engineForm: false, answers: {}, form: {} });

function remembered() {
  try { return { ...fresh(), ...JSON.parse(sessionStorage.getItem(KEEP)) }; } catch { return fresh(); }
}

/** Answers saved before several instruments could be ticked. */
function current({ instrument, present, ...answers }) {
  const old = { multi: ["everything"], "piano-vocals": ["piano", "vocals"] };
  return instrument ? { ...answers, instruments: old[instrument] || [instrument] } : answers;
}

/** Radio buttons, or checkboxes when the value is a list. Unavailable choices stay visible with the reason. */
function question(title, name, choices, value, onPick) {
  const several = Array.isArray(value);
  return el("fieldset", {}, el("legend", {}, title), el("div", { class: "choices" }, choices.map((choice) =>
    el("label", { class: choice.reason ? "choice off" : "choice" },
      el("input", { type: several ? "checkbox" : "radio", name, value: choice.id,
        checked: several ? value.includes(choice.id) : choice.id === value,
        disabled: Boolean(choice.reason), onchange: (event) => onPick(choice.id, event.target.checked) }),
      el("span", {}, choice.name, choice.reason ? el("small", {}, choice.reason) : null)))));
}

/** The recording as peaks. Drag across it to choose an excerpt. */
function waveform(info, state, changed) {
  const canvas = el("canvas", { class: "wave", role: "img", "aria-label": "Waveform. Set the excerpt with the boxes below." });
  const draw = () => {
    const width = canvas.width = canvas.clientWidth * 2 || 1600, height = canvas.height = 180;
    const c = canvas.getContext("2d");
    const from = (Number(state.start_s) || 0) / info.duration_s, to = (Number(state.end_s) || info.duration_s) / info.duration_s;
    const loudest = Math.max(...info.peaks, 0.001);
    info.peaks.forEach((value, i) => {
      const peak = 0.95 * value / loudest;
      const x = i / info.peaks.length;
      c.fillStyle = x >= from && x <= to ? "#ffffff" : "rgba(255, 255, 255, 0.4)";
      c.fillRect(x * width, height / 2 - peak * height / 2, Math.max(1, width / info.peaks.length - 0.5), Math.max(2, peak * height));
    });
  };
  let first = null;
  const at = (event) => Math.min(Math.max(event.offsetX / canvas.clientWidth, 0), 1) * info.duration_s;
  canvas.addEventListener("pointerdown", (event) => { first = at(event); canvas.setPointerCapture(event.pointerId); });
  canvas.addEventListener("pointermove", (event) => {
    if (first === null || Math.abs(at(event) - first) < info.duration_s / 200) return;
    state.start_s = Math.min(first, at(event)).toFixed(2);
    state.end_s = Math.max(first, at(event)).toFixed(2);
    changed();
  });
  canvas.addEventListener("pointerup", () => { first = null; });
  requestAnimationFrame(draw);
  return { canvas, draw };
}

export async function newView({ query, signal }) {
  const [catalogue, server, uploads] = await Promise.all(
    [api("/api/interview"), api("/api/state"), api("/api/uploads")]);
  // Labels and scores are uploaded for the accuracy checks; they are not recordings.
  const recordings = uploads.files.filter((f) => !/\.(midi?|csv|json|musicxml|xml|mxl)$/i.test(f.name));
  const state = remembered();
  state.answers = current(state.answers);
  if (query.get("again")) {
    const { runs } = await api("/api/runs");
    const old = runs.find((r) => r.name === query.get("again"))?.settings;
    if (old) {
      const { audio, run, start_s, end_s, answers, score, words, ...form } = old.form;
      Object.assign(state, fresh(), { audio, name: run, start_s: start_s || "", end_s: end_s || "",
        answers: current(answers || {}), engineForm: !answers, form });
    }
  }
  const save = () => { if (!signal.aborted) sessionStorage.setItem(KEEP, JSON.stringify(state)); };
  // Studio can take seconds to answer, so ask only when someone wants it, and once.
  let studio = null, asking = null;
  function askStudio(again) {
    if (again) studio = asking = null;
    asking ||= api("/api/studio").catch((error) => ({ ready: false, reason: error.message, models: [] }))
      .then((found) => { studio = found; if (!signal.aborted && info) showChoices(); });
  }
  /** Pick a model of a running Studio. Models that are not downloaded stay visible. */
  function studioModel(value, onPick) {
    if (!studio) { askStudio(); return el("p", { role: "status" }, "Asking Unsloth Studio for its models."); }
    if (!studio.ready) {
      return el("div", {}, fault(studio.reason), el("div", { class: "row" },
        el("button", { type: "button", class: "quiet", onclick: () => { askStudio(true); showChoices(); } }, "Ask again"),
        el("a", { href: "#/setup" }, "Open Setup")));
    }
    const usable = studio.models.filter((m) => m.downloaded);
    if (!usable.some((m) => m.id === value)) {
      value = (usable.find((m) => m.id === studio.loaded) || usable.find((m) => /htdemucs/i.test(m.id)) || usable[0]).id;
      onPick(value);
    }
    const node = select("studio_model", studio.models.map((m) =>
      [m.id, m.downloaded ? m.name : `${m.name} (download it in Studio first)`, !m.downloaded]), value);
    node.addEventListener("change", () => onPick(node.value));
    return field("Studio model", node, studio.loaded && studio.loaded !== value
      ? `Studio has ${studio.loaded} loaded now and may unload it.` : null);
  }
  const recording = el("section", {}), choices = el("section", {}), review = el("section", {});
  let info = null, asked = 0;

  async function choose(path) {
    state.audio = path;
    state.start_s = state.end_s = "";
    const base = path.split(/[\\/]/).pop().replace(/\.[^.]*$/, "");
    state.name = base.normalize("NFKD").replace(/[^A-Za-z0-9_.-]+/g, "-").replace(/^[-.]+|[-.]+$/g, "").slice(0, 60) || "take";
    save();
    await showRecording();
  }

  async function send(file) {
    recording.replaceChildren(el("h2", {}, "Recording"), el("p", { role: "status" }, `Uploading ${file.name}`));
    try {
      await choose((await upload(file)).path);
    } catch (error) {
      state.audio = null;
      await showRecording(error.message);
    }
  }

  async function convert(place, button) {
    button.disabled = true;
    try {
      const job = await follow((await post("/api/convert", { audio: state.audio })).id, place, signal);
      if (job && job.state === "done") await choose(job.path);
    } catch (error) {
      place.replaceChildren(fault(error.message));
    }
    button.disabled = false;
  }

  async function showRecording(problem) {
    info = null;
    if (state.audio) {
      try { info = await api(`/api/audio?path=${encodeURIComponent(state.audio)}`); } catch (error) {
        problem = error.message;
        state.audio = null;
      }
    }
    if (signal.aborted) return;
    const input = el("input", { type: "file", accept: "audio/*,video/*", onchange: () => input.files[0] && send(input.files[0]) });
    const drop = el("div", { class: "drop",
      ondragover: (event) => { event.preventDefault(); drop.classList.add("over"); },
      ondragleave: () => drop.classList.remove("over"),
      ondrop: (event) => { event.preventDefault(); if (event.dataTransfer.files[0]) send(event.dataTransfer.files[0]); } },
    el("label", {}, state.audio ? "Use another recording" : "Drop a recording here, or choose one", input),
    recordings.length ? field("Or use an earlier upload", select("earlier",
      [["", "Choose"], ...recordings.map((f) => [f.path, f.name])])) : null);
    drop.querySelector("select")?.addEventListener("change", (event) => event.target.value && choose(event.target.value));
    const parts = [el("h2", {}, "Recording"), problem ? fault(problem) : null];
    if (state.audio && info?.duration_s) {
      const boxes = {};
      const wave = waveform(info, state, () => {
        boxes.start_s.value = state.start_s;
        boxes.end_s.value = state.end_s;
        update();
      });
      const update = () => { wave.draw(); save(); showReview(); };
      for (const name of ["start_s", "end_s"]) {
        boxes[name] = el("input", { type: "number", min: 0, max: info.duration_s, step: "any", value: state[name],
          placeholder: name === "start_s" ? "0" : info.duration_s.toFixed(1),
          oninput: () => { state[name] = boxes[name].value; update(); } });
      }
      parts.push(el("p", {}, el("strong", {}, state.audio.split(/[\\/]/).pop()),
        ` ${clock(info.duration_s)}, ${info.rate.toLocaleString()} Hz, ${info.channels === 1 ? "mono" : info.channels === 2 ? "stereo" : `${info.channels} channels`}, ${info.format}`),
      info.rate < 40000 ? el("p", { class: "note" }, "dettato skips drums below 40,000 Hz.") : null,
      wave.canvas, el("audio", { controls: true, preload: "none", src: fileURL(state.audio) }),
      el("div", { class: "row" }, field("Start, in seconds", boxes.start_s), field("End, in seconds", boxes.end_s)),
      el("p", { class: "facts" }, "Leave both empty for the whole recording, or drag across the picture."));
    } else if (state.audio) {
      const place = el("div", {});
      const button = el("button", { type: "button", onclick: () => convert(place, button) }, "Convert to WAV");
      parts.push(el("p", {}, `${state.audio.split(/[\\/]/).pop()} cannot be read directly.`),
        server.ffmpeg ? button : fault("Install FFmpeg to convert it, or export it as WAV."), place);
    }
    recording.replaceChildren(...parts.filter(Boolean), drop);
    showChoices();
  }

  function showChoices() {
    if (!info?.duration_s) { choices.replaceChildren(); review.replaceChildren(); return; }
    const swap = el("button", { type: "button", class: "link", onclick: () => {
      state.engineForm = !state.engineForm; save(); showChoices();
    } }, state.engineForm ? "Answer questions instead" : "Use the engine form instead");
    const { name, value } = choices.contains(document.activeElement) ? document.activeElement : {};
    choices.replaceChildren(el("h2", {}, state.engineForm ? "Engine" : "What is in it?"), ...(state.engineForm ? engineForm() : interview()), swap);
    // Redrawing must not lose the place of someone who uses the keyboard.
    if (name) [...choices.querySelectorAll("[name]")].find((e) => e.name === name && e.value === value)?.focus();
    showReview();
  }

  function interview() {
    const a = state.answers;
    const ticked = a.instruments || [];
    const pick = (name) => (value) => { a[name] = value; save(); showChoices(); };
    const list = [question("Which instruments should be written? Tick all you want.", "instruments", catalogue.instruments, ticked, (id, on) => {
      a.instruments = on ? [...ticked, id] : ticked.filter((i) => i !== id);
      if (!alone()) delete a.contains;
      save(); showChoices();
    })];
    if (alone()) list.push(question("What does your recording contain?", "contains", catalogue.contains, a.contains, pick("contains")));
    if (answered() && a.contains !== "one") {
      // Only separation reliably gives the singing its own part, so suggest it when it can work.
      const sung = ticked.includes("vocals");
      if (sung && !a.separate) {
        if (!studio) askStudio();
        else if (studio.ready) a.separate = "studio";
      }
      list.push(question("Separate the instruments first?", "separate", [
        { id: "no", name: "No, use the full mix" },
        { id: "studio", name: "Yes, with Unsloth Studio. Each instrument group gets its own part" }],
      a.separate || "no", pick("separate")));
      if (sung && !a.separate && studio && !studio.ready) {
        list.push(el("p", { class: "note" }, "To give the vocals a part of their own, set up Unsloth Studio. ",
          `${studio.reason}. `, el("a", { href: "#/setup" }, "Open Setup")));
      }
      if (a.separate === "studio") {
        list.push(studioModel(a.studio_model, (id) => { a.studio_model = id; save(); showReview(); }));
        if (!ticked.includes("everything")) {
          list.push(question("Which parts do you want?", "keep", [{ id: "only", name: "Only what I ticked" },
            { id: "all", name: "Every part" }], a.keep || "only", pick("keep")));
        }
      }
    }
    list.push(el("p", { class: "facts" },
      "Scoreflow writes no lyrics, chord symbols, tabs, fingerings, drum notation or simplified arrangements."));
    if (answered()) {
      list.push(question("How should it be written?", "result", catalogue.results, "transcription", () => {}));
      const set = (name) => (event) => { a[name] = event.target.value; save(); showReview(); };
      const key = select("key", [["", "Detect automatically"], ...catalogue.keys.flat().map((k) => [k, k])], a.key || "");
      const meter = select("meter", [["", "Detect automatically"], ...catalogue.meters.map((m) =>
        [m.name, m.reason ? `${m.name}, not available` : m.name, m.reason])], a.meter || "");
      key.addEventListener("change", set("key"));
      meter.addEventListener("change", set("meter"));
      list.push(el("div", { class: "row" }, field("Key signature", key), field("Time signature", meter)));
    }
    return list;
  }

  /** One instrument is ticked, so it could be the only one in the recording. */
  function alone() {
    const ticked = state.answers.instruments || [];
    return ticked.length === 1 && ticked[0] !== "everything";
  }

  function answered() {
    return Boolean(state.answers.instruments?.length && (!alone() || state.answers.contains));
  }

  function engineForm() {
    const f = state.form;
    const ready = (name) => server.engines[name].ready;
    const engine = select("engine", [["dettato", "dettato, for any mix"], ["basic-pitch", "Basic Pitch, one part"],
      ["rubato", "Rubato, solo piano"]].map(([v, t]) => [v, ready(v) ? t : `${t} (not set up)`]), f.engine || "dettato");
    const solo = engine.value === "rubato";
    const separation = select("separation", [["none", "None, use the full mix"], ["stems", "A folder of stems", solo],
      ["studio", "Separate now with Unsloth Studio", solo], ["earlier", "An earlier Unsloth Studio separation", solo]],
    solo ? "none" : f.separation === "studio" && f.studio_group ? "earlier" : f.separation || "none");
    const model = separation.value === "studio" ? studioModel(f.studio_model, (id) => { state.form.studio_model = id; }) : null;
    const form = el("form", { onsubmit: (event) => event.preventDefault() },
      field("Engine", engine, server.engines[engine.value].reason),
      field("Device", select("device", [["auto", "Automatic"], ["cpu", "CPU"], ["cuda", "GPU (CUDA)"]], f.device || "auto")),
      field("Separated stems", separation, solo ? "Rubato reads solo piano only." : null),
      separation.value === "stems" ? field("Stems folder", el("input", { name: "stems_dir", value: f.stems_dir || "" })) : null,
      model,
      separation.value === "earlier" ? field("Studio group id", el("input", { name: "studio_group", value: f.studio_group || "" })) : null,
      separation.value !== "none" ? field("Only these stems", el("input", { name: "keep_stems", value: f.keep_stems || "",
        autocomplete: "off" }), "Leave empty for all. Otherwise names such as vocals or vocals,bass.") : null);
    form.addEventListener("input", () => { state.form = formData(form); save(); showReview(); });
    for (const control of [engine, separation]) control.addEventListener("change", () => {
      state.form = formData(form); save(); showChoices();
    });
    state.form = formData(form);
    return [form];
  }

  async function request() {
    const base = { audio: state.audio, run: state.name, start_s: state.start_s, end_s: state.end_s };
    if (state.engineForm) return { body: { ...base, ...state.form,
      separation: state.form.separation === "earlier" ? "studio" : state.form.separation }, notes: [], ready: server.engines[state.form.engine]?.ready };
    const found = await post("/api/interview", state.answers);
    return { body: { ...base, engine: found.engine, score: found.score, words: found.words, answers: state.answers,
      separation: found.separation, studio_model: found.studio_model, keep_stems: found.keep_stems, part_name: found.part_name },
      notes: found.notes, ready: found.ready };
  }

  async function showReview() {
    const mine = ++asked;
    const waiting = state.engineForm ? state.form.separation === "studio" : state.answers.separate === "studio" && state.answers.contains !== "one";
    if (!info?.duration_s || (!state.engineForm && !answered()) || (waiting && !studio?.ready)) { review.replaceChildren(); return; }
    let found, command, problem;
    try {
      found = await request();
      command = (await post("/api/transcribe", { ...found.body, preview: true })).command;
    } catch (error) { problem = error.message; }
    if (mine !== asked || signal.aborted) return;
    const typing = document.activeElement?.name === "run";
    const name = typing ? document.activeElement : el("input", { name: "run", value: state.name, autocomplete: "off",
      spellcheck: "false", oninput: () => { state.name = name.value; save(); showReview(); } });
    const place = el("div", { "aria-live": "polite" });
    const button = el("button", { type: "button", disabled: Boolean(problem), onclick: async () => {
      button.disabled = true;
      try {
        const { id } = await post("/api/transcribe", found.body);
        sessionStorage.removeItem(KEEP);
        location.hash = `#/job/${id}`;
      } catch (error) {
        place.replaceChildren(fault(error.message), ...(error.data?.suggestion ? [el("button", { type: "button", class: "quiet",
          onclick: () => { state.name = error.data.suggestion; save(); document.activeElement.blur(); showReview(); } },
        `Use the name ${error.data.suggestion}`)] : []));
        button.disabled = false;
      }
    } }, "Transcribe");
    const below = [
      found?.notes.length ? el("ul", { class: "note" }, found.notes.map((n) => el("li", {}, n))) : null,
      found && !found.ready ? el("p", { class: "note" }, "This engine is not set up yet, so the transcription may fail. ",
        el("a", { href: "#/setup" }, "Open Setup")) : null,
      problem ? fault(problem) : null,
      command ? el("details", {}, el("summary", {}, "Show the command"), el("pre", {}, command)) : null,
      el("p", {}, button), place,
      el("p", { class: "facts" }, found?.body.studio_model
        ? `The recording is sent to Unsloth Studio at ${studio.url}. Studio keeps the separated parts in its history.`
        : "The recording stays on this computer.")].filter(Boolean);
    if (typing && review.contains(name)) review.querySelector(".below").replaceChildren(...below);
    else review.replaceChildren(el("h2", {}, "Ready to transcribe"), field("Name for this run", name), el("div", { class: "below" }, below));
  }

  await showRecording();
  return [el("h1", {}, "New transcription"),
    lead("From a recording to notes. You turn the notes into a score afterwards."), recording, choices, review];
}
