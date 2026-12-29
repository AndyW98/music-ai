#!/usr/bin/env python3
"""One command for the audio -> MusicXML -> Dorico transcription loop.

    python transcribe.py runs/<name> --report html

Every transcription gets its own run folder, ``runs/<name>/`` — one folder per
recording, named for it (``runs/lumiere-run1/``, ``runs/pokemon-run1/``).
Everything the run produces goes there: ``reference.wav``, ``stems/``,
``notes.json``, ``draft.musicxml``, ``render/``, ``run.json`` and the report.
Never put two recordings in one folder. ``/runs/`` is git-ignored.

Runs every stage it can and writes one human-readable report (``report.md``
and/or ``report.html``) next to the run files. State lives in
``<run>/run.json``, so a re-run skips stages already done and ``--force``
redoes them.

Stages, in order:

  1. **source**   the recording as ``<run>/reference.wav`` (``--url`` or ``--audio``)
  2. **stems**    ``--separate`` registers the recording with Unsloth Studio and
                  prints the ``input_id`` for ``generate_audio(workflow="separate")``;
                  ``--fetch-stems`` copies the newest separation into ``<run>/stems``
                  and verifies the stems sum back to the reference
  3. **analysis** tempo, beat phase, meter and key
  4. **notes**    Basic Pitch note candidates on the stems
  5. **draft**    a MusicXML draft from the candidates
  6. **render**   ``compare.py render`` -> per-part WAV + events CSV (no Dorico)
  7. **compare**  ``compare.py check`` (the detector ceiling) and each rendered
                  part against its own stem

``--skip`` drops stages, ``--include``/``--exclude`` select report sections,
and ``--report md|html|both`` picks the output format.

Needs the repository's ``compare.py`` (found from this file's location) and its
runtime dependencies. librosa is needed for the analysis stage and Basic Pitch
for the notes stage; both are optional and the other stages still run without
them.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
sys.path.insert(0, REPO)
import compare as cmp  # noqa: E402

SECTIONS = ("source", "stems", "analysis", "notes", "draft", "render", "compare", "dorico", "next")
ROLES = ("vocals", "drums", "bass", "other")
STATE_NAME = "run.json"


# --------------------------------------------------------------------------- state


def load_state(run: str) -> dict:
    path = os.path.join(run, STATE_NAME)
    if os.path.exists(path):
        try:
            return json.load(open(path, encoding="utf-8"))
        except Exception:
            pass
    return {}


def discover(run: str, state: dict) -> None:
    """Fill in what already exists on disk, so a resumed or older run folder works.

    A run folder may hold files from an earlier session that predate
    ``run.json`` (or the state file may be missing). Anything found is recorded
    so the stages skip it and the report can describe it.
    """
    ref = os.path.join(run, "reference.wav")
    if not state.get("source") and os.path.exists(ref):
        state["source"] = {"file": "reference.wav", **describe_audio(ref),
                           "origin": "existing file"}
    stems = os.path.join(run, "stems")
    if not state.get("stems") and os.path.isdir(stems) and any(
            os.path.exists(os.path.join(stems, r + ".wav")) for r in ROLES):
        state["stems"] = {"group_id": "(from disk)", "prompt": "(unknown)",
                          **verify_stems(ref, stems)} if os.path.exists(ref) else None
    notes = os.path.join(run, "notes.json")
    if not state.get("notes") and os.path.exists(notes):
        try:
            data = json.load(open(notes, encoding="utf-8"))
            state["notes"] = {role: {"count": len(rows),
                                     "range": [min(r["pitch"] for r in rows),
                                               max(r["pitch"] for r in rows)] if rows else None,
                                     "median_pitch": round(float(np.median([r["pitch"] for r in rows])), 1)
                                     if rows else None}
                              for role, rows in data.items()}
            state["notes_file"] = "notes.json"
        except Exception:
            pass


def save_state(run: str, state: dict) -> None:
    tmp = os.path.join(run, STATE_NAME + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, default=str)
    os.replace(tmp, os.path.join(run, STATE_NAME))


# --------------------------------------------------------------------------- Studio paths
# The agent sandbox redirects HOME to the project, so ~/.unsloth is not the real
# profile. Recover it from the working directory, or take an env override.


def _studio_candidates() -> list:
    out = [os.path.join(os.path.expanduser("~"), ".unsloth", "studio")]
    cwd = os.path.abspath(os.getcwd()).split(os.sep)
    lowered = [p.lower() for p in cwd]
    if "users" in lowered:
        i = lowered.index("users")
        if i + 1 < len(cwd):
            out.append(os.path.join(*cwd[: i + 2], ".unsloth", "studio"))
    drive = os.path.splitdrive(os.getcwd())[0] or "C:"
    out.extend(glob.glob(os.path.join(drive + os.sep, "Users", "*", ".unsloth", "studio")))
    seen, unique = set(), []
    for path in out:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def studio_audio() -> str:
    override = os.environ.get("UNSLOTH_AUDIO_GALLERY") or os.environ.get("UNSLOTH_STUDIO_DIR")
    if override:
        return override if os.path.basename(override.rstrip("\\/")) == "audio" else \
            os.path.join(override, "audio")
    for path in _studio_candidates():
        if os.path.isdir(path):
            return os.path.join(path, "audio")
    raise SystemExit("Unsloth Studio folder not found (tried %s). The sandbox needs level low "
                     "or full access; set UNSLOTH_STUDIO_DIR to override."
                     % ", ".join(_studio_candidates()))


# --------------------------------------------------------------------------- stages


def stage_source(run: str, args, state: dict) -> None:
    """Put the recording at <run>/reference.wav."""
    target = os.path.join(run, "reference.wav")
    if os.path.exists(target) and not args.force:
        state["source"] = {"file": "reference.wav", **describe_audio(target)}
        return
    if args.audio:
        src = os.path.abspath(args.audio)
        if not os.path.exists(src):
            raise SystemExit("source audio not found: %s" % src)
        if src.lower().endswith(".wav") and same_rate_mono(src):
            shutil.copyfile(src, target)
        else:
            convert(src, target, args)
    elif args.url:
        work = os.path.join(run, "audio.webm")
        yt = args.yt_dlp or shutil.which("yt-dlp")
        if not yt:
            raise SystemExit("--url needs yt-dlp on PATH or --yt-dlp PATH")
        subprocess.run([yt, "-f", "251", "-o", work, args.url], check=True)
        convert(work, target, args)
    elif not os.path.exists(target):
        raise SystemExit("no recording: pass --url URL or --audio FILE (or put reference.wav in %s)"
                         % run)
    state["source"] = {"file": "reference.wav", **describe_audio(target),
                       "origin": args.url or args.audio or "existing file"}


def same_rate_mono(path: str) -> bool:
    try:
        import soundfile as sf
        info = sf.info(path)
        return info.samplerate == 44100 and info.channels == 1
    except Exception:
        return False


def convert(src: str, target: str, args) -> None:
    ff = args.ffmpeg or shutil.which("ffmpeg")
    if not ff:
        raise SystemExit("converting needs ffmpeg on PATH or --ffmpeg PATH")
    subprocess.run([ff, "-y", "-i", src, "-ac", "1", "-ar", "44100", target],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def describe_audio(path: str) -> dict:
    import soundfile as sf
    info = sf.info(path)
    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    return {"duration_s": round(info.duration, 3), "sample_rate": info.samplerate,
            "channels": info.channels, "sha256": digest[:16], "bytes": os.path.getsize(path)}


def stage_separate(run: str, args, state: dict) -> None:
    """Register the recording with Unsloth Studio and print the input_id."""
    ref = os.path.join(run, "reference.wav")
    if not os.path.exists(ref):
        raise SystemExit("register the recording first (--url or --audio)")
    inputs = os.path.join(studio_audio(), "inputs")
    if not os.path.isdir(inputs):
        raise SystemExit("Studio audio inputs folder not found: %s\n"
                         "The sandbox needs level low or full access; set UNSLOTH_AUDIO_INPUTS."
                         % inputs)
    data = open(ref, "rb").read()
    digest = hashlib.sha256(data).hexdigest()
    input_id = None
    for entry in os.listdir(inputs):
        if not entry.endswith(".json"):
            continue
        try:
            meta = json.load(open(os.path.join(inputs, entry), encoding="utf-8"))
        except Exception:
            continue
        if meta.get("sha256") == digest and os.path.exists(
                os.path.join(inputs, entry[:-5] + ".wav")):
            input_id = entry[:-5]
            break
    if input_id is None:
        import soundfile as sf
        info = sf.info(ref)
        input_id = uuid.uuid4().hex
        now = time.time()
        shutil.copyfile(ref, os.path.join(inputs, input_id + ".wav"))
        meta = {"name": args.name or "reference.wav", "duration_s": round(float(info.duration), 3),
                "sample_rate": int(info.samplerate), "channels": int(info.channels),
                "sha256": digest, "bytes": len(data),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                "created_at_epoch": now, "touched_at": now}
        tmp = os.path.join(inputs, "." + input_id + ".json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(meta, handle)
        os.replace(tmp, os.path.join(inputs, input_id + ".json"))
    state["input_id"] = input_id
    print("input_id %s" % input_id)
    print('next: generate_audio(workflow="separate", source={"input_id": "%s"})' % input_id)
    print("then re-run with --fetch-stems")


def stage_fetch_stems(run: str, args, state: dict) -> None:
    """Copy the newest HTDemucs separation into <run>/stems and verify it."""
    gallery = studio_audio()
    if not os.path.isdir(gallery):
        raise SystemExit("Studio audio gallery not found: %s (sandbox needs level low)" % gallery)
    groups = {}
    for sidecar in glob.glob(os.path.join(gallery, "*.json")):
        try:
            meta = json.load(open(sidecar, encoding="utf-8"))
        except Exception:
            continue
        if meta.get("workflow") != "separate":
            continue
        gid = meta.get("group_id") or ("solo-" + os.path.basename(sidecar)[:-5])
        entry = groups.setdefault(gid, {"prompt": meta.get("prompt"), "created_at":
                                        meta.get("created_at") or "",
                                        "duration_s": meta.get("duration_s"), "stems": {}})
        entry["stems"][meta.get("role") or "stem"] = os.path.basename(sidecar)[:-5]
    if not groups:
        raise SystemExit("no separation in Studio's gallery yet; call generate_audio first")
    # Match this recording's separation, not just the newest one in the gallery:
    # the prompt (the name it was registered under) and the duration must both
    # agree with the run's reference.wav. Falls back to the prompt alone, then
    # to the newest group, so an unusual gallery still works.
    want = args.name or os.path.basename(run.rstrip("\\/"))
    reference_s = describe_audio(os.path.join(run, "reference.wav"))["duration_s"] \
        if os.path.exists(os.path.join(run, "reference.wav")) else None

    def matches(gid_info):
        info = gid_info[1]
        prompt_hit = want.lower() in (info["prompt"] or "").lower()
        duration = info.get("duration_s")
        duration_hit = (reference_s is not None and duration is not None
                        and abs(float(duration) - reference_s) <= .5)
        return prompt_hit, duration_hit

    both = [(gid, i) for gid, i in groups.items() if all(matches((gid, i)))]
    prompt_only = [(gid, i) for gid, i in groups.items() if matches((gid, i))[0]]
    picks = both or prompt_only or list(groups.items())
    gid, info = max(picks, key=lambda kv: kv[1]["created_at"])
    out = os.path.join(run, "stems")
    os.makedirs(out, exist_ok=True)
    for role, clip_id in sorted(info["stems"].items()):
        src = os.path.join(gallery, clip_id + ".wav")
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(out, role + ".wav"))
    state["stems"] = {"group_id": gid, "prompt": info["prompt"], **verify_stems(
        os.path.join(run, "reference.wav"), out)}
    print("stems -> %s (corr %.4f)" % (out, state["stems"].get("corr", 0.)))


def verify_stems(ref_path: str, stems_dir: str) -> dict:
    """Do the stems add back up to the reference? corr ~0.999 means yes."""
    import soundfile as sf

    def mono(path):
        data, rate = sf.read(path)
        return (data.mean(axis=1) if data.ndim > 1 else data), rate

    ref, ref_rate = mono(ref_path)
    total = np.zeros(len(ref))
    rows = {}
    for role in ROLES:
        path = os.path.join(stems_dir, role + ".wav")
        if not os.path.exists(path):
            rows[role] = None
            continue
        data, rate = mono(path)
        n = min(len(data), len(total))
        total[:n] += data[:n]
        rows[role] = {"rms_db": round(float(20 * np.log10(np.sqrt(np.mean(data ** 2)) + 1e-12)), 1),
                      "peak": round(float(np.abs(data).max()), 3),
                      "duration_s": round(len(data) / rate, 3)}
    m = min(len(ref), len(total))
    return {"stems": rows,
            "corr": round(float(np.corrcoef(ref[:m], total[:m])[0, 1]), 4),
            "rms_reference": round(float(np.sqrt(np.mean(ref[:m] ** 2))), 4),
            "rms_sum": round(float(np.sqrt(np.mean(total[:m] ** 2))), 4),
            "ok": bool(np.corrcoef(ref[:m], total[:m])[0, 1] > 0.99)}


def stage_analysis(run: str, args, state: dict) -> None:
    """Tempo, beat phase, meter and key (needs librosa)."""
    try:
        import librosa  # noqa: F401
    except ImportError:
        print("analysis skipped: librosa is not installed")
        return
    # Always measure the reference mix, not a stem: the drums carry the beat
    # (the vocals stem alone gave 96.7 BPM on Pokémon where the mix gives 145).
    state["analysis"] = measure(os.path.join(run, "reference.wav"))


def comb(envelope, times, period, bins=120):
    phase = (times % period) / period
    folded = np.bincount((phase * bins).astype(int), weights=envelope, minlength=bins)
    index = int(np.argmax(folded))
    left, centre, right = folded[(index - 1) % bins], folded[index], folded[(index + 1) % bins]
    offset = .5 * (left - right) / (left - 2 * centre + right + 1e-12)
    return float(centre / folded.mean()), float(((index + .5 + offset) / bins) * period)


def refine_period(envelope, times, period, span=.02, steps=81):
    best = None
    for factor in np.linspace(1 - span, 1 + span, steps):
        score, phase = comb(envelope, times, period * factor)
        if best is None or score > best[2]:
            best = (period * factor, phase, score)
    return best


def alternation(y, sr, period, phase, bands=((30., 120.), (150., 400.), (4000., 11000.))):
    from scipy import signal as scipy_signal
    hop = 441
    energies = []
    for low, high in bands:
        high = min(high, sr / 2 - 200)
        sos = scipy_signal.butter(4, [low, high], btype="band", fs=sr, output="sos")
        filtered = scipy_signal.sosfiltfilt(sos, y)
        energies.append(np.sqrt(np.convolve(filtered**2, np.ones(hop) / hop, "same"))[::hop])
    times = np.arange(len(energies[0])) * hop / sr
    pulses = (times - phase) / period
    nearest = np.round(pulses).astype(int)
    on_grid = (np.abs(pulses - nearest) < .2) & (nearest >= 0)
    index = np.where(on_grid)[0]
    number = nearest[index]
    count = int(number.max()) + 1
    vectors = np.zeros((count, len(bands)))
    for k in range(count):
        rows = index[number == k]
        if len(rows):
            vectors[k] = [float(e[rows].mean()) for e in energies]
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True) + 1e-12
    if count < 4:
        return None
    next_pulse = float(np.mean([vectors[k] @ vectors[k + 1] for k in range(count - 1)]))
    two_pulses = float(np.mean([vectors[k] @ vectors[k + 2] for k in range(count - 2)]))
    margin = next_pulse - two_pulses
    verdict = ("alternates" if margin < -.02 else "do not alternate" if margin > .02
               else "inconclusive")
    return {"next_pulse": round(next_pulse, 3), "two_pulses": round(two_pulses, 3),
            "margin": round(margin, 3), "verdict": verdict}


def measure(path: str) -> dict:
    import librosa
    y, sr = librosa.load(path, sr=22050, mono=True)
    hop = 128
    envelope = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    times = np.arange(len(envelope)) * hop / sr
    ac = np.correlate(envelope, envelope, "full")[len(envelope) - 1:]
    ac = ac / (ac[0] or 1)
    step = hop / sr
    first, last = int(.15 / step), min(len(ac), int(2.5 / step))
    from scipy.signal import find_peaks
    peaks, _ = find_peaks(ac[first:last], distance=max(1, int(.05 / step)))
    peaks = peaks[np.argsort(ac[first:last][peaks])[::-1][:10]]
    listed = [{"lag_s": round((first + i) * step, 4), "ac": round(float(ac[first + i]), 3),
               "bpm": round(60 / ((first + i) * step), 2)} for i in sorted(peaks)]
    band = [p for p in listed if .3 <= p["lag_s"] <= 1.2] or listed
    pulse = max(band, key=lambda p: p["ac"])
    rivals = [p for p in band if p is not pulse and p["ac"] >= pulse["ac"] * .95]
    period, phase, _ = refine_period(envelope, times, pulse["lag_s"])
    pulse = {"bpm": round(60 / period, 2), "lag_s": round(period, 4), "ac": pulse["ac"]}
    alternate = alternation(y, sr, period, phase)
    quarter_bpm, quarter_period, quarter_phase = pulse["bpm"], period, phase
    if alternate and alternate["verdict"] == "alternates":
        quarter_bpm, quarter_period = pulse["bpm"] * 2, period / 2
        quarter_phase = comb(envelope, times, quarter_period)[1]

    def profile(mod):
        pulses = (times - quarter_phase) / quarter_period
        nearest = np.round(pulses).astype(int)
        mask = (np.abs(pulses - nearest) < .2) & (nearest >= 0)
        values = np.array([envelope[mask & (nearest % mod == k)].mean() if (mask & (
            nearest % mod == k)).any() else 0. for k in range(mod)])
        return [round(float(v), 2) for v in values / (values.max() or 1)]

    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=512)
    ct = librosa.frames_to_time(np.arange(chroma.shape[1]), sr=sr, hop_length=512)
    pulses = (ct - quarter_phase) / quarter_period
    vectors = []
    for k in range(int(pulses.max())):
        hit = (pulses >= k) & (pulses < k + 1)
        if hit.any():
            vectors.append(chroma[:, hit].mean(axis=1))
    vectors = np.array(vectors)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True) + 1e-9
    similarity = vectors @ vectors.T
    lags = {str(lag): round(float(np.mean([similarity[i, i + lag]
                                           for i in range(len(similarity) - lag)])), 3)
            for lag in (1, 2, 4, 8, 16) if lag < len(similarity)}
    mean_chroma = chroma.mean(axis=1)
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    major = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
    minor = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
    scored = sorted([(float(np.corrcoef(np.roll(major, k), mean_chroma)[0, 1]), names[k] + " major")
                     for k in range(12)] + [(float(np.corrcoef(np.roll(minor, k), mean_chroma)[0, 1]),
                                             names[k] + " minor") for k in range(12)], reverse=True)
    return {"file": os.path.basename(path), "autocorrelation_peaks": listed,
            "pulse_bpm": pulse["bpm"], "pulse_period_s": pulse["lag_s"], "pulse_phase_s":
            round(phase, 4), "pulse_ac": pulse["ac"], "pulse_rivals": rivals,
            "alternation": alternate, "quarter_bpm": round(quarter_bpm, 2),
            "quarter_period_s": round(quarter_period, 4), "quarter_phase_s":
            round(quarter_phase, 4), "accent_mod4": profile(4), "accent_mod8": profile(8),
            "chroma_similarity_by_pulse_lag": lags,
            "key_candidates": [{"key": n, "correlation": round(s, 3)} for s, n in scored[:4]]}


def find_basic_pitch_pkgs(explicit: str | None) -> str | None:
    """Find an unpacked basic_pitch + onnxruntime folder.

    Order: ``--basic-pitch-pkgs``, ``$BASIC_PITCH_PKGS``, a ``pkgs`` folder in
    any run, then anywhere on ``sys.path`` (the package may simply be
    installed). Nothing here is tied to a particular run.
    """
    candidates = [explicit, os.environ.get("BASIC_PITCH_PKGS")]
    candidates += sorted(glob.glob(os.path.join(REPO, "runs", "*", "pkgs")), reverse=True)
    for candidate in candidates:
        if candidate and os.path.isdir(candidate) and os.path.isdir(
                os.path.join(candidate, "basic_pitch")):
            return candidate
    return None


def stage_notes(run: str, args, state: dict) -> None:
    """Note candidates on the stems: Basic Pitch, or the tracker (--notes-source)."""
    stems = os.path.join(run, "stems")
    sources = [os.path.join(stems, role + ".wav") for role in ROLES
               if os.path.exists(os.path.join(stems, role + ".wav"))]
    if not sources:
        sources = [os.path.join(run, "reference.wav")]
    if getattr(args, "notes_source", "basic-pitch") == "tracker":
        # A monophonic line (a solo vocal) can be read straight from the YIN
        # tracker the ceiling is measured with. It gives one note per heard
        # note, without Basic Pitch's fragmentation: on one vocal stem Basic
        # Pitch's 198 notes scored F1 0.52 against the tracker while the
        # tracker's own notes quantised to 0.90. A stem the tracker cannot
        # hear (no stable notes) is skipped.
        cache = cmp.Path(os.path.join(REPO, "work", "cache"))
        out = {}
        for path in sources:
            role = os.path.splitext(os.path.basename(path))[0]
            try:
                data, _ = cmp.analyze(cmp.Path(path), 0., None, cache)
            except ValueError as error:
                print("  %-7s skipped: %s" % (role, error))
                continue
            rows = [{"start_s": float(n["start"]), "end_s": float(n["end"]),
                     "pitch": float(n["pitch"]), "amplitude": float(n["confidence"]),
                     "start_reason": n.get("start_reason", "")}
                    for n in data["notes"]]
            out[role] = sorted(rows, key=lambda r: r["start_s"])
            print("  %-7s %4d notes (tracker)" % (role, len(rows)))
        json.dump(out, open(os.path.join(run, "notes.json"), "w", encoding="utf-8"))
        state["notes"] = {role: {"count": len(rows),
                                 "range": [min(r["pitch"] for r in rows),
                                           max(r["pitch"] for r in rows)] if rows else None,
                                 "median_pitch": round(float(np.median([r["pitch"] for r in rows])), 1)
                                 if rows else None} for role, rows in out.items()}
        state["notes_file"] = "notes.json"
        return
    pkgs = find_basic_pitch_pkgs(args.basic_pitch_pkgs)
    if pkgs and pkgs not in sys.path:
        sys.path.insert(0, pkgs)
    try:
        from basic_pitch import ICASSP_2022_MODEL_PATH
        from basic_pitch.inference import Model, predict
    except Exception as error:  # noqa: BLE001
        print("notes skipped: basic-pitch not available (%s)" % error)
        return
    model = Model(ICASSP_2022_MODEL_PATH)
    out = {}
    for path in sources:
        role = os.path.splitext(os.path.basename(path))[0]
        _, _, notes = predict(path, model, onset_threshold=args.bp_onset,
                              frame_threshold=args.bp_frame,
                              minimum_note_length=args.bp_min_length)
        rows = [{"start_s": float(a), "end_s": float(b), "pitch": float(c), "amplitude": float(d)}
                for a, b, c, d, _ in notes]
        rows, dropped = drop_silent_notes(rows, path)
        out[role] = sorted(rows, key=lambda r: r["start_s"])
        print("  %-7s %4d notes (%d dropped in silence)" % (role, len(rows), dropped))
    json.dump(out, open(os.path.join(run, "notes.json"), "w", encoding="utf-8"))
    state["notes"] = {role: {"count": len(rows),
                             "range": [min(r["pitch"] for r in rows), max(r["pitch"] for r in rows)]
                             if rows else None,
                             "median_pitch": round(float(np.median([r["pitch"] for r in rows])), 1)
                             if rows else None} for role, rows in out.items()}
    state["notes_file"] = "notes.json"


def drop_silent_notes(rows: list, path: str, below_db: float = 35.0) -> tuple:
    """Drop Basic Pitch notes that sit in near-silence of their own stem.

    Basic Pitch hallucinates notes in silent stretches (a vocal stem that is
    digital silence for the first 9 s still returned 14 notes at -80 dBFS).
    They are not transcription errors to fix by hand, and worse, a hallucinated
    note at the top of the part can become the first alignment anchor and
    latch a spurious constant offset on every later row. A note is kept when
    its span is within ``below_db`` of the stem's active level (95th percentile
    of 50 ms frame RMS).
    """
    import soundfile as sf

    data, rate = sf.read(path)
    mono = data.mean(axis=1) if data.ndim > 1 else data
    frame = max(1, int(rate * .05))
    usable = len(mono) // frame
    if not usable:
        return rows, 0
    frames = mono[:usable * frame].reshape(usable, frame)
    levels = 20 * np.log10(np.sqrt(np.mean(frames ** 2, axis=1)) + 1e-12)
    active = float(np.percentile(levels, 95))
    gate = active - below_db
    kept, dropped = [], 0
    for row in rows:
        a = max(0, int(row["start_s"] * rate))
        b = max(a + 1, min(len(mono), int(row["end_s"] * rate)))
        span = mono[a:b]
        level = 20 * np.log10(np.sqrt(np.mean(span ** 2)) + 1e-12) if len(span) else -200.
        if level < gate:
            dropped += 1
        else:
            kept.append(row)
    return kept, dropped


# --------------------------------------------------------------------------- draft


# (quarter-note beats, type name, dots). Durations are in beats so the table
# works for any divisions: slots = beats * divisions. It was once a fixed
# slot table for divisions = 8 (a 32nd per slot); with --grid 0.25 (divisions 4)
# every <type> then came out one step too small, and Dorico, which trusts
# <type>, made each 4/4 bar two beats long and inserted implicit X measures.
VALS = [(4., "whole", 0), (3., "half", 1), (2., "half", 0), (1.5, "quarter", 1),
        (1., "quarter", 0), (.75, "eighth", 1), (.5, "eighth", 0),
        (.375, "16th", 1), (.25, "16th", 0), (.125, "32nd", 0)]
STEP = ["C", "C", "D", "D", "E", "F", "F", "G", "G", "A", "A", "B"]
ALT = [0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0]
KEY_FIFTHS = {"C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6,
              "F": -1, "Bb": -2, "Eb": -3, "Ab": -4, "Db": -5, "Gb": -6}
# A minor key shares the key signature of its relative major (a minor third up).
MINOR_TO_MAJOR = {"A": "C", "E": "G", "B": "D", "F#": "A", "C#": "E", "G#": "B",
                  "D#": "F#", "A#": "C", "D": "F", "G": "Bb", "C": "Eb", "F": "Ab",
                  "Bb": "Db", "Eb": "Gb"}


def key_fifths(key: str) -> int:
    """Key signature for a key name such as 'G minor' or 'C major'."""
    parts = key.split()
    tonic = parts[0]
    minor = len(parts) > 1 and parts[1].lower().startswith("min") or tonic.endswith("m") and len(tonic) > 1
    if minor:
        tonic = MINOR_TO_MAJOR.get(tonic.rstrip("m"), tonic.rstrip("m"))
    return KEY_FIFTHS.get(tonic, 0)


def split_dur(slots: int, divisions: int = 8) -> list:
    """Split a slot count into note values, as (slots, type name, dots).

    A value only counts when it is a whole number of slots at this divisions;
    a grid that divides the beat into thirds leaves remainders no note value
    matches, and those are emitted without a <type> (MusicXML allows a
    duration with no type) so the bar still sums to the bar length.
    """
    out = []
    while slots > 0:
        for beats, name, dots in VALS:
            value = beats * divisions
            if value != int(value) or value < 1 or value > slots:
                continue
            out.append((int(value), name, dots))
            slots -= int(value)
            break
        else:
            out.append((slots, "", 0))
            slots = 0
    return out


def pitch_xml(midi: int) -> str:
    pc, octave = midi % 12, midi // 12 - 1
    alter = ALT[pc]
    return ("<step>%s</step>" % STEP[pc]) + ("<alter>%d</alter>" % alter if alter else "") + \
        ("<octave>%d</octave>" % octave)


def fix_subharmonic_octaves(notes, path, ratio=1.5, below=60.0):
    """Lift notes the tracker heard an octave low (subharmonic error).

    On a held vocal note the tracker sometimes locks to the subharmonic and
    flip-flops between the two octaves every 100 ms: 67.1 -> 54.7 -> 67.3 ->
    54.8 -> 67.2 on one sustained G4. A low note (below ``below``) whose 2f
    has more than ``ratio`` times the energy of its f is lifted an octave.
    Only notes with almost no energy at f are touched, so a genuinely low
    note with a strong second harmonic is left alone.
    """
    import soundfile as sf

    data, rate = sf.read(path)
    mono = data.mean(axis=1) if data.ndim > 1 else data

    def amplitude(freq, start, end):
        segment = mono[max(0, int(start * rate)):max(0, int(end * rate))]
        if len(segment) < 512:
            return 0.
        spectrum = np.abs(np.fft.rfft(segment * np.hanning(len(segment))))
        freqs = np.fft.rfftfreq(len(segment), 1 / rate)
        band = (freqs > freq * .95) & (freqs < freq * 1.05)
        return float(spectrum[band].max()) if band.any() else 0.

    out, lifted = [], 0
    for note in notes:
        copy = dict(note)
        pitch = copy["pitch"]
        if pitch < below:
            f0 = 440. * 2 ** ((pitch - 69) / 12)
            first = amplitude(f0, copy["start_s"], copy["end_s"])
            second = amplitude(2 * f0, copy["start_s"], copy["end_s"])
            if second > first * ratio:
                copy["pitch"] = pitch + 12
                lifted += 1
        out.append(copy)
    return out, lifted


def merge_vibrato(notes, pitch_tolerance=0.75, gap=0.03):
    """Join the vibrato splits the tracker makes inside one held note.

    The tracker starts a new note on any pitch change over 65 cents, so a held
    note with vibrato becomes a chain of short notes: one sustained F4
    (16.63-18.15 s) arrived as 8 pieces, written as a string of 16ths. A note
    is folded into the previous one when it started on a small pitch change
    (under 100 cents, not a new pitch), is within ``pitch_tolerance``
    semitones of the held pitch, and follows within ``gap`` seconds. Notes
    that start on a fresh attack (``first pitched frame`` or a reattack) are
    never merged.
    """
    import re

    def cents(reason):
        match = re.search(r"pitch change of ([+-]?\d+) cents", reason or "")
        return abs(int(match.group(1))) if match else None

    def octave_wobble(change):
        # a flip to the octave and back (about 1200 cents) on the same held note
        return change is not None and 1100 <= change <= 1300

    out = []
    for note in notes:
        change = cents(note.get("start_reason"))
        wobble = octave_wobble(change)
        if out and change is not None and (change < 100 or wobble):
            tolerance = 12.0 if wobble else pitch_tolerance
            if (abs(out[-1]["pitch"] - note["pitch"]) <= tolerance
                    and note["start_s"] - out[-1]["end_s"] <= gap):
                out[-1]["end_s"] = max(out[-1]["end_s"], note["end_s"])
                continue
        out.append(dict(note))
    return out


def merge_fragments(notes, gap=0.08, pitch_tolerance=0.6):
    """Join adjacent same-pitch fragments of one held note.

    Basic Pitch splits a sustained vocal note into several short notes: one
    held E4 (23.31-24.74 s) arrived as 8 pieces 0.08-0.18 s long. Those pieces
    are not separate notes in the performance, and as written notes they are
    unreadable (a chain of 32nds where the singer holds a quarter). Two notes
    merge when their pitches are within ``pitch_tolerance`` semitones and the
    later one starts no more than ``gap`` seconds after the earlier one ends.
    """
    merged = []
    for note in sorted(notes, key=lambda n: (n["start_s"], n["pitch"])):
        if merged:
            last = merged[-1]
            if (abs(last["pitch"] - note["pitch"]) <= pitch_tolerance
                    and note["start_s"] - last["end_s"] <= gap):
                last["end_s"] = max(last["end_s"], note["end_s"])
                last["amplitude"] = max(last.get("amplitude", 0.), note.get("amplitude", 0.))
                continue
        merged.append(dict(note))
    return merged


def refine_phase(notes_list, bpm, grid, phase, tolerance=0.05):
    """Pick the grid phase (within one slot) that puts the most onsets on a slot.

    The analysis phase marks a beat in the envelope, which is not necessarily
    where the notes start: on one recording the analysis gave 0.095 s while the
    notes sat best at 0.060 s, and 44 % of the notes missed the 50 ms tolerance
    because of it. Every onset votes for its distance to the nearest slot; the
    phase with the most onsets inside ``tolerance`` wins (ties: the smallest
    phase). Returns the original phase when no notes are given.

    When the slot is shorter than ``tolerance`` (a 0.0625-beat grid at 69 BPM
    is 54 ms) every phase scores the same and the vote says nothing, so the
    onsets are clustered instead: the phase is the median onset modulo the
    slot, which is the slot alignment nearest the middle of the note starts.
    """
    starts = [n["start_s"] for notes in notes_list for n in notes]
    if not starts:
        return phase
    slot = 60. / bpm * grid
    starts = np.asarray(starts)
    if slot <= tolerance:
        return float(np.median(starts) % slot)
    best = (-1, phase)
    for candidate in np.arange(0., slot, slot / 200.):
        error = np.abs(((starts - candidate + slot / 2) % slot) - slot / 2)
        score = float(np.mean(error <= tolerance))
        if score > best[0] + 1e-9 or (abs(score - best[0]) <= 1e-9 and candidate < best[1]):
            best = (score, float(candidate))
    return best[1]


def quantise(notes, bpm, phase, grid, first_slot=0):
    """Move note starts and ends onto the grid as one monophonic voice.

    Basic Pitch is polyphonic: on a vocal stem it returns overlapping notes
    (234 overlapping pairs in the Pokémon draft) that a monophonic voice cannot
    hold. When two notes overlap, the **earlier** note's end is shortened to the
    later note's start — never move a start, and never drop a note, because a
    dropped note is a missing one in the report. Starts are forced strictly
    increasing so two onsets never quantise to the same slot.
    """
    beat = 60. / bpm
    out, previous = [], first_slot - 1
    for note in sorted(notes, key=lambda n: (n["start_s"], n["pitch"])):
        start = int(round((note["start_s"] - phase) / beat / grid))
        if start <= previous:
            start = previous + 1
        previous = start
        end = int(round((note["end_s"] - phase) / beat / grid))
        if end <= start:
            end = start + 1
        if out and start < out[-1][1]:
            out[-1][1] = max(out[-1][0] + 1, start)
        out.append([start, end, int(round(note["pitch"]))])
    return out


def bar_events(notes, bar, bar_slots, divisions=8):
    lo, hi = bar * bar_slots, (bar + 1) * bar_slots
    cursor, events = lo, []
    for start, end, pitch in notes:
        if end <= lo or start >= hi:
            continue
        s, e = max(start, lo), min(end, hi)
        if s > cursor:
            events += [("rest", v, n, d, None, False, False)
                       for v, n, d in split_dur(s - cursor, divisions)]
            cursor = s
        if e <= cursor:
            continue
        chunks = split_dur(e - cursor, divisions)
        for i, (value, name, dots) in enumerate(chunks):
            tie_stop = i > 0 or start < lo
            tie_start = i < len(chunks) - 1 or end > hi
            events.append(("note", value, name, dots, pitch, tie_start, tie_stop))
            cursor += value
    if cursor < hi:
        events += [("rest", v, n, d, None, False, False)
                   for v, n, d in split_dur(hi - cursor, divisions)]
    return events


def events_xml(events, voice=1):
    out = []
    for kind, value, name, dots, pitch, tie_start, tie_stop in events:
        type_xml = "<type>%s</type>%s" % (name, "<dot/>" * dots) if name else ""
        if kind == "rest":
            out.append("<note><rest/><duration>%d</duration><voice>%d</voice>%s"
                       "</note>" % (value, voice, type_xml))
        else:
            ties = ('<tie type="stop"/>' if tie_stop else "") + \
                ('<tie type="start"/>' if tie_start else "")
            tied = ('<tied type="stop"/>' if tie_stop else "") + \
                ('<tied type="start"/>' if tie_start else "")
            out.append("<note><pitch>%s</pitch><duration>%d</duration>%s<voice>%d</voice>"
                       "%s%s</note>"
                       % (pitch_xml(pitch), value, ties, voice, type_xml,
                          ("<notations>%s</notations>" % tied) if tied else ""))
    return out


def build_musicxml(parts, bars, bpm, beats, beat_type, fifths, divisions):
    """parts: [(name, clef_sign, clef_line, midi_program, notes)]"""
    ids = ["P%d" % (i + 1) for i in range(len(parts))]
    listing = "".join(
        '<score-part id="%s"><part-name>%s</part-name><score-instrument id="%s-I1">'
        '<instrument-name>%s</instrument-name></score-instrument>'
        '<midi-instrument id="%s-I1"><midi-channel>%d</midi-channel>'
        '<midi-program>%d</midi-program></midi-instrument></score-part>'
        % (pid, name, pid, name, pid, i + 1, program)
        for i, (pid, (name, _, _, program, _)) in enumerate(zip(ids, parts)))
    bar_slots = beats * divisions
    bodies = []
    for pid, (name, clef_sign, clef_line, _, notes) in zip(ids, parts):
        measures = []
        for bar in range(bars):
            lines = ['<measure number="%d">' % (bar + 1)]
            if bar == 0:
                lines.append(
                    '<attributes><divisions>%d</divisions><key><fifths>%d</fifths></key>'
                    '<time><beats>%d</beats><beat-type>%d</beat-type></time>'
                    '<clef><sign>%s</sign><line>%d</line></clef></attributes>'
                    % (divisions, fifths, beats, beat_type, clef_sign, clef_line))
                lines.append('<direction placement="above"><direction-type><metronome>'
                             '<beat-unit>quarter</beat-unit><per-minute>%s</per-minute>'
                             '</metronome></direction-type><sound tempo="%s"/></direction>'
                             % (bpm, bpm))
            lines += events_xml(bar_events(notes, bar, bar_slots, divisions))
            if bar == bars - 1:
                lines.append('<barline location="right"><bar-style>light-heavy</bar-style>'
                             '</barline>')
            lines.append("</measure>")
            measures.append("\n".join(lines))
        bodies.append('<part id="%s">\n%s\n</part>' % (pid, "\n".join(measures)))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
            '"http://www.musicxml.org/dtds/partwise.dtd">\n'
            '<score-partwise version="4.0">\n<part-list>%s</part-list>\n%s\n</score-partwise>\n'
            % (listing, "\n".join(bodies)))


def stage_draft(run: str, args, state: dict) -> None:
    """Build a MusicXML draft from the note candidates."""
    notes_path = os.path.join(run, "notes.json")
    if not os.path.exists(notes_path):
        print("draft skipped: no notes.json (run --notes)")
        return
    analysis = state.get("analysis") or {}
    bpm = args.bpm or analysis.get("quarter_bpm") or 120.
    phase = args.phase if args.phase is not None else analysis.get("quarter_phase_s") or 0.
    beats, beat_type = (4, 4)
    if args.meter:
        beats, beat_type = (int(x) for x in args.meter.split("/"))
    key = args.key or (analysis.get("key_candidates") or [{"key": "C major"}])[0]["key"]
    fifths = key_fifths(key)
    grid = args.grid  # beats per slot
    divisions = int(round(1 / grid))
    notes = json.load(open(notes_path, encoding="utf-8"))
    # One part per stem, each from its own stem: the vocals stem is the melody
    # and the bass stem the low line. Splitting one stem by register and then
    # comparing those halves with the other stem measures nothing.
    if args.part_stem:
        chosen = [args.part_stem]
    elif "vocals" in notes and "bass" in notes:
        chosen = ["vocals", "bass"]
    elif "vocals" in notes:
        chosen = ["vocals"]
    else:
        chosen = [sorted(notes)[0]]
    # part name, clef, clef line, MIDI program, stem
    layout = {"vocals": ("Soprano", "G", 2, 53), "bass": ("Violoncello", "F", 4, 43),
              "other": ("Piano", "G", 2, 0), "drums": ("Percussion", "G", 2, 0)}
    # Basic Pitch fragments a held note into short pieces; the tracker's own
    # notes are already one per heard note, and merging those would drop real
    # repeated notes (78 of 309 on one vocal stem).
    if getattr(args, "notes_source", "basic-pitch") == "basic-pitch":
        chosen_notes = {stem: merge_fragments(notes[stem]) for stem in chosen}
    else:
        chosen_notes = {stem: list(notes[stem]) for stem in chosen}
        if getattr(args, "fix_octaves", False):
            for stem in list(chosen_notes):
                path = os.path.join(run, "stems", stem + ".wav")
                if os.path.exists(path):
                    chosen_notes[stem], lifted = fix_subharmonic_octaves(chosen_notes[stem], path)
                    if lifted:
                        print("  %-7s %d subharmonic notes lifted an octave" % (stem, lifted))
    if getattr(args, "vibrato_merge", False):
        chosen_notes = {stem: merge_vibrato(rows) for stem, rows in chosen_notes.items()}
    if args.phase is None:
        # The analysis phase marks a beat in the envelope, not where the notes
        # start; snap the grid to the notes themselves.
        phase = refine_phase(list(chosen_notes.values()), bpm, grid, phase)
    parts, last = [], 1
    for stem in chosen:
        selected = quantise(chosen_notes[stem], bpm, phase, grid)
        last = max(last, max((e for _, e, _ in selected), default=1))
        name, sign, line, program = layout.get(stem, (stem.title(), "G", 2, 0))
        parts.append((name, sign, line, program, selected, stem))
    bar_slots = beats * divisions
    bars = max(1, -(-last // bar_slots))
    xml = build_musicxml([(p[0], p[1], p[2], p[3], p[4]) for p in parts], bars, bpm, beats,
                         beat_type, fifths, divisions)
    target = os.path.join(run, args.draft_name)
    with open(target, "w", encoding="utf-8") as handle:
        handle.write(xml)
    state["draft"] = {"file": args.draft_name, "bpm": bpm, "phase_s": phase,
                      "meter": "%d/%d" % (beats, beat_type), "key": key,
                      "grid_beats": grid, "bars": bars,
                      "parts": [{"name": p[0], "notes": len(p[4]), "stem": p[5]} for p in parts]}
    print("draft -> %s (%d bars, %d notes)" % (target, bars, sum(len(p[4]) for p in parts)))


def stage_render(run: str, args, state: dict) -> None:
    """Render the draft to WAV with compare.py (no Dorico)."""
    draft = state.get("draft", {}).get("file")
    if not draft or not os.path.exists(os.path.join(run, draft)):
        print("render skipped: no draft (run --draft)")
        return
    score = cmp.render_score(os.path.join(run, draft), cmp.RENDER_GAP_S)
    folder = os.path.join(run, "render")
    os.makedirs(folder, exist_ok=True)
    stems = {p["name"]: p.get("stem") for p in state.get("draft", {}).get("parts", [])}
    out = {}
    for part in score["parts"]:
        audio = cmp.synthesize(part["notes"], score["end_s"], gap=cmp.RENDER_GAP_S)
        import soundfile as sf
        wav = "%s-%s.wav" % (os.path.splitext(draft)[0], part["slug"])
        sf.write(os.path.join(folder, wav), audio, cmp.RENDER_RATE, subtype="PCM_16")
        csv = "%s-%s-events.csv" % (os.path.splitext(draft)[0], part["slug"])
        rows = cmp.render_events(part)
        with open(os.path.join(folder, csv), "w", newline="", encoding="utf-8") as target:
            import csv as _csv
            writer = _csv.DictWriter(target, list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        out[part["name"]] = {"wav": wav, "events": csv, "notes": len(part["notes"]),
                             "slug": part["slug"], "stem": stems.get(part["name"])}
    state["render"] = {"folder": "render", "end_s": round(score["end_s"], 2),
                       "gap_s": cmp.RENDER_GAP_S,
                       "measure_problems": score["measure_problems"], "parts": out}
    print("render -> %s (%d parts)" % (folder, len(out)))


def stage_compare(run: str, args, state: dict) -> None:
    """Detector ceiling on the render, then each part against its own stem."""
    rendered = state.get("render")
    if not rendered:
        print("compare skipped: nothing rendered")
        return
    cache = cmp.Path(os.path.join(REPO, "work", "cache"))
    ceiling, accuracy = {}, {}
    for name, part in rendered["parts"].items():
        wav = os.path.join(run, rendered["folder"], part["wav"])
        events_path = os.path.join(run, rendered["folder"], part["events"])
        try:
            data, _ = cmp.analyze(cmp.Path(wav), 0., None, cache)
        except ValueError as exc:
            ceiling[name] = {"written": 0, "detected": 0, "matched": 0, "f1": 0.0,
                             "merged": 0, "missed": 0, "extra": 0, "split": 0,
                             "boundary": 0, "median_onset_ms": 0.0, "error": str(exc)}
            continue
        notes = [cmp.Note(**item) for item in data["notes"]]
        events = cmp.read_event_map(cmp.Path(events_path))
        check = cmp.check_detector(notes, events, cmp.match_written(notes, events))
        ceiling[name] = {"written": check["written_events"], "detected": check["detections"],
                         "matched": check["matched"], "f1": round(check["f1"], 3),
                         "merged": check["merged_count"], "missed": check["missed_count"],
                         "extra": check["extra_count"], "split": check["split_count"],
                         "boundary": check["boundary_count"],
                         "median_onset_ms": check["median_onset_ms"]}
        # Compare the part with the stem it was drafted from, not a guess.
        stem = args.stem_map.get(name.lower()) if args.stem_map else None
        if stem is None:
            stem = part.get("stem") or {"soprano": "vocals", "violoncello": "bass",
                                         "voice": "vocals"}.get(name.lower(), "vocals")
        stem_path = os.path.join(run, "stems", stem + ".wav")
        if not os.path.exists(stem_path):
            continue
        # The tracker only hears 120-2400 Hz (MIDI 46.5-98). A part mostly below
        # that is not measurable by this tool, and a low F1 would be an artefact.
        # Measure the *written* pitches (the events), not the detected ones: the
        # detected ones are by definition the pitches the tracker could hear.
        pitches = np.array([e["pitch"] for e in events]) if events else np.array([])
        below = int(np.sum(pitches < cmp.TRACKER_LOW)) if len(pitches) else 0
        out_of_range = (below / len(pitches)) if len(pitches) else 0.
        try:
            reference, _ = cmp.analyze(cmp.Path(stem_path), 0., None, cache)
        except ValueError as exc:
            # A stem the tracker cannot hear (mostly below its 120 Hz floor, or
            # unpitched) has no reference notes to compare against. Record the
            # reason rather than aborting the whole run.
            accuracy[name] = {"stem": stem, "f1": None, "precision": None,
                              "recall": None, "f1_with_ends": None,
                              "tuning_cents": None,
                              "below_tracker_pct": round(100 * out_of_range, 0),
                              "measurable": False, "error": str(exc),
                              "causes": {}, "f1_variants": {}}
            continue
        result = cmp.compare(reference, data, events)
        accuracy[name] = {"stem": stem,
                          "f1": round(result["note_match"]["onset_pitch"]["f1"], 3),
                          "precision": round(result["note_match"]["onset_pitch"]["precision"], 3),
                          "recall": round(result["note_match"]["onset_pitch"]["recall"], 3),
                          "f1_with_ends": round(result["note_match"]["onset_pitch_offset"]["f1"], 3),
                          "tuning_cents": round(result["diagnostics"]["tuning_cents"], 1),
                          "below_tracker_pct": round(100 * out_of_range, 0),
                          "measurable": bool(out_of_range < .5),
                          "causes": result["diagnostics"]["causes"],
                          "f1_variants": {k: round(v, 3) for k, v in
                                          result["diagnostics"]["f1_variants"].items()}}
    state["compare"] = {"ceiling": ceiling, "accuracy": accuracy}
    print("compare -> ceiling %s" % ", ".join("%s %.2f" % (k, v["f1"]) for k, v in ceiling.items()))


# --------------------------------------------------------------------------- report blocks


def blocks_for(state: dict, args, included) -> list:
    blocks = [("title", "Transcription report — %s" % os.path.basename(state.get("run", "")))]
    source = state.get("source")
    if "source" in included and source:
        blocks.append(("h2", "Source"))
        blocks.append(("table", ["Field", "Value"], [
            ["File", source.get("file", "")], ["Origin", str(source.get("origin", ""))],
            ["Duration", "%.2f s" % source.get("duration_s", 0)],
            ["Sample rate", str(source.get("sample_rate", ""))],
            ["Channels", str(source.get("channels", ""))],
            ["SHA-256 (16)", source.get("sha256", "")]]))
    stems = state.get("stems")
    if "stems" in included and stems:
        blocks.append(("h2", "Stems (HTDemucs)"))
        rows = []
        for role in ROLES:
            info = stems.get("stems", {}).get(role)
            if info:
                rows.append([role, "%.1f" % info["rms_db"], "%.3f" % info["peak"],
                             "%.2f s" % info["duration_s"]])
        blocks.append(("table", ["Role", "RMS dBFS", "Peak", "Duration"], rows))
        blocks.append(("para", "Verification: corr(reference, sum of stems) = **%.4f** "
                               "(rms %.4f vs %.4f) — %s" % (
                                   stems.get("corr", 0), stems.get("rms_reference", 0),
                                   stems.get("rms_sum", 0),
                                   "OK" if stems.get("ok") else "FAILED")))
        blocks.append(("para", "Group `%s` (prompt `%s`)." % (stems.get("group_id", ""),
                                                             stems.get("prompt", ""))))
    analysis = state.get("analysis")
    if "analysis" in included and analysis:
        blocks.append(("h2", "Tempo, meter, key"))
        blocks.append(("table", ["Lag s", "Autocorrelation", "BPM"],
                       [[str(p["lag_s"]), str(p["ac"]), str(p["bpm"])]
                        for p in analysis.get("autocorrelation_peaks", [])[:8]]))
        blocks.append(("para", "Pulse **%.2f BPM** (period %.4f s, phase %.4f s, ac %s)." % (
            analysis["pulse_bpm"], analysis["pulse_period_s"], analysis["pulse_phase_s"],
            analysis.get("pulse_ac"))))
        if analysis.get("pulse_rivals"):
            blocks.append(("para", "Near-tie rivals: " + ", ".join(
                "%.2f BPM (ac %s)" % (p["bpm"], p["ac"]) for p in analysis["pulse_rivals"])
                + " — the 2:1 choice needs the draft's onsets or a published tempo."))
        alternate = analysis.get("alternation") or {}
        blocks.append(("para", "Alternation: **%s** (next %s, two %s, margin %s)." % (
            alternate.get("verdict", "n/a"), alternate.get("next_pulse"),
            alternate.get("two_pulses"), alternate.get("margin"))))
        blocks.append(("para", "Quarter tempo **%.2f BPM**, period %.4f s, phase %.4f s." % (
            analysis["quarter_bpm"], analysis["quarter_period_s"], analysis["quarter_phase_s"])))
        blocks.append(("para", "Accent mod 4 %s; mod 8 %s. Chroma similarity by pulse lag %s." % (
            analysis.get("accent_mod4"), analysis.get("accent_mod8"),
            analysis.get("chroma_similarity_by_pulse_lag"))))
        keys = analysis.get("key_candidates") or []
        blocks.append(("para", "Key: **%s** (%s)." % (keys[0]["key"], keys[0]["correlation"])
                       if keys else "Key: n/a"))
    notes = state.get("notes")
    if "notes" in included and notes:
        blocks.append(("h2", "Candidate notes (Basic Pitch)"))
        rows = []
        for role, info in notes.items():
            span = "%.0f–%.0f" % tuple(info["range"]) if info.get("range") else "—"
            rows.append([role, str(info["count"]), span, str(info.get("median_pitch"))])
        blocks.append(("table", ["Stem", "Notes", "Pitch range", "Median"], rows))
    draft = state.get("draft")
    if "draft" in included and draft:
        blocks.append(("h2", "Draft"))
        blocks.append(("para", "`%s` — %d bars, %s at %.2f BPM, phase %.3f s, key %s, grid %.3f beat." % (
            draft["file"], draft["bars"], draft["meter"], draft["bpm"], draft["phase_s"],
            draft["key"], draft["grid_beats"])))
        blocks.append(("table", ["Part", "Notes"],
                       [[p["name"], str(p["notes"])] for p in draft.get("parts", [])]))
        problems = (state.get("render") or {}).get("measure_problems") or []
        if problems:
            blocks.append(("para", "**%d measure problem(s):** " % len(problems) + ", ".join(
                "bar %d sums to %s not %s" % (p["bar"], p["got_q"], p["expected_q"])
                for p in problems[:12])))
        else:
            blocks.append(("para", "Bar-sum check: every measure sums to the bar length."))
    rendered = state.get("render")
    if "render" in included and rendered:
        blocks.append(("h2", "Render (no Dorico)"))
        blocks.append(("para", "`%s` — end %.2f s, gap %.3f s." % (
            rendered["folder"], rendered["end_s"], rendered["gap_s"])))
        blocks.append(("table", ["Part", "WAV", "Notes"],
                       [[name, part["wav"], str(part["notes"])]
                        for name, part in rendered["parts"].items()]))
    compared = state.get("compare")
    if "compare" in included and compared:
        blocks.append(("h2", "Detector ceiling (check)"))
        blocks.append(("para", "What the detector recovers from a clean render of the written "
                               "notes. About 1.0 means a lower score against a stem is the "
                               "transcription's fault."))
        rows = [[name, str(v["written"]), str(v["detected"]), "%.2f" % v["f1"],
                 str(v["merged"]), str(v["missed"]), str(v["extra"]), str(v["boundary"])]
                for name, v in compared["ceiling"].items()]
        blocks.append(("table", ["Part", "Written", "Detected", "F1", "Merged", "Missed", "Extra",
                                 "Boundary"], rows))
        if compared.get("accuracy"):
            blocks.append(("h2", "Accuracy against stems"))
            def _fmt(v, spec, suffix=""):
                return (spec % v + suffix) if v is not None else "n/a"
            rows = [[name, v["stem"], _fmt(v.get("f1"), "%.2f"),
                     _fmt(v.get("precision"), "%.2f"), _fmt(v.get("recall"), "%.2f"),
                     _fmt(v.get("f1_with_ends"), "%.2f"),
                     _fmt(v.get("tuning_cents"), "%+.1f")]
                    for name, v in compared["accuracy"].items()]
            blocks.append(("table", ["Part", "Stem", "F1", "Precision", "Recall",
                                     "F1 with ends", "Tuning cents"], rows))
            for name, v in compared["accuracy"].items():
                if v.get("error"):
                    blocks.append(("para", "**%s not measurable:** %s" % (name, v["error"])))
                    continue
                blocks.append(("para", "%s causes: %s. F1 variants: %s." % (
                    name, v["causes"], v["f1_variants"])))
                if not v.get("measurable", True):
                    blocks.append(("para", "**%s F1 is not a transcription measure:** %.0f %% of its "
                                           "notes are below the tracker's 120 Hz floor (MIDI %.1f), "
                                           "so the tracker cannot hear them. Transpose the part up "
                                           "an octave for measurement, or judge it by ear." % (
                                               name, v["below_tracker_pct"], cmp.TRACKER_LOW)))
    dorico = state.get("dorico")
    if "dorico" in included and dorico:
        blocks.append(("h2", "Dorico"))
        blocks.append(("para", "Project `%s`, Project Info **%s**, flow `%s`, player %s." % (
            dorico.get("project", ""), dorico.get("version", ""), dorico.get("flow", ""),
            dorico.get("player", ""))))
        blocks.append(("para", "Exported MusicXML: `%s` — %d measures, %d implicit (X) measures." % (
            dorico.get("export", ""), dorico.get("export_measures", 0),
            dorico.get("export_implicit_measures", 0))))
        check = dorico.get("check") or {}
        if check:
            blocks.append(("table", ["Written", "Detected", "Matched", "F1", "Merged",
                                     "Boundary"],
                           [[str(check.get("written", "")), str(check.get("detected", "")),
                             str(check.get("matched", "")), "%.2f" % check.get("f1", 0),
                             str(check.get("merged", "")), str(check.get("boundary", ""))]]))
            blocks.append(("para", "`compare.py check` on the exported score re-rendered at its "
                                   "own tempo (attack ±100 ms, pitch ±50 cents)."))
        accuracy = dorico.get("accuracy_vs_vocals") or {}
        if accuracy:
            blocks.append(("para", "Dorico export against the vocals stem: F1 **%.2f** "
                                   "(with ends %.2f), offset %.2f s. Report: `%s`." % (
                                       accuracy.get("f1", 0), accuracy.get("f1_with_ends", 0),
                                       accuracy.get("offset_s", 0),
                                       accuracy.get("comparison", ""))))
    if "next" in included:
        blocks.append(("h2", "Next steps"))
        steps = []
        if not state.get("stems"):
            steps.append("separate the recording: `--separate`, call `generate_audio(workflow="
                         "\"separate\")`, then `--fetch-stems`")
        elif not state.get("notes"):
            steps.append("re-run without `--skip notes` so Basic Pitch writes notes.json")
        if not state.get("analysis"):
            steps.append("re-run without `--skip analysis` for tempo, phase and key")
        if not state.get("draft"):
            steps.append("re-run so the draft stage writes draft.musicxml")
        if not state.get("compare"):
            steps.append("re-run so the render and compare stages fill in the ceiling and accuracy")
        if state.get("compare") and state.get("draft"):
            if not state.get("dorico"):
                steps.append("edit the MusicXML generator in transcribe.py, then re-run with "
                             "`--skip notes --force` and repeat until the ceiling is ~1.0 and "
                             "the stem F1 stops improving")
                steps.append("then import the MusicXML into Dorico, verify clefs and routing, "
                             "export the WAV and compare once more against the recording")
            else:
                steps.append("export the Dorico WAV (File > Export > Audio) and compare it with "
                             "the reference; that step is GUI-only")
                steps.append("listen to the source and the render before changing notation")
        blocks.append(("list", steps or ["nothing left in the headless loop — import into "
                                          "Dorico for the final check"]))
    return blocks


def escape(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def inline(text: str) -> str:
    """Tiny **bold** and `code` markup, escaped."""
    out = escape(text)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"`(.+?)`", r"<code>\1</code>", out)
    return out


def render_markdown(blocks) -> str:
    lines = []
    for block in blocks:
        kind = block[0]
        if kind == "title":
            lines += ["# " + block[1], ""]
        elif kind == "h2":
            lines += ["## " + block[1], ""]
        elif kind == "para":
            lines += [block[1], ""]
        elif kind == "list":
            lines += ["- " + item for item in block[1]] + [""]
        elif kind == "table":
            headers, rows = block[1], block[2]
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("|" + "|".join([":--"] * len(headers)) + "|")
            for row in rows:
                lines.append("| " + " | ".join(str(c) for c in row) + " |")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


HTML_HEAD = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Transcription report</title>
<style>
:root { --ink:#1c2430; --muted:#5c6b7a; --line:#d8e0e8; --bg:#f6f8fa; --accent:#2f6f9f; }
body { font: 15px/1.55 -apple-system, Segoe UI, Roboto, sans-serif; color: var(--ink);
       max-width: 980px; margin: 2rem auto; padding: 0 1.25rem; }
h1 { font-size: 1.6rem; border-bottom: 2px solid var(--accent); padding-bottom: .3rem; }
h2 { font-size: 1.15rem; margin-top: 2rem; color: var(--accent); }
table { border-collapse: collapse; margin: .8rem 0 1.2rem; width: 100%; font-size: .93rem; }
th { text-align: left; background: var(--bg); border-bottom: 2px solid var(--line); padding: .45rem .6rem; }
td { border-bottom: 1px solid var(--line); padding: .4rem .6rem; }
tr:nth-child(even) td { background: #fbfcfd; }
code { background: var(--bg); padding: .1rem .35rem; border-radius: 3px; font-size: .9em; }
strong { color: #16202b; }
ul { padding-left: 1.2rem; }
li { margin: .3rem 0; }
p { margin: .6rem 0; }
</style></head><body>
"""


