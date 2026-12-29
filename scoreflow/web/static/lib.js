/** Shared helpers. Text always enters the page as text, never as HTML. */

const token = document.querySelector('meta[name="sf-token"]').content;

export function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (value !== null && value !== undefined && value !== false) {
      node.setAttribute(name, value === true ? "" : value);
    }
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export class Refused extends Error {
  constructor(data) {
    super(data.error || "The request failed.");
    this.data = data;
  }
}

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("The Scoreflow server is not answering. Start it again and use the new link.");
  }
  const data = await response.json();
  if (!response.ok) throw new Refused(data);
  return data;
}

export const api = (path) => request(path);
export const post = (path, body) => request(path, { method: "POST", body: JSON.stringify(body || {}),
  headers: { "X-SF-Token": token, "Content-Type": "application/json" } });
export const upload = (file) => request(`/api/upload?name=${encodeURIComponent(file.name)}`,
  { method: "POST", body: file, headers: { "X-SF-Token": token } });

export const fileURL = (path, download) =>
  `/api/file?path=${encodeURIComponent(path)}${download ? "&download=1" : ""}`;
export async function fileText(path) {
  const response = await fetch(fileURL(path));
  if (!response.ok) throw new Error(`Could not open ${path}`);
  return response.text();
}

export const count = (n, noun) => `${n.toLocaleString()} ${noun}${n === 1 ? "" : "s"}`;
export const fault = (text) => el("p", { class: "fault", role: "alert" }, text);
export const wait = (ms) => new Promise((done) => setTimeout(done, ms));
export const lead = (text) => el("p", { class: "lead" }, text);

export function clock(seconds) {
  if (typeof seconds !== "number") return null;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

export const when = (seconds) => el("time", { datetime: new Date(seconds * 1000).toISOString() },
  new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }));

export function fileLinks(files) {
  return el("ul", { class: "links" }, files.map((file) => {
    const pdf = file.name.endsWith(".pdf");
    return el("li", {}, el("a", { href: fileURL(file.path, !pdf), target: pdf ? "_blank" : null,
      "aria-label": `${pdf ? "Open" : "Download"} ${file.name}` }, file.name));
  }));
}

export function table(caption, rows, heading = "h2") {
  return [caption ? el(heading, {}, caption) : null, el("table", { class: "facts-table" }, el("tbody", {},
    rows.filter(Boolean).map(([name, value, bad]) => el("tr", {}, el("th", { scope: "row" }, name),
      el("td", { class: bad ? "fault" : null }, value)))))];
}

export function grid(head, rows) {
  return el("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "Table" }, el("table", {},
    el("thead", {}, el("tr", {}, head.map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, rows.map((row) => el("tr", {}, row.map((cell) => el("td", {}, cell)))))));
}

export function field(label, control, hint) {
  return el("label", {}, label, control, hint ? el("small", {}, hint) : null);
}

/** Options are values, [value, text] pairs or [value, text, disabled]. */
export function select(name, options, value) {
  const node = el("select", { name }, options.map((option) => {
    const [v, text, disabled] = Array.isArray(option) ? option : [option, option];
    return el("option", { value: v, disabled: Boolean(disabled) }, text);
  }));
  if (value !== undefined && value !== null) node.value = value;
  return node;
}

