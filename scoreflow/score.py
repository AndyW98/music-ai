"""Write a readable score from a saved performance. No inference is run."""

from collections import defaultdict
import itertools
import json
from pathlib import Path
import subprocess

from .audio_rhythm import analyze_audio
from .beats import read_beats
from .engrave import export_pdf, find_musescore
from .export import write_score
from .harmony import analyze_harmony
from .notation import DIV, MAX_VOICES, assign_voices, quantize
from .piano import apply_piano_mode, classify_arpeggios, estimate_sustain_pedal
from .transcribe import digest


def load_notes(path):
    notes, _ = load_performance(path)
    return notes


def load_performance(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        notes = [dict(id=int(n["id"]), track=int(n["track"]), part=str(n["part"]),
                      is_drum=bool(n["is_drum"]), start_s=float(n["start_s"]),
                      end_s=float(n["end_s"]), pitch=float(n["pitch"]),
                      velocity=int(n["velocity"]),
                      **({"confidence": float(n["confidence"])} if "confidence" in n else {}))
                 for n in data["notes"]]
    except (KeyError, TypeError) as exc:
        raise ValueError("Expected Scoreflow performance JSON") from exc
    audio_rhythm = data.get("audio_rhythm") if isinstance(data.get("audio_rhythm"), dict) else None
    return notes, audio_rhythm


def next_folder(root, prefix="score-"):
    root.mkdir(parents=True, exist_ok=True)
    for number in itertools.count(1):
        folder = root / f"{prefix}{number:03d}"
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder


def compute_measure_confidence(parts, lengths, rhythm, notes_by_id):
    """Per-measure confidence and uncertainty flags for interactive review in the web UI."""
    pickup = int(round(rhythm.get("pickup_q", 0) * DIV))
    all_events = [e for staves in parts.values() for events in staves.values() for e in events]
    origin = 0
    measures = []
    rhythm_conf = float((rhythm.get("confidence") or {}).get("overall", 0.75))
    for idx, length in enumerate(lengths):
        bar_num = idx if pickup else idx + 1
        in_bar = [e for e in all_events if origin <= e["start"] < origin + length]
        flags = []
        if not in_bar:
            measures.append({"bar": bar_num, "start_tick": origin, "end_tick": origin + length,
                             "notes": 0, "confidence": round(rhythm_conf, 3), "flags": []})
            origin += length
            continue
        h_confs = [float(e.get("harmonic_confidence", 0.85)) for e in in_bar]
        n_confs = []
        for e in in_bar:
            src_confs = [notes_by_id[i]["confidence"] for i in e["ids"]
                         if i in notes_by_id and "confidence" in notes_by_id[i]]
            if src_confs:
                n_confs.append(sum(src_confs) / len(src_confs))
        mean_h = sum(h_confs) / len(h_confs)
        mean_n = sum(n_confs) / len(n_confs) if n_confs else 0.85
        bar_conf = 0.45 * rhythm_conf + 0.30 * mean_n + 0.25 * mean_h
        if any(e.get("harmonic_confidence", 1.0) < 0.50 for e in in_bar):
            flags.append("chromatic_outlier")
        if n_confs and min(n_confs) < 0.55:
            flags.append("low_model_confidence")
        # Flag wide one-hand stretch in this bar.
        by_chord = defaultdict(list)
        for e in in_bar:
            by_chord[(e.get("part"), e.get("staff", 1), e["start"])].append(e["pitch"])
        if any(max(ps) - min(ps) > 16 for ps in by_chord.values()):
            flags.append("wide_hand_stretch")
            bar_conf *= 0.85
        measures.append({
            "bar": bar_num,
            "start_tick": origin,
            "end_tick": origin + length,
            "notes": len(in_bar),
            "confidence": round(max(0.05, min(0.99, bar_conf)), 3),
            "flags": flags,
        })
        origin += length
    return measures


def review_items(parts, rhythm, given, piano, tapped):
    """Decisions a musician should check, in plain words."""
    def plural(count, noun):
        return f"{count} {noun}{'s' * (count != 1)}"
    items = []
    if not (given["qpm"] or rhythm["tempo_followed"] or rhythm["accent_grid"]) and rhythm["tempo_rival"] > .8:
        items.append(f"Tempo {rhythm['tempo_candidates'][1]:g} BPM fits almost as well.")
    if not given["key"] and len(rhythm["key_candidates"]) > 1:
        items.append(f"Key could also be {' or '.join(rhythm['key_candidates'][1:])}.")
    repeats = rhythm["bar_repeats"]
    conf = rhythm.get("confidence") or {}
    if not given["meter"] and not rhythm["accent_grid"] and (
        abs(repeats["3/4"] - repeats["4/4"] - .05) < .1
        or (conf.get("meter", 1.0) < 0.45 and rhythm.get("rhythm_source") == "audio+midi")
    ):
        items.append("Meter is uncertain between 3/4 and 4/4.")
    if not (given["phase_s"] or given["pickup_q"] or tapped):
        if rhythm.get("rhythm_source") == "audio+midi":
            source = "audio dynamics, harmonic changes and note durations"
        elif rhythm["accent_grid"]:
            source = "regular accents"
        else:
            source = "long and low notes"
        items.append(f"Bar lines are estimated from {source}. If they fall on the wrong "
                     "beat, pass --phase-s with the time of a true downbeat.")
    if count := rhythm["merged_unisons"]:
        items.append(f"{plural(count, 'attack')} merged at the same pitch and position. "
                     "Check for lost repeated notes.")
    if rhythm["flat_velocity"] and not given["meter"] and not tapped and rhythm.get("rhythm_source") != "audio+midi":
        items.append("All attacks have the same velocity. Check the meter and first downbeat "
                     "by ear or supply a beat file with downbeats.")
    swing = rhythm.get("swing") or {}
    if swing.get("detected") and not given.get("grid"):
        items.append(f"Swing feel detected (offbeat ratio {swing['ratio']:.2f}). "
                     "Check eighth-note and triplet groupings by ear.")
    if rhythm["moved_attacks"]:
        items.append(f"{plural(rhythm['moved_attacks'], 'attack')} moved more than 50 ms "
                     "to fit the grid.")
    if count := rhythm["shortened_notes"]:
        items.append(f"{plural(count, 'note')} end{'s' * (count == 1)} early, because a staff "
                     f"holds at most {MAX_VOICES} voices. --reduce writes a simpler score.")
    if piano:
        chords = defaultdict(list)
        for staff, events in parts["Piano"].items():
            for e in events:
                chords[staff, e["start"]].append(e["pitch"])
        wide = sum(max(c) - min(c) > 16 for c in chords.values())
        if wide:
            items.append(f"{plural(wide, 'chord')} wider than a tenth for one hand.")
    return items


def report_lines(title, source, rhythm, given, review, pdf, harmony=None, piano_stats=None):
    grid = {1/3: "1/3", .125: "1/8", .25: "1/4", .5: "1/2", 1.: "1"}[rhythm["grid_q"]]
    mixed = "".join(f", with {name}s in {count} beat{'s' * (count != 1)}"
                    for name in ("sixteenth", "triplet") if (count := rhythm[f"{name}_beats"]))
    if count := rhythm["thirty_second_beats"]:
        mixed += f", with thirty-seconds in {count} staff beat{'s' * (count != 1)}"
    slow, fast = min(rhythm["bar_qpm"]), max(rhythm["bar_qpm"])
    speed = f"{round(rhythm['qpm'], 2):g} BPM"
    if rhythm["tempo_followed"]:
        speed += f" on average, {slow:.0f} to {fast:.0f} by bar"
    choices = [("Tempo", speed, given["qpm"]),
               ("First beat", f"{rhythm['phase_s']:.3f} s", given["phase_s"]),
               ("Meter", rhythm["meter"], given["meter"]),
               ("Key", rhythm["key"], given["key"]),
               ("Pickup", f"{rhythm['pickup_q']:g} quarters", given["pickup_q"]),
               ("Quantizer", rhythm["quantizer"], given["quantizer"] or given["grid"]),
               ("Grid", f"{grid} quarter{mixed}", given["grid"])]
    rivals = ", ".join(f"{bpm:g}" for bpm in rhythm["tempo_candidates"]) or "none"
    checks = ["## Check by ear", "", *(f"- {item}" for item in review), ""] if review else []
    followed = rhythm["tempo_followed"]
    clock = (f"The score starts {rhythm['score_start_s']:.3f} s into the recording and follows its "
             "tempo bar by bar." if followed else "Its times follow the constant score tempo.")
    conf = rhythm.get("confidence") or {}
    conf_line = ""
    if conf:
        conf_line = (
            f"Rhythm confidence ({rhythm.get('rhythm_source', 'midi')}): "
            f"tempo {conf.get('tempo', 0):.0%}, meter {conf.get('meter', 0):.0%}, "
            f"downbeat {conf.get('downbeat', 0):.0%}, key {conf.get('key', 0):.0%}."
        )
    extra_notes = []
    if harmony:
        mods = harmony.get("modulations") or []
        if len(mods) > 1:
            keys_seq = " -> ".join(m["key"] for m in mods)
            extra_notes.append(f"- Local key regions detected: {keys_seq}")
        if chords := harmony.get("chords"):
            sample = ", ".join(c["symbol"] for c in chords[:8])
            suffix = " ..." if len(chords) > 8 else ""
            extra_notes.append(f"- Recognized harmony ({len(chords)} spans): {sample}{suffix}")
    if piano_stats and piano_stats.get("mode") != "faithful":
        extra_notes.append(
            f"- Piano mode `{piano_stats['mode']}`: {piano_stats['pedal_spans']} sustain pedal spans, "
            f"{piano_stats['pedal_trimmed']} pedal-trimmed tails, {piano_stats['span_pruned']} wide-span reductions"
        )
    return [f"# {title}", "", f"Source {source}. {rhythm['bars']} bars.", "",
            "| Setting | Value | Origin |", "|---|---|---|",
            *(f"| {name} | {value} | {'Given' if fixed else 'Followed' if followed and name == 'Tempo' else 'Estimated'} |"
              for name, value, fixed in choices), "",
            f"Tempo candidates in BPM, strongest first: {rivals}.",
            *([conf_line] if conf_line else []), "",
            f"- {rhythm['pitched_inputs']} pitched notes read",
            f"- {rhythm['merged_unisons']} merged with the same pitch and written attack",
            f"- {rhythm['drums_excluded']} percussion notes left out of the score",
            *extra_notes,
            *([f"- {pdf}"] if pdf else []), "", *checks,
            f"Written notes link to performed note ids in events.csv. {clock}"]


def score_performance(args):
    piano = args.layout == "piano"
    executable = find_musescore(args.musescore) if args.engrave == "pdf" else None
    if args.engrave == "pdf" and not executable:
        raise ValueError("MuseScore not found. Pass its path with --musescore")
    notes, embedded_audio_rhythm = load_performance(args.performance)
    fingerprint = digest(args.performance)
    audio_path = getattr(args, "audio", None)
    beat_tracker = getattr(args, "beat_tracker", "auto") or "auto"
    piano_mode = getattr(args, "piano_mode", "faithful") or "faithful"
    show_chords = bool(getattr(args, "chords", False))
    emit_pedal = bool(getattr(args, "pedal", False)) or (piano and piano_mode != "faithful")

    if beat_tracker == "midi":
        audio_rhythm = None
    elif audio_path is not None:
        audio_rhythm = analyze_audio(
            audio_path,
            qpm=args.qpm,
            phase_s=args.phase_s,
            meter=args.meter,
            tempo=args.tempo,
            backend="dsp" if beat_tracker == "auto" else beat_tracker,
        )
    elif beat_tracker == "beat-this":
        raise ValueError("--beat-tracker beat-this requires --audio PATH")
    else:
        audio_rhythm = embedded_audio_rhythm

    # Quantize first so that a rejected request leaves no folder behind.
    parts, lengths, rhythm = quantize(notes, args, audio_rhythm=audio_rhythm)
    harmony = analyze_harmony(parts, notes, rhythm)

    piano_stats = None
    if (piano or piano_mode != "faithful" or emit_pedal) and "Piano" in parts:
        pedal_spans = estimate_sustain_pedal(parts["Piano"], harmony["chords"], rhythm["bar_ticks"])
        arpeggios = classify_arpeggios(notes)
        piano_stats = apply_piano_mode(parts["Piano"], pedal_spans, mode=piano_mode)
        piano_stats["arpeggios_detected"] = len(arpeggios)
        if piano_mode == "balanced":
            for events in parts["Piano"].values():
                assign_voices(events, reduce=False)
        if emit_pedal and pedal_spans:
            rhythm["pedal_spans"] = pedal_spans

    notes_by_id = {n["id"]: n for n in notes}
    measure_confidence = compute_measure_confidence(parts, lengths, rhythm, notes_by_id)

    title = args.title or args.performance.stem
    options = {name: getattr(args, name) for name in
               ("qpm", "phase_s", "meter", "key", "pickup_q", "grid", "quantizer", "layout", "reduce", "tempo")}
    options["beats"] = args.beats.name if args.beats else None
    options["audio"] = audio_path.name if audio_path else None
    options["beat_tracker"] = beat_tracker
    options["piano_mode"] = piano_mode
    options["chords"] = show_chords
    given = {
        name: value is not None and value != "auto" and value is not False
        for name, value in options.items()
    }
    folder = next_folder(args.output or args.performance.parent)
    xml = write_score(folder, title, parts, lengths, rhythm, piano, harmony=harmony, show_chords=show_chords)
    review = review_items(
        parts, rhythm, given, piano, tapped=bool(args.beats and read_beats(args.beats)[1] is not None))
    pdf, problem = None, None
    if executable:
        try:
            pdf = export_pdf(executable, xml, folder / "score.pdf", args.engrave_timeout).name
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            detail = (getattr(exc, "stderr", None) or b"").decode(errors="replace").strip()[-300:]
            problem = " ".join(f"PDF export failed ({exc}) {detail}".split())
    data = dict(
        title=title, source=args.performance.name, sha256=fingerprint,
        options=options, rhythm=rhythm, harmony=harmony,
        measure_confidence=measure_confidence,
        **({"piano": piano_stats} if piano_stats is not None else {}),
        review=review, pdf=pdf,
    )
    (folder / "score.json").write_text(json.dumps(data, indent=2, allow_nan=False),
                                       encoding="utf-8")
    report = folder / "report.md"
    report.write_text("\n".join(report_lines(
        title, args.performance.name, rhythm, given, review,
        problem or (pdf and f"PDF {pdf}"), harmony=harmony, piano_stats=piano_stats,
    )) + "\n", encoding="utf-8")
    return report, problem