def render_html(blocks) -> str:
    lines = [HTML_HEAD]
    for block in blocks:
        kind = block[0]
        if kind == "title":
            lines.append("<h1>%s</h1>" % inline(block[1]))
        elif kind == "h2":
            lines.append("<h2>%s</h2>" % inline(block[1]))
        elif kind == "para":
            lines.append("<p>%s</p>" % inline(block[1]))
        elif kind == "list":
            lines.append("<ul>" + "".join("<li>%s</li>" % inline(item) for item in block[1])
                         + "</ul>")
        elif kind == "table":
            headers, rows = block[1], block[2]
            lines.append("<table><thead><tr>" + "".join("<th>%s</th>" % escape(h)
                                                       for h in headers) + "</tr></thead><tbody>")
            for row in rows:
                lines.append("<tr>" + "".join("<td>%s</td>" % escape(c) for c in row) + "</tr>")
            lines.append("</tbody></table>")
    lines.append("</body></html>")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(
        description="One command for the audio -> MusicXML -> Dorico transcription loop.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Stages run by default when their inputs exist; use --skip to drop one.\n"
               "Report sections: %s" % ", ".join(SECTIONS))
    parser.add_argument("run", help="this transcription's own folder, e.g. runs/<name> "
                                     "(one folder per recording)")
    parser.add_argument("--url", help="YouTube (or other) URL to download and convert")
    parser.add_argument("--audio", help="existing audio file to convert to reference.wav")
    parser.add_argument("--yt-dlp", help="path to yt-dlp (default: on PATH)")
    parser.add_argument("--ffmpeg", help="path to ffmpeg (default: on PATH)")
    parser.add_argument("--name", help="name used to find the separation in Studio's gallery")
    parser.add_argument("--separate", action="store_true",
                        help="register the recording with Unsloth Studio and print the input_id")
    parser.add_argument("--fetch-stems", action="store_true",
                        help="copy the newest separation into stems/ and verify it")
    parser.add_argument("--bpm", type=float, help="override the tempo for the draft")
    parser.add_argument("--meter", help="override the meter, e.g. 4/4")
    parser.add_argument("--key", help="override the key, e.g. 'D minor'")
    parser.add_argument("--grid", type=float, default=.125,
                        help="quantise grid in beats (default 0.125 = a 32nd in 4/4)")
    parser.add_argument("--phase", type=float, help="override beat phase in seconds")
    parser.add_argument("--part-stem", help="draft from this stem only (default: vocals + bass)")
    parser.add_argument("--draft-name", default="draft.musicxml")
    parser.add_argument("--stem-map", help="part=stem pairs, e.g. Soprano=vocals,"
                                           "Violoncello=bass")
    parser.add_argument("--basic-pitch-pkgs", help="folder holding basic_pitch + onnxruntime")
    parser.add_argument("--notes-source", choices=("basic-pitch", "tracker"), default="basic-pitch",
                        help="note candidates: Basic Pitch (polyphonic, default) or the tracker "
                             "(monophonic lines, matches the ceiling's detector)")
    parser.add_argument("--vibrato-merge", action="store_true",
                        help="join vibrato splits in tracker notes (same held note, small pitch "
                             "change under 100 cents) so a held note is not written as 16ths")
    parser.add_argument("--fix-octaves", action="store_true",
                        help="lift tracker notes heard an octave low (2f has more energy than f)")
    parser.add_argument("--bp-onset", type=float, default=.5,
                        help="Basic Pitch onset threshold (default 0.5)")
    parser.add_argument("--bp-frame", type=float, default=.3,
                        help="Basic Pitch frame threshold (default 0.3)")
    parser.add_argument("--bp-min-length", type=int, default=58,
                        help="Basic Pitch minimum note length in ms (default 58)")
    parser.add_argument("--skip", default="", help="comma list of stages to skip: "
                                                  "source,stems,analysis,notes,draft,render,compare")
    parser.add_argument("--force", action="store_true", help="redo stages already in run.json")
    parser.add_argument("--include", default="", help="comma list of report sections to include")
    parser.add_argument("--exclude", default="", help="comma list of report sections to exclude")
    parser.add_argument("--report", choices=("md", "html", "both"), default="md",
                        help="report format (default md)")
    parser.add_argument("--no-report", action="store_true")
    args = parser.parse_args()

    run = os.path.abspath(args.run)
    os.makedirs(run, exist_ok=True)
    state = load_state(run)
    state["run"] = run
    discover(run, state)
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    if args.stem_map:
        args.stem_map = dict(part.split("=", 1) for part in args.stem_map.split(","))
    else:
        args.stem_map = None

    def want(stage):
        return stage not in skip

    if want("source") and (args.url or args.audio or not os.path.exists(
            os.path.join(run, "reference.wav"))):
        stage_source(run, args, state)
    if args.separate:
        stage_separate(run, args, state)
    if args.fetch_stems:
        stage_fetch_stems(run, args, state)
    if want("analysis") and (args.force or not state.get("analysis")):
        if os.path.exists(os.path.join(run, "reference.wav")):
            stage_analysis(run, args, state)
    if want("notes") and (args.force or not state.get("notes")):
        if os.path.exists(os.path.join(run, "stems")) or os.path.exists(
                os.path.join(run, "reference.wav")):
            stage_notes(run, args, state)
    if want("draft") and (args.force or not state.get("draft")):
        if os.path.exists(os.path.join(run, "notes.json")):
            stage_draft(run, args, state)
    if want("render") and (args.force or not state.get("render")):
        if state.get("draft"):
            stage_render(run, args, state)
    if want("compare") and (args.force or not state.get("compare")):
        if state.get("render"):
            stage_compare(run, args, state)
    save_state(run, state)

    if args.no_report:
        return
    included = set(SECTIONS)
    if args.include:
        included = {s.strip() for s in args.include.split(",") if s.strip()} & set(SECTIONS)
    if args.exclude:
        included -= {s.strip() for s in args.exclude.split(",") if s.strip()}
    blocks = blocks_for(state, args, included)
    if args.report in ("md", "both"):
        path = os.path.join(run, "report.md")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(render_markdown(blocks))
        print("report -> %s" % path)
    if args.report in ("html", "both"):
        path = os.path.join(run, "report.html")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(render_html(blocks))
        print("report -> %s" % path)


if __name__ == "__main__":
    main()
