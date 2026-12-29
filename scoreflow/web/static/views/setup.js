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
  const studio = el("div", { "aria-live": "polite" });
  const key = el("input", { type: "password", name: "studio_key", autocomplete: "off",
    placeholder: settings.studio_key_saved ? "Saved. Type a new one to replace it" : "sk-unsloth-…" });
  const forget = el("button", { type: "button", class: "quiet", hidden: !settings.studio_key_saved, onclick: async () => {
    await post("/api/settings", { studio_key: "" });
    key.placeholder = "sk-unsloth-…";
    forget.hidden = true;
    askStudio();
  } }, "Forget the key");
  async function askStudio() {
    studio.replaceChildren(el("p", {}, "Asking Unsloth Studio."));
    try {
      const found = await api("/api/studio");
      if (signal.aborted) return;
      studio.replaceChildren(...table("Unsloth Studio", [
        ["Connection", found.ready ? `Ready at ${found.url}` : `Not ready. ${found.reason}.`],
        found.loaded ? ["Loaded now", found.loaded] : null,
        ...found.models.map((m) => [m.name, m.downloaded ? "Ready to separate" : "Not downloaded. Get it on Studio's Audio page."])]).filter(Boolean));
    } catch (error) { studio.replaceChildren(fault(error.message)); }
  }
  const result = el("div", { "aria-live": "polite" });
  const save = el("button", { type: "submit" }, "Save and check");
  const test = el("button", { type: "button", class: "quiet", onclick: () => check(true) }, "Make a test PDF");
  const text = (name) => el("input", { name, value: settings[name] || "", autocomplete: "off", spellcheck: "false" });
  const form = el("form", { class: "settings", onsubmit: async (event) => {
    event.preventDefault();
    save.disabled = true;
    try {
      const values = formData(form);
      // An empty key box means that the saved key stays.
      const named = [...form.elements].filter((e) => e.name && (e !== key || key.value));
      const saved = await post("/api/settings", Object.fromEntries(named.map((e) => [e.name, values[e.name] || ""])));
      key.value = "";
      key.placeholder = saved.studio_key_saved ? "Saved. Type a new one to replace it" : "sk-unsloth-…";
      forget.hidden = !saved.studio_key_saved;
      askStudio();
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
  field("Unsloth Studio address", text("studio_url"), "Leave empty for http://127.0.0.1:8888."),
  field("Unsloth Studio API key", key, "Make one with full access in Studio under Settings, API. It is saved on this computer."),
  el("div", { class: "row" }, forget),
  field("Unsloth Studio folder", text("studio_dir"), "Only for reusing earlier separations."),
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
  askStudio();
  return [el("h1", {}, "Setup"), lead("What this computer has ready. Nothing is downloaded. A test PDF is saved in outputs."), form, studio, result];
}
