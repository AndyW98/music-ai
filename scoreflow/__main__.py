"""Command-line entry point for offline diagnostics and evaluation."""

import argparse
import json
from pathlib import Path
import subprocess


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m scoreflow")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Check local packages and device availability")
    doctor.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    doctor.add_argument("--models-dir", type=Path, help="Hash local model files recursively")
    doctor.add_argument("--probe-pdf", action="store_true", help="Run a one-bar MuseScore export")
    doctor.add_argument("--musescore", type=Path)
    evaluate = commands.add_parser("evaluate", help="Score pitched MIDI or CSV events")
    evaluate.add_argument("prediction", type=Path)
    evaluate.add_argument("--truth", required=True, type=Path)
    evaluate.add_argument("--latency-s", type=float, default=0.,
                          help="Known delay in seconds to subtract from predicted times")
    evaluate.add_argument("--group-by", choices=["part"])
    for command in (doctor, evaluate):
        command.add_argument("--output", type=Path, default=Path("outputs"))
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            from .doctor import inspect_environment, probe_pdf
            info = inspect_environment(args.device, args.models_dir)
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
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Scoreflow failed ({exc})\n")


if __name__ == "__main__":
    raise SystemExit(main())
