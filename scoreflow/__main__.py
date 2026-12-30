"""Command-line entry point for offline diagnostics and evaluation."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

STUDIO_URL = ("Address of Unsloth Studio (default http://127.0.0.1:8888). "
              "Its API key is read from UNSLOTH_API_KEY")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m scoreflow")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Check local packages and device availability")
    doctor.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    doctor.add_argument("--models-dir", type=Path, help="Hash local model files recursively")
    doctor.add_argument("--probe-pdf", action="store_true", help="Run a one-bar MuseScore export")
    doctor.add_argument("--musescore", type=Path)
    doctor.add_argument("--worker", type=Path,
                        help="Python of the separate environment that has Rubato")
    evaluate = commands.add_parser("evaluate", help="Score pitched MIDI or CSV events")
    evaluate.add_argument("prediction", type=Path)
    evaluate.add_argument("--truth", required=True, type=Path)
    evaluate.add_argument("--latency-s", type=float, default=0.,
                          help="Known delay in seconds to subtract from predicted times")
    evaluate.add_argument("--group-by", choices=["part"])
    transcribe = commands.add_parser("transcribe", help="Transcribe local audio to performance MIDI")
    transcribe.add_argument("audio", type=Path)
    transcribe.add_argument("--run", required=True, help="New folder name under runs/")
    transcribe.add_argument("--engine", choices=["basic-pitch", "dettato", "rubato"], required=True,
                            help="rubato is for solo piano")
    transcribe.add_argument("--models-dir", type=Path, help="Folder of local dettato or Rubato weights")
    transcribe.add_argument("--worker", type=Path,
                            help="Python of the separate environment that has Rubato")
    transcribe.add_argument("--device", choices=["cpu", "cuda", "auto"], default="auto")
    transcribe.add_argument("--until", choices=["midi"], default="midi")
    transcribe.add_argument("--separation", choices=["none", "stems", "studio"], default="none",
                            help="stems transcribes each file in --stems-dir on its own")
    transcribe.add_argument("--stems-dir", type=Path, help="Folder of stems that sum to the audio")
    transcribe.add_argument("--studio-model",
                            help="Let a running Unsloth Studio separate the audio with this model")
    transcribe.add_argument("--studio-url", help=STUDIO_URL)
    transcribe.add_argument("--studio-dir", type=Path, help="Unsloth Studio folder")
    transcribe.add_argument("--studio-group", help="Group id of one earlier Studio separation")
    transcribe.add_argument("--keep-stems", metavar="NAMES",
                            help="Transcribe only these stems, such as vocals or vocals,bass. "
                                 "piano/other means piano, or other when there is no piano")
    transcribe.add_argument("--part-name", help="Name of the part when the engine writes only one")
    transcribe.add_argument("--start-s", type=float, default=0.)
    transcribe.add_argument("--end-s", type=float)
    studio = commands.add_parser("studio", help="List the separation models of Unsloth Studio")
    studio.add_argument("--studio-url", help=STUDIO_URL)
    benchmark = commands.add_parser("benchmark", help="Compare two performance JSON files")
    benchmark.add_argument("first", type=Path)
    benchmark.add_argument("second", type=Path)
    benchmark.add_argument("--truth", type=Path, help="Independent MIDI or CSV labels")
    score = commands.add_parser("score", help="Write MusicXML and MIDI from a performance JSON file")
    score.add_argument("performance", type=Path)
    score.add_argument("--qpm", type=float, help="Quarter notes per minute")
    score.add_argument("--tempo", choices=["auto", "steady", "follow"], default="auto",
                       help="follow tracks tempo changes. auto does so only when it fits clearly better")
    score.add_argument("--beats", type=Path,
                       help="CSV of quarter-note beats (time_s, optional downbeat 0 or 1)")
    score.add_argument("--audio", type=Path,
                       help="Audio recording for spectral-flux, tempogram and harmonic-change beat/downbeat analysis")
    score.add_argument("--beat-tracker", choices=["auto", "dsp", "beat-this", "midi"], default="auto",
                       help="Rhythm analysis backend: auto fuses audio+MIDI, dsp uses audio DSP, beat-this uses optional neural tracker, midi ignores audio")
    score.add_argument("--phase-s", type=float,
                       help="Time in seconds of the first beat of the first full bar")
    score.add_argument("--meter", choices=["2/4", "3/4", "4/4", "6/8"])
    score.add_argument("--key", help="For example 'G major' or 'D minor'")
    score.add_argument("--pickup-q", help="Pickup length in quarters, such as 1 or 1/2")
    score.add_argument("--quantizer", choices=["context", "legacy"], default="context",
                       help="Use neighboring attacks on automatic grids or reproduce legacy rounding")
    score.add_argument("--grid", choices=["auto", "1", "1/2", "1/4", "1/8", "1/3"], default="auto",
                       help="Shortest step in quarters. 1/3 writes eighth-note triplets")
    score.add_argument("--layout", choices=["parts", "piano"], default="parts")
    score.add_argument("--piano-mode", choices=["faithful", "balanced", "simplified"], default="faithful",
                       help="Piano notation style: faithful keeps exact durations, balanced trims pedaled tails, simplified keeps one playable voice per hand")
    score.add_argument("--chords", action="store_true", help="Write recognized chord symbols into the MusicXML score")
    score.add_argument("--pedal", action="store_true", help="Write estimated sustain pedal markings on piano scores")
    score.add_argument("--reduce", action="store_true", help="Keep one voice per staff")
    score.add_argument("--title")
    score.add_argument("--output", type=Path,
                       help="Parent of the new score-NNN folder (default: beside the performance)")
    score.add_argument("--engrave", choices=["none", "pdf"], default="none")
    score.add_argument("--musescore", type=Path, help="MuseScore executable for --engrave pdf")
    score.add_argument("--engrave-timeout", type=float, default=120, metavar="SECONDS")
    rhythm_cmd = commands.add_parser("rhythm", help="Estimate tempo, beats, meter, downbeats and swing from audio")
    rhythm_cmd.add_argument("audio", type=Path)
    rhythm_cmd.add_argument("--start-s", type=float, default=0.)
    rhythm_cmd.add_argument("--end-s", type=float)
    rhythm_cmd.add_argument("--qpm", type=float, help="Optional known tempo in quarter notes per minute")
    rhythm_cmd.add_argument("--phase-s", type=float, help="Optional known first downbeat in seconds")
    rhythm_cmd.add_argument("--meter", choices=["2/4", "3/4", "4/4", "6/8"])
    rhythm_cmd.add_argument("--tempo", choices=["auto", "steady", "follow"], default="auto")
    rhythm_cmd.add_argument("--beat-tracker", choices=["dsp", "beat-this"], default="dsp")
    engrave = commands.add_parser("engrave", help="Make a PDF from an existing MusicXML score")
    engrave.add_argument("score", type=Path)
    engrave.add_argument("--musescore", type=Path)
    engrave.add_argument("--output", type=Path,
                         help="Parent of the new pdf-NNN folder (default: beside the score)")
    engrave.add_argument("--engrave-timeout", type=float, default=120, metavar="SECONDS")
    scores = commands.add_parser("compare-scores", help="Compare MusicXML scores with a correct one")
    scores.add_argument("scores", nargs="+", type=Path)
    scores.add_argument("--truth", required=True, type=Path)
    suite = commands.add_parser("eval-suite", help="Run reproducible dev/held-out evaluation over a dataset manifest")
    suite.add_argument("manifest", type=Path, help="JSON manifest with dev and held_out entries")
    suite.add_argument("--split", choices=["all", "dev", "held_out"], default="all")
    suite.add_argument("--beat-tracker", choices=["auto", "dsp", "beat-this", "midi"], default="auto")
    suite.add_argument("--quantizer", choices=["context", "legacy"], default="context")
    datasets = commands.add_parser("datasets", help="List supported real-world benchmark datasets or build a local manifest")
    datasets.add_argument("--build", choices=["asap", "maestro", "slakh"],
                          help="Build a dev/held_out manifest from an existing local dataset folder")
    datasets.add_argument("--source", type=Path, help="Local dataset root directory for --build")
    datasets.add_argument("--manifest-out", type=Path, help="Destination path for generated manifest JSON")
    datasets.add_argument("--max-entries", type=int, help="Optional cap on entries (or per split)")
    datasets.add_argument("--require-audio", action="store_true", help="For ASAP: include only performances with audio")
    ensemble = commands.add_parser("ensemble", help="Combine multiple performance JSON runs with confidence scoring")
    ensemble.add_argument("performances", nargs="+", type=Path, help="Two or more performance.json files for the same audio")
    ensemble.add_argument("--instrument", choices=["general", "piano", "vocals", "drums"], default="general")
    ensemble.add_argument("--mode", choices=["faithful", "balanced", "strict"], default="balanced",
                          help="faithful keeps all notes, balanced filters low-confidence errors, strict requires consensus")
    ensemble.add_argument("--min-confidence", type=float, help="Optional explicit confidence cutoff (0..1)")
    refine = commands.add_parser("refine", help="Iteratively verify and refine a score against original polyphonic audio")
    refine.add_argument("audio", type=Path, help="Original audio recording")
    refine.add_argument("performance", type=Path, help="Initial performance.json")
    refine.add_argument("--max-iterations", type=int, default=3)
    refine.add_argument("--min-improvement", type=float, default=0.005)
    refine.add_argument("--qpm", type=float)
    refine.add_argument("--phase-s", type=float)
    refine.add_argument("--meter", default="auto")
    refine.add_argument("--key", default="auto")
    refine.add_argument("--piano-mode", choices=["faithful", "balanced", "simplified"], default="faithful")
    refine.add_argument("--chords", action="store_true")
    refine.add_argument("--pedal", action="store_true")
    rollback = commands.add_parser("rollback", help="Roll back an active refine revision to an earlier preserved revision")
    rollback.add_argument("refine_dir", type=Path, help="Refine output directory containing history.json")
    rollback.add_argument("--to", required=True, dest="revision", help="Target revision name (e.g. revision-000)")
    web = commands.add_parser("web", help="Open the local browser interface")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8765, help="0 picks any free port")
    web.add_argument("--no-browser", action="store_true", help="Only print the link")
    web.add_argument("--allow-dir", type=Path, action="append", default=[],
                     help="Another folder whose files the page may open. Repeatable")
    web.add_argument("--allow-remote", action="store_true",
                     help="Permit a --host that other machines can reach")
    for command in (doctor, evaluate, benchmark, scores, suite, ensemble, refine):
        command.add_argument("--output", type=Path, default=Path("outputs"))
    args = parser.parse_args(argv)
    try:
        if args.command == "web":
            from .web.server import serve
            return serve(args.host, args.port, not args.no_browser, args.allow_dir,
                         args.allow_remote)
        if args.command == "studio":
            from .studio import KEY, describe
            found = describe(args.studio_url, os.environ.get(KEY))
            print(json.dumps(found, indent=2))
            return 0 if found["ready"] else 2
        if args.command == "engrave":
            from .engrave import engrave_score
            print(engrave_score(args.score, args.musescore, args.output, args.engrave_timeout))
            return 0
        if args.command == "benchmark":
            from .benchmark import benchmark as compare_runs
            print(compare_runs(args.first, args.second, args.truth, args.output))
            return 0
        if args.command == "transcribe":
            from .transcribe import transcribe_audio
            print(transcribe_audio(args))
            return 0
        if args.command == "compare-scores":
            from .scorediff import write_comparison
            print(write_comparison(args.scores, args.truth, args.output))
            return 0
        if args.command == "ensemble":
            from .ensemble import write_ensemble
            print(write_ensemble(
                args.performances, output=args.output, instrument=args.instrument,
                mode=args.mode, min_confidence=args.min_confidence,
            ))
            return 0
        if args.command == "refine":
            from .correct import refine_score
            from .score import next_folder
            folder = next_folder(args.output, prefix="refine-")
            opts = {
                "qpm": args.qpm,
                "phase_s": args.phase_s,
                "meter": args.meter,
                "key": args.key,
                "piano_mode": args.piano_mode,
                "chords": args.chords,
                "pedal": args.pedal,
            }
            refine_score(
                args.audio, args.performance, folder,
                max_iterations=args.max_iterations,
                min_improvement=args.min_improvement,
                score_options=opts,
            )
            print(folder / "correction-report.md")
            return 0
        if args.command == "rollback":
            from .correct import rollback_revision
            history = rollback_revision(args.refine_dir, args.revision)
            print(json.dumps({
                "active_revision": history["active_revision"],
                "rollbacks": history["rollbacks"],
            }, indent=2))
            return 0
        if args.command == "eval-suite":
            from .eval_suite import run_eval_suite
            print(run_eval_suite(args.manifest, args.output, args.split, args.beat_tracker, args.quantizer))
            return 0
        if args.command == "datasets":
            from .eval_suite import (
                DATASET_CATALOG,
                build_asap_manifest,
                build_maestro_manifest,
                build_slakh_manifest,
            )
            if not args.build:
                print(json.dumps(DATASET_CATALOG, indent=2))
                return 0
            if not args.source:
                raise ValueError("--build requires --source PATH")
            if args.build == "asap":
                manifest = build_asap_manifest(
                    args.source, require_audio=args.require_audio, max_entries=args.max_entries,
                )
            elif args.build == "maestro":
                manifest = build_maestro_manifest(args.source, max_per_split=args.max_entries)
            else:
                manifest = build_slakh_manifest(args.source, max_per_split=args.max_entries)
            text = json.dumps(manifest, indent=2)
            if args.manifest_out:
                args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
                args.manifest_out.write_text(text + "\n", encoding="utf-8")
                print(args.manifest_out)
            else:
                print(text)
            return 0
        if args.command == "rhythm":
            from .audio_rhythm import analyze_audio
            found = analyze_audio(
                args.audio, start_s=args.start_s, end_s=args.end_s,
                qpm=args.qpm, phase_s=args.phase_s, meter=args.meter,
                tempo=args.tempo, backend=args.beat_tracker,
            )
            print(json.dumps(found, indent=2))
            return 0
        if args.command == "score":
            from .score import score_performance
            report, problem = score_performance(args)
            print(report)
            if problem:
                print(problem, file=sys.stderr)
            return 2 if problem else 0
        if args.command == "doctor":
            from .doctor import inspect_environment, probe_pdf
            info = inspect_environment(args.device, args.models_dir)
            if args.worker:
                from . import rubato
                from .transcribe import digest
                try:
                    info["rubato"] = rubato.inspect(args.worker, args.models_dir, digest)
                    if info["rubato"]["checkpoint"] is False:
                        info["errors"].append("rubato.ckpt does not match the v1 release checksum")
                except (OSError, ValueError) as exc:
                    info["errors"].append(str(exc))
            if args.musescore:
                info["musescore"] = str(args.musescore.resolve(strict=True))
            if args.probe_pdf and not info["errors"]:
                if not info["musescore"]:
                    info["errors"].append("MuseScore executable missing")
                else:
                    try:
                        info["pdf"] = probe_pdf(info["musescore"], args.output)
                    except (OSError, ValueError, subprocess.SubprocessError) as exc:
                        info["errors"].append(f"MuseScore PDF probe failed ({exc})")
            print(json.dumps(info, indent=2))
            return 2 if info["errors"] else 0
        from .evaluate import evaluate as score_events, write_report
        result = score_events(args.prediction, args.truth, args.latency_s, args.group_by == "part")
        print(write_report(result, args.output))
        return 0
    except (OSError, ValueError, ImportError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Scoreflow failed ({exc})\n")


if __name__ == "__main__":
    raise SystemExit(main())
