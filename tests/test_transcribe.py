"""Tests for the skill's single-command loop (transcribe.py).

The command is imported by path: it lives in the skill folder, not in the
package. Only the pure parts are tested here (quantise, the MusicXML builder,
the report renderers); the stages that need librosa, Basic Pitch or Studio are
exercised by running the command on a real run folder.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents" / "skills" / "dorico-audio-transcription" / "scripts" / "transcribe.py"


@pytest.fixture(scope="module")
def transcribe():
    spec = importlib.util.spec_from_file_location("transcribe_skill", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def notes(*triples):
    return [{"start_s": s, "end_s": e, "pitch": p} for s, e, p in triples]


class TestQuantise:
    def test_slots_are_strictly_increasing(self, transcribe):
        # two onsets 30 ms apart land on the same 32nd slot
        rows = transcribe.quantise(notes((0.0, 0.3, 60), (0.03, 0.3, 62)), 120., 0., .125)
        assert [r[0] for r in rows] == [0, 1]

    def test_overlap_shortens_the_earlier_end(self, transcribe):
        # Basic Pitch returns overlapping notes; the earlier one's end is cut
        # back to the later one's start, and no note is dropped
        rows = transcribe.quantise(notes((0.0, 0.5, 60), (0.25, 0.75, 62)), 120., 0., .125)
        assert len(rows) == 2
        assert rows[0][0] < rows[1][0]
        assert rows[0][1] <= rows[1][0]

    def test_starts_never_move_backwards(self, transcribe):
        source = notes((0.0, .2, 60), (.1, .3, 62), (.2, .4, 64), (.25, .45, 65))
        rows = transcribe.quantise(source, 120., 0., .125)
        assert all(b[0] > a[0] for a, b in zip(rows, rows[1:]))
        assert len(rows) == len(source)

    def test_phase_shifts_the_grid(self, transcribe):
        # a note starting exactly at the beat phase is slot 0
        rows = transcribe.quantise(notes((0.5, 0.7, 60)), 120., 0.5, .125)
        assert rows[0][0] == 0

    def test_every_note_is_at_least_one_slot_long(self, transcribe):
        rows = transcribe.quantise(notes((0.0, 0.001, 60), (1.0, 1.0, 62)), 120., 0., .125)
        assert all(r[1] > r[0] for r in rows)


class TestMusicXml:
    def test_bars_sum_to_the_bar_length(self, transcribe):
        selected = transcribe.quantise(notes((0.0, .25, 60), (.5, .75, 62), (1.0, 1.4, 64)),
                                       120., 0., .125)
        parts = [("Soprano", "G", 2, 53, selected)]
        xml = transcribe.build_musicxml(parts, 2, 120., 4, 4, 0, 8)
        # every measure's note durations sum to 4 beats * 8 divisions
        for measure in re.findall(r"<measure.*?</measure>", xml, re.S):
            durations = [int(d) for d in re.findall(r"<duration>(\d+)</duration>", measure)]
            assert sum(durations) == 32

    def test_ties_split_notes_across_bars(self, transcribe):
        # a note longer than a bar must be tied, not truncated
        selected = transcribe.quantise(notes((0.0, 2.5, 60)), 120., 0., .125)
        parts = [("Soprano", "G", 2, 53, selected)]
        xml = transcribe.build_musicxml(parts, 2, 120., 4, 4, 0, 8)
        assert 'tie type="start"' in xml and 'tie type="stop"' in xml
        for measure in re.findall(r"<measure.*?</measure>", xml, re.S):
            assert sum(int(d) for d in re.findall(r"<duration>(\d+)</duration>", measure)) == 32

    def test_parts_and_tempo_are_written(self, transcribe):
        selected = transcribe.quantise(notes((0.0, .25, 60)), 145., 0., .125)
        xml = transcribe.build_musicxml(
            [("Soprano", "G", 2, 53, selected), ("Violoncello", "F", 4, 43, selected)],
            1, 145., 4, 4, -1, 8)
        assert xml.count("<score-part ") == 2
        assert "<part-name>Soprano</part-name>" in xml
        assert "<part-name>Violoncello</part-name>" in xml
        assert '<sound tempo="145.0"/>' in xml or '<sound tempo="145"/>' in xml
        assert "<fifths>-1</fifths>" in xml
        assert "<clef><sign>F</sign><line>4</line></clef>" in xml

    def test_the_renderer_reads_the_draft_back(self, transcribe, tmp_path):
        """The generated MusicXML round-trips through compare.py's reader."""
        import compare
        selected = transcribe.quantise(notes((0.0, .25, 60), (.5, .75, 62)), 120., 0., .125)
        xml = transcribe.build_musicxml([("Soprano", "G", 2, 53, selected)], 1, 120., 4, 4, 0, 8)
        path = tmp_path / "draft.musicxml"
        path.write_text(xml, encoding="utf-8")
        parts, tempo = compare.musicxml_parts(path)
        assert [p["name"] for p in parts] == ["Soprano"]
        assert [n["pitch"] for n in parts[0]["notes"]] == [60, 62]
        assert tempo[0][1] == 120.
        score = compare.render_score(path)
        assert score["measure_problems"] == []