/** The headings, tables, lists and paragraphs that Scoreflow's reports use. */
export function markdown(text, skipTitle) {
  const plain = (s) => s.replaceAll("&#124;", "|").trim();
  const cells = (line) => line.trim().slice(1, -1).split("|").map(plain);
  const blocks = [];
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) continue;
    const heading = line.match(/^(#+) (.*)/);
    if (heading) {
      if (heading[1].length > 1 || !skipTitle) blocks.push(el(heading[1].length > 1 ? "h3" : "h2", {}, plain(heading[2])));
    } else if (line.startsWith("|")) {
      const rows = [];
      for (; i < lines.length && lines[i].startsWith("|"); i++) rows.push(cells(lines[i]));
      i--;
      blocks.push(grid(rows[0], rows.slice(2)));
    } else if (line.startsWith("- ")) {
      const items = [];
      for (; i < lines.length && lines[i].startsWith("- "); i++) items.push(el("li", {}, plain(lines[i].slice(2))));
      i--;
      blocks.push(el("ul", {}, items));
    } else {
      const words = [];
      for (; i < lines.length && lines[i].trim() && !/^(#|\||- )/.test(lines[i]); i++) words.push(plain(lines[i]));
      i--;
      blocks.push(el("p", {}, words.join(" ")));
    }
  }
  return el("div", { class: "report" }, blocks);
}

const NAMES = { transcribe: "Transcription", score: "Score", engrave: "PDF", evaluate: "Accuracy check",
  benchmark: "Engine comparison", "compare-scores": "Score comparison", convert: "Conversion to WAV" };
const STATES = { queued: "Waiting for its turn", done: "Finished", failed: "Failed", cancelled: "Cancelled",
  interrupted: "Interrupted" };
export const active = (job) => job.state === "queued" || job.state === "running";
export function jobName(job) {
  const run = job.run || (job.path || "").match(/^runs\/([^/]+)\//)?.[1];
  return `${NAMES[job.kind] || job.kind}${run ? ` of ${run}` : ""}`;
}

export function jobStatus(job) {
  if (job.state !== "running") return STATES[job.state] || job.state;
  const stage = { loading: "Loading the model", separating: "Separating in Unsloth Studio", transcribing: "Transcribing" }[job.stage] || "Working";
  return `${stage}, ${clock(job.elapsed_s) || "0:00"}`;
}

export function jobView(job, refresh) {
  const cancel = active(job) ? el("button", { type: "button", class: "quiet", onclick: async (event) => {
    event.target.disabled = true;
    try { await post(`/api/jobs/${job.id}/cancel`); } catch { /* it ended first */ }
    if (refresh) refresh();
  } }, "Cancel") : null;
  return el("div", { class: "job" },
    el("p", {}, el("strong", {}, jobName(job)), ` ${jobStatus(job)} `, cancel),
    job.error ? fault(job.error) : null,
    job.warning ? el("p", { class: "note" }, `The score is ready, but: ${job.warning}`) : null,
    job.log.length ? el("details", { open: job.state === "failed" }, el("summary", {}, "Messages from the command"),
      el("pre", {}, job.log.join("\n"))) : null);
}

/** Show a job in place until it ends, then return it. Stops when the person leaves the view. */
export async function follow(id, place, signal) {
  let shown = "";
  while (!signal.aborted) {
    const job = await api(`/api/jobs/${id}`);
    const key = JSON.stringify([job.state, job.stage, Math.round(job.elapsed_s), job.log.length]);
    if (key !== shown) {
      const open = place.querySelector("details")?.open;
      place.replaceChildren(jobView(job));
      if (open && place.querySelector("details")) place.querySelector("details").open = true;
      shown = key;
    }
    if (!active(job)) return job;
    await wait(1000);
  }
  return null;
}

/** Choose a known file or upload one. The value is the file's path. */
export function filePick(name, known, value, optional) {
  const node = select(name, [["", optional ? "None" : "Choose a file"], ...known.map((f) => [f.path, f.label || f.name])],
    value && known.some((f) => f.path === value) ? value : "");
  const problem = el("span", {});
  const input = el("input", { type: "file", "aria-label": "Upload a file", onchange: async () => {
    if (!input.files.length) return;
    problem.replaceChildren("Uploading");
    try {
      const found = await upload(input.files[0]);
      node.append(el("option", { value: found.path }, found.name));
      node.value = found.path;
      node.dispatchEvent(new Event("change", { bubbles: true }));
      problem.replaceChildren();
    } catch (error) {
      problem.replaceChildren(fault(error.message));
    }
  } });
  return el("div", { class: "pick" }, node, input, problem);
}

export function formData(form) {
  const data = {};
  for (const [name, value] of new FormData(form)) if (typeof value === "string" && value !== "") data[name] = value;
  for (const box of form.querySelectorAll('input[type="checkbox"][name]')) data[box.name] = box.checked;
  return data;
}
