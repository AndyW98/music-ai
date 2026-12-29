/** Plays notes with simple tones, because browsers cannot play MIDI files. */

const AHEAD = 0.4;

export function player(notes, signal, onTime) {
  // notes: {start, end, pitch, velocity, drum}
  const sorted = [...notes].sort((a, b) => a.start - b.start);
  const length = sorted.reduce((most, n) => Math.max(most, n.end), 0);
  let context = null, out = null, next = 0, zero = 0, timer = null, hiss = null;

  function sound(note) {
    const at = Math.max(zero + note.start, context.currentTime);
    const end = Math.max(zero + note.end, at + 0.05);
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

  function tick() {
    const now = context.currentTime - zero;
    while (next < sorted.length && sorted[next].start < now + AHEAD) sound(sorted[next++]);
    onTime(Math.min(Math.max(now, 0), length));
    if (now > length + 0.3) stop();
  }

  function stop() {
    if (!context) return;
    clearInterval(timer);
    context.close();
    context = null;
    onTime(null);
  }

  function play(from = 0) {
    stop();
    context = new AudioContext();
    out = context.createDynamicsCompressor();
    out.connect(context.destination);
    hiss = context.createBuffer(1, context.sampleRate * 0.1, context.sampleRate);
    hiss.getChannelData(0).forEach((_, i, data) => { data[i] = Math.random() * 2 - 1; });
    zero = context.currentTime + 0.1 - from;
    next = sorted.findIndex((n) => n.start >= from);
    if (next < 0) next = sorted.length;
    timer = setInterval(tick, 80);
  }

  signal.addEventListener("abort", stop);
  return { play, stop, playing: () => Boolean(context), length };
}
