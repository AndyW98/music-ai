# Scoreflow performance transcription and evaluation

Run from the checkout. Evaluation and diagnostics use the existing requirements.
Transcription needs the selected optional model provisioned locally.

## Browser interface

```powershell
python -m scoreflow web
```

From the repository folder you can also run `scoreflow-web.bat` (Windows),
`scoreflow-web.sh` (macOS and Linux) or `scoreflow-web.ps1` (PowerShell). They
create `.venv`, install `requirements.txt`, PyTorch, dettato, Basic Pitch and
the model weights into `models/`, set up Rubato's own environment, then start
the page. Later runs skip what is already installed. Extra arguments go to
`scoreflow web`.

This opens a local page for the whole workflow: upload a recording, transcribe
it, look at and listen to the notes, write scores and check accuracy. It runs the
commands below, and lists runs made in the terminal too. Press Ctrl+C to stop it,
which also cancels unfinished work. See the [guide](../docs/web-ui.md).

The link holds an access token that changes on every start. The page opens files
in `runs/`, `outputs/` and `work/uploads/`, plus any folder given with
`--allow-dir`. Only this computer can reach it unless `--host` and
`--allow-remote` are both given. Anyone with the link can start programs on this
computer, so use those only on a trusted network. `--port` and `--no-browser` are also available.

## Audio to performance MIDI