class TestReport:
    def state(self):
        return {
            "run": "runs/demo",
            "source": {"file": "reference.wav", "origin": "https://example", "duration_s": 12.5,
                       "sample_rate": 44100, "channels": 1, "sha256": "abc"},
            "stems": {"group_id": "g", "prompt": "p", "corr": 0.9996, "rms_reference": 0.2,
                      "rms_sum": 0.2, "ok": True,
                      "stems": {"vocals": {"rms_db": -18.0, "peak": .9, "duration_s": 12.5},
                                "drums": None, "bass": None, "other": None}},
            "analysis": {"file": "reference.wav", "autocorrelation_peaks": [
                {"lag_s": .41, "ac": .81, "bpm": 145.}], "pulse_bpm": 144.98,
                "pulse_period_s": .4138, "pulse_phase_s": .0938, "pulse_ac": .811,
                "pulse_rivals": [{"bpm": 72.79, "ac": .8}],
                "alternation": {"verdict": "inconclusive", "next_pulse": .889,
                                "two_pulses": .897, "margin": -.008},
                "quarter_bpm": 144.98, "quarter_period_s": .4138, "quarter_phase_s": .0938,
                "accent_mod4": [1., .9, 1., .8], "accent_mod8": [1.] * 8,
                "chroma_similarity_by_pulse_lag": {"1": .95},
                "key_candidates": [{"key": "D minor", "correlation": .7}]},
            "notes": {"vocals": {"count": 788, "range": [29, 89], "median_pitch": 65.}},
            "draft": {"file": "draft.musicxml", "bpm": 144.98, "phase_s": .094, "meter": "4/4",
                      "key": "D minor", "grid_beats": .125, "bars": 122,
                      "parts": [{"name": "Soprano", "notes": 788, "stem": "vocals"}]},
            "render": {"folder": "render", "end_s": 238., "gap_s": .03, "measure_problems": [],
                       "parts": {"Soprano": {"wav": "a.wav", "events": "a.csv", "notes": 788,
                                             "slug": "soprano", "stem": "vocals"}}},
            "compare": {"ceiling": {"Soprano": {"written": 788, "detected": 656, "matched": 656,
                                                "f1": .91, "merged": 32, "missed": 100,
                                                "extra": 0, "split": 0, "boundary": 24,
                                                "median_onset_ms": -8.}},
                        "accuracy": {"Soprano": {"stem": "vocals", "f1": .38, "precision": .34,
                                                 "recall": .42, "f1_with_ends": .25,
                                                 "tuning_cents": -3.2, "below_tracker_pct": 0,
                                                 "measurable": True,
                                                 "causes": {"timing": 248},
                                                 "f1_variants": {"strict": .38}},
                                     "Violoncello": {"stem": "bass", "f1": .08, "precision": .04,
                                                     "recall": .5, "f1_with_ends": .08,
                                                     "tuning_cents": 3.2,
                                                     "below_tracker_pct": 94, "measurable": False,
                                                     "causes": {}, "f1_variants": {"strict": .08}}}},
        }

    def test_markdown_has_every_section(self, transcribe):
        blocks = transcribe.blocks_for(self.state(), None, set(transcribe.SECTIONS))
        text = transcribe.render_markdown(blocks)
        for heading in ("## Source", "## Stems (HTDemucs)", "## Tempo, meter, key",
                        "## Candidate notes", "## Draft", "## Render (no Dorico)",
                        "## Detector ceiling", "## Accuracy against stems", "## Next steps"):
            assert heading in text
        assert "corr(reference, sum of stems) = **0.9996**" in text
        assert "Pulse **144.98 BPM**" in text
        assert "| Soprano | vocals | 0.38 |" in text

    def test_html_is_well_formed(self, transcribe):
        blocks = transcribe.blocks_for(self.state(), None, set(transcribe.SECTIONS))
        html = transcribe.render_html(blocks)
        assert html.startswith("<!DOCTYPE html>") and html.rstrip().endswith("</html>")
        assert "<table>" in html and "</table>" in html
        assert html.count("<table>") == html.count("</table>")
        assert "<h1>Transcription report — demo</h1>" in html

    def test_html_escapes_text(self, transcribe):
        blocks = [("para", "a < b & **bold** `code`")]
        html = transcribe.render_html(blocks)
        assert "a &lt; b &amp; <strong>bold</strong> <code>code</code>" in html

    def test_include_and_exclude_select_sections(self, transcribe):
        state = self.state()
        only = transcribe.blocks_for(state, None, {"analysis"})
        text = transcribe.render_markdown(only)
        assert "## Tempo, meter, key" in text and "## Source" not in text
        without = transcribe.blocks_for(state, None, set(transcribe.SECTIONS) - {"next"})
        assert "## Next steps" not in transcribe.render_markdown(without)

    def test_unmeasurable_part_is_called_out(self, transcribe):
        blocks = transcribe.blocks_for(self.state(), None, set(transcribe.SECTIONS))
        text = transcribe.render_markdown(blocks)
        assert "Violoncello F1 is not a transcription measure" in text
        assert "94 %" in text

    def test_measure_problems_are_shown(self, transcribe):
        state = self.state()
        state["render"]["measure_problems"] = [{"bar": 3, "expected_q": 4., "got_q": 4.5}]
        text = transcribe.render_markdown(transcribe.blocks_for(state, None,
                                                               set(transcribe.SECTIONS)))
        assert "1 measure problem(s)" in text and "bar 3 sums to 4.5 not 4.0" in text

    def test_next_steps_name_what_is_missing(self, transcribe):
        text = transcribe.render_markdown(transcribe.blocks_for({"run": "runs/x"}, None, {"next"}))
        assert "separate the recording" in text
        assert "draft stage writes draft.musicxml" in text


