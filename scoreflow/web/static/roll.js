/** Piano roll: time across, pitch up, one colour per part, drums on a strip below. */

import { clock, el } from "/lib.js";

export const COLOURS = ["#1f55c4", "#b85c00", "#00765a", "#8a3a9c", "#51606f", "#a8436b", "#667300", "#007c9c"];
const HEIGHT = 340, STRIP = 34;
const NAMES = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"];
export const pitchName = (pitch) => `${NAMES[Math.round(pitch) % 12]}${Math.floor(Math.round(pitch) / 12) - 1}`;

export function roll(rows, tracks, length, signal, onSeek, onSelect = null) {
  const drums = new Set(tracks.filter((t) => t.is_drum).map((t) => t.track));
  const hidden = new Set();
  const names = new Map(tracks.map((t) => [t.track, t.part]));
  const pitched = rows.filter((r) => !drums.has(r[1])).map((r) => r[4]);
  const low = pitched.reduce((a, b) => Math.min(a, b), 127) - 2;
  const high = pitched.reduce((a, b) => Math.max(a, b), 0) + 2;
  const canvas = el("canvas", { class: "roll", role: "img",
    "aria-label": `Piano roll of ${rows.length} notes. The table below lists the same notes.` });
  const told = el("p", { class: "told", "aria-live": "off" }, "Point at a note to see it. Click to play or select it for editing.");
  const place = el("input", { type: "range", min: 0, max: 1000, value: 0, "aria-label": "Position in the recording" });
  let zoom = Math.max(1, length / 30), cursor = null;
  const span = () => length / zoom;
  const start = () => (length - span()) * place.value / 1000;
  const body = drums.size ? HEIGHT - STRIP : HEIGHT;
  const step = body / Math.max(1, high - low);
  const top = (pitch) => (high - pitch) * step;

  function draw() {
    const width = canvas.clientWidth || 800, scale = window.devicePixelRatio || 1;
    canvas.width = width * scale;
    canvas.height = HEIGHT * scale;
    const c = canvas.getContext("2d");
    c.scale(scale, scale);
    c.clearRect(0, 0, width, HEIGHT);
    const from = start(), per = width / span();
    c.font = "12px system-ui, sans-serif";
    c.lineWidth = 1;
    for (let pitch = Math.ceil(low / 12) * 12; pitch <= high; pitch += 12) {
      c.strokeStyle = "#c3ccdc";
      c.beginPath(); c.moveTo(0, top(pitch) + step); c.lineTo(width, top(pitch) + step); c.stroke();
      c.fillStyle = "#51606f";
      if (top(pitch) + step > 28) c.fillText(pitchName(pitch), 3, top(pitch) + step - 3);
    }
    const every = [1, 2, 5, 10, 30, 60, 120].find((s) => s * per > 70) || 300;
    for (let t = Math.ceil(from / every) * every; t < from + span(); t += every) {
      c.strokeStyle = "#dbe2ee";
      c.beginPath(); c.moveTo((t - from) * per, 0); c.lineTo((t - from) * per, HEIGHT); c.stroke();
      c.fillStyle = "#3f4c60";
      c.fillText(clock(t), (t - from) * per + 3, 12);
    }
    for (const [, track, a, b, pitch, , rawConf] of rows) {
      if (b < from || a > from + span() || hidden.has(track)) continue;
      const conf = typeof rawConf === "number" ? Math.min(1, Math.max(0, rawConf)) : 1;
      c.globalAlpha = 0.38 + 0.62 * conf;
      c.fillStyle = COLOURS[track % COLOURS.length];
      if (drums.has(track)) {
        c.fillRect((a - from) * per, body + 8 + (pitch % 5) * 4, 2, 6);
      } else {
        const x = (a - from) * per, y = top(pitch) + step * 0.1;
        const w = Math.max(2, (b - a) * per - 1), h = Math.max(2, step * 0.8);
        c.fillRect(x, y, w, h);
        if (conf < 0.70) {
          c.globalAlpha = 1;
          c.strokeStyle = "#b85c00";
          c.lineWidth = 1.5;
          c.strokeRect(x, y, w, h);
          c.lineWidth = 1;
        }
      }
    }
    c.globalAlpha = 1;
    if (cursor !== null) {
      c.strokeStyle = "#14213a";
      c.lineWidth = 2;
      c.beginPath(); c.moveTo((cursor - from) * per, 0); c.lineTo((cursor - from) * per, HEIGHT); c.stroke();
    }
  }

  const timeAt = (event) => start() + event.offsetX / canvas.clientWidth * span();
  const findAt = (event) => {
    const time = timeAt(event), pitch = high - event.offsetY / step + 0.5;
    const drum = event.offsetY > body;
    return {
      drum,
      found: rows.find(([, track, a, b, p]) => !hidden.has(track) && drums.has(track) === drum &&
        time >= a - 0.02 && time <= Math.max(b, a + 0.08) && (drum || Math.abs(p - pitch + 0.5) <= 0.8)),
    };
  };
  canvas.addEventListener("pointermove", (event) => {
    const { drum, found } = findAt(event);
    if (found) {
      const conf = typeof found[6] === "number" ? `, confidence ${Math.round(found[6] * 100)}%` : "";
      told.textContent = `Note ${found[0]}: ${drum ? "percussion" : pitchName(found[4])}, ${names.get(found[1])}, ` +
        `${found[2].toFixed(2)} to ${found[3].toFixed(2)} s, velocity ${found[5]}${conf}`;
    }
  });
  canvas.addEventListener("click", (event) => {
    const { found } = findAt(event);
    if (found && onSelect) onSelect(found);
    onSeek(Math.max(0, timeAt(event)));
  });

  function setZoom(factor) {
    const middle = start() + span() / 2;
    zoom = Math.min(Math.max(1, zoom * factor), Math.max(1, length));
    place.value = length > span() ? 1000 * (middle - span() / 2) / (length - span()) : 0;
    draw();
  }
  place.addEventListener("input", draw);
  const watch = new ResizeObserver(draw);
  watch.observe(canvas);
  signal.addEventListener("abort", () => watch.disconnect());
  return {
    node: el("div", {}, canvas, told, el("div", { class: "row" }, place,
      el("button", { type: "button", class: "quiet", onclick: () => setZoom(2) }, "Zoom in"),
      el("button", { type: "button", class: "quiet", onclick: () => setZoom(0.5) }, "Zoom out"))),
    visible(track, on) { if (on) hidden.delete(track); else hidden.add(track); draw(); },
    shown: (track) => !hidden.has(track),
    at(time) {
      cursor = time;
      if (time !== null && (time < start() || time > start() + span()) && length > span()) {
        place.value = 1000 * Math.min(1, time / (length - span()));
      }
      draw();
    },
  };
}

/** The run's own notes over five staff lines, so a take is recognised by its shape. */
export function sketch(points) {
  const draw = (tag, attributes) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    return node;
  };
  const pitches = points.map((point) => point[1]);
  const low = pitches.reduce((a, b) => Math.min(a, b)), high = pitches.reduce((a, b) => Math.max(a, b));
  const svg = draw("svg", { class: "sketch", viewBox: "0 0 1000 100", preserveAspectRatio: "none",
    role: "img", "aria-label": `Outline of the notes, from ${pitchName(low)} to ${pitchName(high)}` });
  for (let i = 0; i < 5; i++) svg.append(draw("line", { x1: 0, x2: 1000, y1: 22 + 14 * i, y2: 22 + 14 * i }));
  const y = (pitch) => (high === low ? 50 : 94 - 88 * (pitch - low) / (high - low));
  svg.append(draw("path", { d: points.map(([x, pitch]) =>
    `M${(5 + x * 985).toFixed(1)} ${y(pitch).toFixed(1)}h4`).join("") }));
  return svg;
}