Use an interpreter with the repository dependencies and one engine at a time.
The tested [Basic Pitch](https://github.com/spotify/basic-pitch) configuration
uses 0.4.0 with ONNX Runtime on CPU. The tested [dettato](https://github.com/kobimusic/dettato)
configuration uses 2.0.1 with PyTorch. Supply a local weights folder containing
`dettato`, `dettato-evidence`, `dettato-grouper` and `dettato-drums`, each with
`config.json` and `model.safetensors`. Use trusted artifacts and retain their
licences. Scoreflow records hashes and does not fetch missing weights.

```powershell
python -m scoreflow transcribe take.wav --run take-basic --engine basic-pitch
python -m scoreflow transcribe take.wav --run take-det --engine dettato --models-dir D:\Models --device auto
python -m scoreflow benchmark runs/take-basic/pass-001/performance.json runs/take-det/pass-001/performance.json
```

Use a fresh run name for each invocation. Supported input formats depend on
libsndfile. Start with a WAV. Optional `--start-s` and `--end-s` select an
excerpt in seconds. Predictions start at the excerpt origin. Use the same
origin for labels. The JSON records the original range, input and weight
hashes, timing, process peak memory, CUDA allocation where applicable, tracks
and performed notes. The MIDI file retains performance timing, including
overlapping notes and separate percussion. Basic Pitch uses a single track
and scales activation to velocity. It uses onset 0.5, frame 0.3 and minimum
length 58 ms. Neither engine uses the skill's notation cleanup.

Dettato supports `--device cpu` and `--device cuda`. Auto checks CUDA and
retries inference on CPU after a CUDA runtime error. A model load failure
may require an explicit CPU retry. The current scope is `--until midi`.

### Separated stems

```powershell
python -m scoreflow transcribe take.wav --run take-stems --engine basic-pitch --separation stems --stems-dir runs/take/stems
python -m scoreflow benchmark runs/take-basic/pass-001/performance.json runs/take-stems/pass-001/performance.json --truth labels.csv
```

Supply every stem of the recording as WAV, FLAC or OGG, such as the four files
that the skill's `--fetch-stems` copies. Each file is transcribed on its own and
its notes take the file name as their part. The stems must match the recording's
length within 20 ms, have no delay over 1 ms and add up to it with a correlation of at
least 0.99. Otherwise nothing is transcribed. Correlation cannot detect notes
leaking between stems. Basic Pitch skips a stem named `drums`, because it hears
pitches in drum hits.

Benchmark counts `duplicates`, which are notes at one pitch within 50 ms on two
tracks. Real unisons count too, and an engine with a single track always scores
0. When every label has a part, it also adds part-aware scores. Those are only
comparable when both runs name their parts like the labels. The direct route
stays the default.

A running Unsloth Studio can separate the recording as part of the run. Set
`UNSLOTH_API_KEY` to a full-access key from its settings, then:

```powershell
python -m scoreflow studio
python -m scoreflow transcribe song.wav --run song --engine basic-pitch --separation studio --studio-model audio-cpp/audio.cpp-gguf/HTDemucs-GGUF --keep-stems vocals
```

`studio` lists the separation models. `--studio-url` changes the address.
`--keep-stems` transcribes only the named stems and works with every kind of
separation. `vocals,piano/other` takes the piano, or the other stem when there is no
piano. A vocals stem always gives one part. The model must already be downloaded in Studio, and loading it may
unload another. The stems are saved in `runs/<name>/stems/`. For one instrument
without separation, `--part-name Vocals` names the part.

For an earlier separation made in Unsloth Studio, use `--separation studio
--studio-group ID` in place of `--stems-dir`. Register the recording and run the
separation as the [skill describes](../.agents/skills/dorico-audio-transcription/references/separation.md).
Scoreflow never picks the newest group on its own. Leave the id out to list the
recent ones. Studio's files are only read, and the same checks apply.

### Solo piano with Rubato

[Rubato](https://github.com/nctamer/rubato-transcription) writes a score straight
from a solo piano recording. Its code and checkpoint are under AGPL-3.0, and its
authors ask commercial users to contact them. It is not part of this project and
stays in its own environment:

```powershell
uv venv D:\Rubato\venv
uv pip install --python D:\Rubato\venv\Scripts\python.exe soundfile "git+https://github.com/nctamer/rubato-transcription.git@v1.0.1"
curl.exe -L --fail -o D:\Rubato\rubato.ckpt https://github.com/nctamer/rubato-transcription/releases/download/v1/rubato.ckpt
python -m scoreflow transcribe piano.wav --run piano-ru --engine rubato --worker D:\Rubato\venv\Scripts\python.exe --models-dir D:\Rubato
```

The run holds the usual performance JSON and MIDI, plus Rubato's own score in
`rubato.musicxml` and its raw text. A checkpoint that differs from release v1 is
refused.

Benchmark checks identical input hashes and writes a new JSON report under
`outputs/`. Agreement F1 measures shared pitched events. Add `--truth labels.csv`
for independent accuracy, including note ends when available. Measure drums
separately. A Basic Pitch detection caused by percussion still counts as a
pitched prediction. Use the same input and timing window for both engines.
Use `evaluate` on a performance JSON file for the detailed labeled report.

## Performance to readable score

```powershell
python -m scoreflow score runs/take-det/pass-001/performance.json
python -m scoreflow score runs/take-det/pass-001/performance.json --audio take.wav --beat-tracker auto
python -m scoreflow score runs/take-det/pass-001/performance.json --layout piano --qpm 96 --phase-s 0.12 --meter 4/4 --key "D minor"
```

Score reads the saved notes and runs no transcription model. Each call makes a new
`score-NNN` folder beside the performance, or under `--output`, and prints the
path of its `report.md`. The folder holds:

- `score.musicxml` and `score.mid`, written from the same quantized notes
- `events.csv`, which gives each written note its bar, beat, voice and the ids
  of the performed notes behind it. Its times follow the score's tempo
- `score.json`, with the options, rhythm estimates, confidence scores and performance hash

`transcribe` automatically runs audio-based rhythmic analysis (SuperFlux onset
strength, bass flux, 6D Tonnetz harmonic change detection, hybrid Fourier +
autocorrelation tempograms, Predominant Local Pulse and dynamic programming beat
tracking) and stores a compact `audio_rhythm` summary in `performance.json`.
You can also pass `--audio PATH` directly to `score`, or inspect an audio file
alone with `python -m scoreflow rhythm take.wav`. `--beat-tracker` selects
`auto` (audio + MIDI fusion, default), `dsp` (audio DSP), `midi` (ignore audio),
or `beat-this` (optional neural beat/downbeat tracker if `beat_this` is installed
locally). Manual overrides (`--qpm`, `--phase-s`, `--meter`, `--key`, `--pickup-q`,
`--beats`, `--tempo steady`) always take precedence.

Tempo changes are followed when that clearly fits better than one steady tempo.
The score, its MIDI and `events.csv` then change speed bar by bar, and the report
says where the score starts in the recording. `--tempo steady` keeps one tempo
and `--tempo follow` always tracks. You can also tap the beats yourself and pass
`--beats beats.csv`, with a `time_s` column holding one quarter-note beat per row
and an optional `downbeat` column of 0 and 1.

Tempo, first beat, meter, key, pickup and grid are estimated unless given. The
report marks which is which, lists other tempo candidates, and prints calibrated
confidence percentages for tempo, meter, downbeat and key. Use `--phase-s`
for the time in seconds of the first downbeat after any pickup, and `--pickup-q` for a
pickup length in quarters. `--layout piano` splits the hands at a pitch that
moves with the music. In the other layout, a part gets two staves when at least
10% of its notes (and at least four) are E3 or lower, and as many are E4 or
higher. A staff gets at most four voices, which is all MuseScore 4 reads, so in
dense passages some notes end early and the report counts them. `--reduce` keeps
one voice per staff and shortens held notes.

Add `--engrave pdf` for a `score.pdf` made by a local MuseScore. It is found on
PATH or in its usual install folder. Pass `--musescore PATH` otherwise. The
export stops after 120 seconds, or `--engrave-timeout`. If it fails, the other
files stay, the report says why and the exit status is 2.

The report ends with a list to check by ear, such as a close second key or
tempo, attacks moved more than 50 ms and chords wider than a tenth in one hand.
The same list is `review` in `score.json`, alongside per-measure confidence
scores (`measure_confidence`), detected harmony (`harmony`), and piano analysis
(`piano`).

Piano and engraving options on `score`:

- `--piano-mode faithful|balanced|simplified`: `faithful` keeps exact sounding
  durations (default), `balanced` trims pedal-sustained arpeggio tails back to
  next-attack boundaries while keeping bass anchors, and `simplified` enforces
  playable hand spans (≤ 14 semitones) and single-voice chords per staff.
- `--chords`: emit detected MusicXML 4.0 `<harmony>` chord symbols (with inversions).
- `--pedal`: emit estimated `<pedal>` sustain markings split cleanly on harmonic changes.

## Polyphonic verification and automatic correction

```powershell
python -m scoreflow refine take.wav runs/take-det/pass-001/performance.json --qpm 120 --meter 4/4
python -m scoreflow rollback outputs/refine-001 --to revision-000
```

`refine` scores the baseline performance, renders the MusicXML headlessly,
compares it against the original recording using an 84-bin semitone spectrogram
and 12-bin chroma similarity, proposes conservative corrections (octave repair,
phantom pruning, strong missing-fundamental recovery), and retains a change only
when it strictly improves the independent polyphonic verification score. Every
revision is preserved in its own `revision-NNN/` directory alongside
`history.json` and `correction-report.md`, and `rollback` switches the active
revision back without deleting later revisions or modifying the original files.

Current limits:

- Tempo following handles gradual changes of up to about 30% around the usual
  speed. Sudden changes and long pauses need `--beats`.
- Bar lines are estimated from long and low notes and are often on the wrong
  beat. Check them first, and pass `--phase-s` with the time of a true downbeat.
- 2/4 is written as 4/4, and compound time is often misread. Pass `--meter`, and
  `--qpm` in quarters, when you know them.
- The default automatic grid (`--quantizer context`) chooses eighths or
  sixteenths per beat and staff, balancing timing error against grid changes.
  It can use thirty-seconds for distinct same-track reattacks within a beat.
  It groups overlapping chord tones within 45 ms and a tenth of a quarter
  and can close small gaps before the next attack. Check quick rolls and
  deliberate gaps by ear. Use `--quantizer legacy` to compare with the previous
  rounding algorithm, or choose **Legacy rounding** under **More options**
  when writing a score in the web app. Explicit grids bypass these adjustments.
- A triplet beat needs attacks on both inner
  triplet positions, or a neighbouring triplet beat. Swing written as long and
  short pairs, and quarter-note triplets, are therefore missed. Loose timing at
  fast tempos also hides triplets. `--grid 1/3` forces triplets everywhere, and
  any other explicit grid turns them off. 6/8 has no triplets.
- A piece made only of triplets can get the wrong estimated tempo. Check the
  tempo candidates in the report and pass `--qpm`.
- Note names follow the key, with raised sixths and sevenths in minor. Other
  chromatic notes lean towards the next note in the voice. A wrong key estimate
  gives wrong names, so pass `--key` when you know it.
- Percussion is counted but left out.

## Compare written scores

See [notation benchmarks and engraving rules](notation-quality.md) for measured results and limitations.

```powershell
python -m scoreflow compare-scores runs/piano-ru/pass-001/rubato.musicxml runs/piano-ru/pass-001/score-001/score.musicxml --truth correct.musicxml
```

This checks uncompressed MusicXML against a score known to be correct. It
reports attacks (pitch and position in quarters), note lengths, staff, spelling
and position in the bar, and estimates the edits needed per 100 notes. The
estimate is a count of differences, not measured editing time. A score written
in halved or doubled note values is recognised and marked. A bar added or lost
midway counts against every later note, so compare short excerpts.

The strict table also compares the scores without shifting the opening or
rescaling note values. Its three F1 scores require matching pitch and onset,
then also duration, then also staff, spelling and beat within the measure.
Leading rests count. Ties are joined. The JSON fields are `strict.attacks`,
`strict.durations` and `strict.written`, each with precision, recall and F1.

Run the paired notation benchmark with the development dependencies installed.

```sh
python -m pytest -q -s tests/scoreflow/test_score.py -k quantizer_benchmark
```

It scores exported MusicXML against hand-specified events at a fixed tempo.
This isolates notation from audio detection and tempo estimation. For real
recordings, score the same saved performance twice with the two quantizers,
then pass both MusicXML files and an independently checked reference to
`compare-scores`. Keep the same pickup and opening rests in the reference.

## Diagnostics and event evaluation

```powershell
.\.venv\Scripts\python.exe -m scoreflow doctor --device cpu
.\.venv\Scripts\python.exe -m scoreflow evaluate prediction.mid --truth labels.csv --group-by part
```

Doctor prints JSON. Auto mode tries a small Torch CUDA operation and reports
the reason for CPU fallback. Explicit `--device cuda` requires that operation
to succeed. Optional package versions and executable paths are inventory only.
Use `--models-dir PATH` to compute local file hashes for comparison with trusted
digests. Use `--probe-pdf` to request a one-bar MuseScore export with a 45-second
timeout. Override the executable with `--musescore PATH`. A probe failure leaves
the CPU results in the JSON. No model is acquired or loaded.

Evaluate accepts performance JSON, .mid, .midi and CSV on either side. CSV uses the
[existing event map format](../docs/usage.md#locate-events-in-the-score).
Supply time_s and pitch, plus duration_s for end scoring and part for grouping.
Use seconds from the same origin. MIDI tempo changes are applied and drum tracks
are excluded. Supply pitched events only in CSV. A header-only prediction scores
zero against nonempty truth. Empty truth is rejected.

The pooled score matches simultaneous events one-to-one. Part scoring additionally
requires matching labels (MIDI instrument name or Track N) and combines counts
across all parts, including extra and absent parts. Use `--latency-s 0.1` only
for a known 100 ms prediction delay. No automatic fitting is performed.
The [existing note metrics](../docs/how-it-works.md#6-measuring) use 50 ms and
50 cents, with optional end tolerance of 20% of reference length (50 ms floor).
Missing durations disable end scoring for the affected scope.

Each run prints the Markdown path in a fresh folder under `outputs/` or
`--output PATH`. JSON alongside it preserves full precision and event counts.
Exit status 2 indicates an input or required check failure. Run the controls
with `.\.venv\Scripts\python.exe -m pytest tests/scoreflow`.

## Multi-model ensemble and real-world evaluation

See [research findings and benchmarking](research-and-benchmarks.md) for the
dataset catalog, licensing details and MIR literature references.

```powershell
python -m scoreflow ensemble runs/take-basic/pass-001/performance.json runs/take-det/pass-001/performance.json --instrument piano --mode balanced
python -m scoreflow datasets
python -m scoreflow datasets --build asap --source D:\Datasets\asap-dataset --require-audio --manifest-out work\asap.json
python -m scoreflow eval-suite work\asap.json --split dev --beat-tracker auto
```

`ensemble` combines two or more saved `performance.json` runs over the same
audio SHA-256 into a confidence-scored `performance.json` and `performance.mid`,
flagging suspected octave/overtone errors and cross-track leakage duplicates
while preserving rapid repeated notes and retaining uncertain notes for review.

`eval-suite` runs reproducible `dev` and `held_out` evaluations (enforcing zero
composition overlap between splits) and reports pitch/onset/offset F1, missing
and phantom notes, octave error rate, beat/downbeat F1, tempo and meter
accuracy, written rhythm/duration/bar-position/staff/spelling accuracy,
estimated edits per 100 notes, runtime and peak memory.
