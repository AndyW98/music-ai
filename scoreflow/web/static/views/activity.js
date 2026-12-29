import { active, api, el, fileLinks, follow, jobView, lead, when } from "/lib.js";
import { runLink } from "/views/runs.js";

function links(job) {
  const row = [];
  if (job.kind === "transcribe" && job.state === "done") {
    row.push(el("a", { class: "button", href: runLink(job.run, job.pass || "pass-001") }, "See the notes"));
  } else if (job.kind === "transcribe" && !active(job)) {
    row.push(el("a", { class: "button", href: `#/new?again=${encodeURIComponent(job.run)}` }, "Try again"));
  }
  const place = (job.path || "").match(/^runs\/([^/]+)\/(pass-\d+)\//);
  if (place && job.kind !== "transcribe") row.push(el("a", { class: "button", href: runLink(place[1], place[2], job.path.includes("/score-") ? "score" : "notes") },
    job.path.includes("/score-") ? "See the score" : "See the run"));
  const report = (job.path || "").match(/^outputs\/([^/]+)\//);
  if (report) row.push(el("a", { class: "button", href: `#/report/${encodeURIComponent(report[1])}` }, "See the report"));
  return row.length ? el("p", { class: "row" }, row) : null;
}

export async function jobPage({ parts, signal }) {
  const place = el("div", {}), after = el("div", { "aria-live": "polite" });
  (async () => {
    const job = await follow(parts[0], place, signal);
    if (!job) return;
    after.replaceChildren(...[links(job), job.files ? fileLinks(job.files) : null].filter(Boolean));
  })().catch((error) => place.replaceChildren(el("p", { class: "fault", role: "alert" }, error.message)));
  return [el("h1", {}, "Activity"), lead("You can leave this page. The work goes on while the server runs."), place, after,
    el("p", {}, el("a", { href: "#/activity" }, "All activity"))];
}

export async function activityView() {
  const place = el("div", {});
  async function refresh() {
    const { jobs } = await api("/api/jobs");
    place.replaceChildren(...jobs.length ? jobs.map((job) => el("article", { class: "run" }, when(job.created),
      jobView(job, refresh), active(job) ? el("a", { href: `#/job/${job.id}` }, "Follow this") : links(job)))
      : [el("p", {}, "Nothing has been started from this page yet.")]);
  }
  await refresh();
  return [el("h1", {}, "Activity"), lead("Everything started from this page, newest first. Transcriptions run one at a time."), place];
}
