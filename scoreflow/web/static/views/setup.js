import { api, el, fault, field, formData, lead, post, select, table } from "/lib.js";

const REQUIRED = ["numpy", "scipy", "soundfile", "pyloudnorm", "mir_eval", "pretty_midi"];

function rubato(info, reason) {
  if (reason) return [`Not ready. ${reason}.`];
  if (!info.rubato) return ["Not working. See the problem above.", true];
  if (info.rubato.checkpoint === false) return ["The checkpoint is not release v1", true];
  return [`Ready, ${info.rubato.version}, ${info.rubato.cuda ? "GPU" : "CPU"}`];
}

function report(info, engines) {
  const libraries = Object.keys(info.packages).filter((name) => !REQUIRED.includes(name));
  const models = Object.entries(info.models_sha256);
  const device = info.device.selected === "cuda" ? `GPU, ${info.device.gpu}`
    : `CPU${info.device.reason ? ` (${info.device.reason})` : ""}`;
  return [
    info.errors.length ? el("ul", { class: "fault", role: "alert" }, info.errors.map((e) => el("li", {}, e)))
      : el("p", {}, "Scoring and accuracy checks are ready."),
    table("Transcription engines", [
      ["dettato", engines.dettato.reason ? `Not ready. ${engines.dettato.reason}.` : `Ready, ${engines.dettato.version}`],
      ["Basic Pitch", engines["basic-pitch"].reason ? `Not ready. ${engines["basic-pitch"].reason}.` : `Ready, ${engines["basic-pitch"].version}`],
      ["Rubato", ...rubato(info, engines.rubato.reason)]]),
    table("Tools", [["Python", info.python], ["Runs on", device],
      ["MuseScore, for PDF", info.musescore || "Not found. Scores still come as MusicXML and MIDI."],
      ["FFmpeg", info.ffmpeg || "Not found. Only needed to convert audio."],
      info.pdf ? ["PDF test", `Worked, ${info.pdf}`] : null]),
    table("Packages", [...REQUIRED.map((name) => [name, info.packages[name] || "Missing", !info.packages[name]]),
      ...libraries.map((name) => [name, info.packages[name] || "Not installed"])]),
    models.length ? table("Model files", models.map(([name, hash]) => [name, el("code", {}, hash)])) : null,
  ].flat(Infinity).filter(Boolean);
}

export async function setupView({ signal }) {
  const settings = await api("/api/settings");
  const result = el("div", { "aria-live": "polite" });
  const save = el("button", { type: "submit" }, "Save and check");
  const test = el("button", { type: "button", class: "quiet", onclick: () => check(true) }, "Make a test PDF");
  const text = (name) => el("input", { name, value: settings[name] || "", autocomplete: "off", spellcheck: "false" });
  const form = el("form", { class: "settings", onsubmit: async (event) => {
    event.preventDefault();
    save.disabled = true;
    try {
      const values = formData(form);
      await post("/api/settings", Object.fromEntries([...form.elements].filter((e) => e.name).map((e) => [e.name, values[e.name] || ""])));
      await check(false);
    } catch (error) {
      result.replaceChildren(fault(error.message));
    }
    save.disabled = false;
  } },
  field("Device", select("device", [["auto", "Automatic"], ["cpu", "CPU"], ["cuda", "GPU (CUDA)"]], settings.device || "auto")),
  field("Models folder", text("models_dir"), "Holds the dettato folders, rubato.ckpt or both."),
  field("Python of Rubato's environment", text("worker"), "The python program inside that environment."),
  field("MuseScore program", text("musescore"), "Only if it is not found by itself."),
  field("Unsloth Studio folder", text("studio_dir"), "Only for Studio separations."),
  el("div", { class: "row" }, save, test));
  async function check(pdf) {
    save.disabled = test.disabled = true;
    result.replaceChildren(el("p", {}, "Checking. Large model files take a while."));
    try {
      const query = new URLSearchParams({ device: form.elements.device.value, probe_pdf: pdf ? "1" : "0" });
      const [info, state] = await Promise.all([api(`/api/doctor?${query}`), api("/api/state")]);
      if (!signal.aborted) result.replaceChildren(...report(info, state.engines));
    } catch (error) {
      result.replaceChildren(fault(error.message));
    }
    save.disabled = test.disabled = false;
  }
  check(false);
  return [el("h1", {}, "Setup"), lead("What this computer has ready. Nothing is downloaded. A test PDF is saved in outputs."), form, result];
}
