/** Address bar routing. Each view returns its content and stops its work when signalled. */

import { active, api, el, fault, jobName, jobStatus, wait } from "/lib.js";
import { activityView, jobPage } from "/views/activity.js";
import { accuracyView } from "/views/accuracy.js";
import { newView } from "/views/new.js";
import { reportsView, reportView } from "/views/reports.js";
import { runView } from "/views/run.js";
import { runsView } from "/views/runs.js";
import { setupView } from "/views/setup.js";

const main = document.getElementById("main");
const VIEWS = {
  new: [newView, "New transcription", "new"], runs: [runsView, "Runs", "runs"], run: [runView, "Run", "runs"],
  accuracy: [accuracyView, "Accuracy", "accuracy"], reports: [reportsView, "Reports", "reports"],
  report: [reportView, "Report", "reports"], activity: [activityView, "Activity", "activity"],
  job: [jobPage, "Activity", "activity"], setup: [setupView, "Setup", "setup"],
};
let current = new AbortController();

async function show(moved) {
  current.abort();
  const mine = current = new AbortController();
  const [path, query] = location.hash.replace(/^#\//, "").split("?");
  const [name, ...parts] = path.split("/").map(decodeURIComponent);
  const [view, title, section] = VIEWS[name] || VIEWS.runs;
  for (const link of document.querySelectorAll(".side nav a")) {
    if (link.getAttribute("href") === `#/${section}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  let content;
  try {
    content = await view({ parts, query: new URLSearchParams(query), signal: mine.signal });
  } catch (error) {
    content = [el("h1", {}, title), fault(error.message)];
  }
  if (mine.signal.aborted) return; // the person has moved on
  main.replaceChildren(...[content].flat(Infinity).filter(Boolean));
  document.title = `${title} | Scoreflow`;
  if (moved) {
    main.focus({ preventScroll: true });
    scrollTo(0, 0);
  }
}

/** Running work stays visible from every screen. */
async function watchJobs() {
  const place = document.getElementById("busy");
  let shown = "";
  for (;;) {
    let jobs = [];
    try { jobs = (await api("/api/jobs")).jobs.filter(active); } catch { /* shown by the view */ }
    const key = JSON.stringify(jobs.map((j) => [j.id, jobStatus(j)]));
    if (key !== shown) {
      place.replaceChildren(...jobs.reverse().slice(0, 3).map((job) =>
        el("a", { href: `#/job/${job.id}` }, el("strong", {}, jobName(job)), el("br"), jobStatus(job))));
      shown = key;
    }
    await wait(jobs.length ? 1000 : 3000);
  }
}

// "#main" is the skip link, not a section.
addEventListener("hashchange", () => { if (location.hash !== "#main") show(true); });
show(false);
watchJobs();
api("/api/state").then((state) => {
  document.getElementById("where").textContent = state.root;
}).catch(() => {});
