/** Plays notes with simple tones, because browsers cannot play MIDI files. */

const AHEAD = 0.4;

export function player(notes, signal, onTime) {
  // notes: {start, end, pitch, velocity, drum}
  const sorted = [...notes].sort((a, b) => a.start - b.start);
  const length = sorted.reduce((most, n) => Math.max(most, n.end), 0);
  let context = null, out = null, next = 0, zero = 0, timer = null, hiss = null;
  let rangeStart = 0, rangeEnd = null, looping = false;

  function sound(note) {
    const at = Math.max(zero + note.start, context.currentTime);
    const clipEnd = rangeEnd !== null ? Math.min(note.end, rangeEnd) : note.end;
    const end = Math.max(zero + clipEnd, at + 0.05);
    const gain = context.createGain();
    const level = 0.16 * (note.velocity || 80) / 127;
    gain.gain.setValueAtTime(0, at);
    gain.gain.linearRampToValueAtTime(level, at + 0.01);
    gain.gain.linearRampToValueAtTime(level * 0.45, Math.max(at + 0.011, end - 0.03));
    gain.gain.linearRampToValueAtTime(0, end);
    gain.connect(out);
    let source;
    if (note.drum) {
      source = context.createBufferSource();
      source.buffer = hiss;
    } else {
      source = context.createOscillator();
      source.type = "triangle";
      source.frequency.value = 440 * 2 ** ((note.pitch - 69) / 12);
    }
    source.connect(gain);
    source.start(at);
    source.stop(note.drum ? at + 0.08 : end);
  }

  function seekIndex(from) {
    const idx = sorted.findIndex((n) => n.start >= from - 0.001);
    return idx < 0 ? sorted.length : idx;
  }

  function tick() {
    const now = context.currentTime - zero;
    const limit = rangeEnd !== null ? rangeEnd : length;
    while (next < sorted.length && sorted[next].start < Math.min(now + AHEAD, limit)) {
      sound(sorted[next++]);
    }
    onTime(Math.min(Math.max(now, rangeStart), limit));
    if (looping && rangeEnd !== null && rangeEnd > rangeStart && now >= rangeEnd) {
      zero = context.currentTime + 0.04 - rangeStart;
      next = seekIndex(rangeStart);
      return;
    }
    if (now > limit + 0.3) stop();
  }

  function stop() {
    if (!context) return;
    clearInterval(timer);
    context.close();
    context = null;
    onTime(null);
  }

  function play(from = 0, to = null, loop = false) {
    stop();
    rangeStart = Math.max(0, from);
    rangeEnd = to !== null && to > rangeStart ? to : null;
    looping = Boolean(loop && rangeEnd !== null);
    context = new AudioContext();
    out = context.createDynamicsCompressor();
    out.connect(context.destination);
    hiss = context.createBuffer(1, context.sampleRate * 0.1, context.sampleRate);
    hiss.getChannelData(0).forEach((_, i, data) => { data[i] = Math.random() * 2 - 1; });
    zero = context.currentTime + 0.1 - rangeStart;
    next = seekIndex(rangeStart);
    timer = setInterval(tick, 60);
  }

  signal.addEventListener("abort", stop);
  return { play, stop, playing: () => Boolean(context), length };
}
