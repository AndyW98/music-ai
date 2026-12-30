# Scoreflow in the browser

Scoreflow turns a recording into notes and then into a score. This page covers
its local browser interface. The commands behind it are described in
[`scoreflow/README.md`](https://github.com/AndyW98/music-ai/blob/main/scoreflow/README.md).

```powershell
.\.venv\Scripts\python.exe -m scoreflow web
```

Or double-click a launcher in the repository folder: **`scoreflow-web.bat`** on
Windows, **`scoreflow-web.sh`** on macOS and Linux, or **`scoreflow-web.ps1`** in
PowerShell (if scripts are blocked, run
`powershell -ExecutionPolicy Bypass -File .\scoreflow-web.ps1`). Each one does
the whole setup for you:

- creates `.venv` with the Python 3.12 or later it finds,
- installs `requirements.txt`,
- installs PyTorch (a CUDA build when an NVIDIA GPU is present, otherwise the
  CPU build), dettato 2.0.1 and Basic Pitch 0.4.0 with ONNX Runtime,
- downloads the dettato weights into `models/` (about 113 MB),
- creates `.rubato-venv` and downloads Rubato's checkpoint (`models/rubato.ckpt`,
  about 800 MB),
- saves the model folder and Rubato's Python in the page's Setup settings,

then starts the page. It needs an internet connection for the first run only;
later runs skip whatever is already there. Extra arguments go to `scoreflow web`:
`scoreflow-web.sh --port 9000` and `scoreflow-web.bat --port 9000` work the same
as the command above. `models/` and `.rubato-venv/` stay out of Git.

Your browser opens the page. If it does not, use the link in the terminal. Press
Ctrl+C there to stop the server, which also cancels unfinished work.

## From a recording to a score

1. **Setup** shows which engines and tools are ready. Enter your models folder
   here, and the Python of Rubato's environment if you use it. Nothing is
   downloaded.
2. **New transcription** takes a recording. You can choose an excerpt, and files
   that cannot be read directly can be converted with FFmpeg. Tick
   the instruments you want, vocals included, and answer the questions about them, or use the engine form to choose the engine
   and separated stems yourself. For a mix, you can have Unsloth Studio separate
   the instruments first, as described below.
3. **Activity** follows the work. You can leave the page while it runs, or cancel
   it. Transcriptions run one at a time.
4. The run's **Notes** show a piano roll with note-level confidence shading
   (lower-confidence notes outlined in amber), the parts and every note.
   "Listen to the notes" plays them with simple tones alongside the original
   recording. Clicking a note fills the **Correct a note** form so you can fix
   a pitch, timing or remove a phantom note; saving writes a brand-new pass
   while leaving the original pass untouched. A Rubato run also offers Rubato's
   own score, which is the better starting point for solo piano.
5. The run's **Score** writes MusicXML, MIDI and a PDF, with options for piano
   readability (`faithful`, `balanced`, `simplified`), chord symbols, sustain
   pedal markings and beat analysis. Read "Check by ear" and **Measures to
   double-check** first: click any flagged measure (or choose a bar range) to
   loop its playback alongside the original recording, try one-click
   alternative tempo interpretations, or run **Auto-refine against recording**
   for polyphonic spectrogram verification. Earlier scores and passes are kept.

**Accuracy** compares results with notes or scores you know are right. **Runs**
and **Reports** list everything made so far, including from the terminal.

## Vocals and other parts of a mix

Without separation, the singing in a mix may not get a part of its own. If you
have [Unsloth Studio](https://github.com/unslothai/unsloth), the page can use it
to split the recording into vocals, bass, drums and other instruments first.

1. In Studio, download a separation model, such as HTDemucs, on the Audio page.
   Under Settings, API, make a key with full access.
2. In **Setup**, paste the key. Change the address only if Studio does not run at
   `http://127.0.0.1:8888`. Setup then lists Studio's separation models.
3. In **New transcription**, tick the instruments you want. With vocals ticked and
   Studio ready, "Separate the instruments first?" is already on yes. Pick the model.

"Only what I ticked" leaves the other parts out. The singing always comes out as one
part named vocals. An instrument without a stem of its own, such as a violin, or the
piano in a four-stem model, comes from the rest of the band, so that part can hold
other instruments too.

Scoreflow loads the model in Studio, which may unload the one Studio has loaded.
It sends the recording, or only your excerpt, to the address in Setup, checks that
the stems add up to it, and keeps them in the run's `stems` folder. Studio keeps
copies in its own history and separates at most 10 minutes at a time. Only
Studio's separation models are offered: none of its models writes music as notes,
so an engine in Scoreflow still does that.

The key is saved unencrypted in `work/web/settings.json`. The page never shows it
again. "Forget the key" removes it from there.

## Files

| Folder | Holds |
|---|---|
| `runs/<name>/` | Transcriptions and their scores |
| `outputs/` | Reports and test PDFs |
| `work/uploads/` | Copies of the recordings and labels you uploaded |
| `work/web/` | Settings, the answers for each run and the activity list |

The page never changes or deletes a recording, a run or a report. Remove old
uploads and runs yourself in the file manager.

## Problems

| What you see | What to do |
|---|---|
| The page says the link is not valid | The link changes on every start. Use the newest one from the terminal. |
| A run has no finished transcription | It failed, was cancelled or the server stopped. Use "Try again", which needs a new name. |
| The score is ready, but there is no PDF | MuseScore failed or was not found. Set its path in Setup, or open the MusicXML in your own program. |
| MuseScore could not read the score | Scores made before staffs were limited to four voices can do this. Write the score again. |
| Unsloth Studio is not answering | Start Studio, then compare its address with the one in Setup. |
| The stems do not add up to the recording | The model changed the sound or left something out. Choose another model. |
| An engine is not ready | Setup gives the reason. The engine must be installed for the Python that runs the server. Rubato has its own environment. |

## Access

Only your own computer can reach the page, and only with the link's token.
`--allow-dir` lets it open files in one more folder. `--host` with
`--allow-remote` opens it to other computers. Anyone with the link can then
start programs on yours, because Setup accepts program paths, and the
connection is not encrypted. Do that only on a network you trust.

## What it cannot do

It does not write lyrics, guitar tabs or drum notation, and it is not a full
WYSIWYG engraving editor (use MuseScore or Dorico for final page layout). Meters
are limited to 2/4, 3/4, 4/4 and 6/8.