class TestCommandLine:
    def test_help_lists_the_flags(self, transcribe):
        import subprocess, sys
        proc = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True,
                              text=True)
        assert proc.returncode == 0
        for flag in ("--url", "--audio", "--separate", "--fetch-stems", "--report",
                     "--include", "--exclude", "--skip", "--force", "--bpm", "--grid"):
            assert flag in proc.stdout

    def test_no_report_flag_writes_no_report(self, transcribe, tmp_path):
        import subprocess, sys
        run = tmp_path / "run"
        run.mkdir()
        proc = subprocess.run([sys.executable, str(SCRIPT), str(run), "--skip",
                               "source,stems,analysis,notes,draft,render,compare",
                               "--no-report"], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        assert not (run / "report.md").exists()

    def test_report_flag_writes_markdown_and_html(self, transcribe, tmp_path):
        import subprocess, sys
        run = tmp_path / "run"
        run.mkdir()
        proc = subprocess.run([sys.executable, str(SCRIPT), str(run), "--skip",
                               "source,stems,analysis,notes,draft,render,compare",
                               "--report", "both"], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        assert (run / "report.md").exists() and (run / "report.html").exists()
        assert "# Transcription report" in (run / "report.md").read_text(encoding="utf-8")
        assert json.loads((run / "run.json").read_text(encoding="utf-8"))["run"] == str(run)
