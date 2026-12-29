"""The questions before a transcription, and what the answers mean for Scoreflow."""

from ..rhythm import KEYS

METERS = ("2/4", "3/4", "4/4", "6/8")
OTHER_METERS = ("5/4", "3/8", "7/8", "9/8", "12/8", "2/2", "3/2")
NO_CHORDS = "Not available yet. Scoreflow writes no chord symbols or lyrics."
SOLO = {"piano": "Piano", "vocals": "Vocals", "violin": "Violin", "flute": "Flute",
        "acoustic-guitar": "Acoustic guitar", "bass-guitar": "Bass guitar",
        "double-bass": "Double bass", "trumpet": "Trumpet", "tenor-sax": "Tenor sax"}
EVERYTHING = "everything"
# Words that mark the instrument among an engine's part names.
WORDS = {"piano": ["piano"], "vocals": ["voice", "vocal", "choir"], "violin": ["violin"],
         "flute": ["flute"], "acoustic-guitar": ["guitar"], "bass-guitar": ["bass"],
         "double-bass": ["bass"], "trumpet": ["trumpet"], "tenor-sax": ["sax"]}
# The stem that holds each instrument, best first. Models with fewer stems use the later names.
REST = "other/instrumental"
STEMS = {"vocals": "vocals", "bass-guitar": "bass/instrumental", "double-bass": "bass/instrumental",
         "piano": f"piano/{REST}", "acoustic-guitar": f"guitar/{REST}"}
NAMES = {"rubato": "Rubato", "dettato": "dettato", "basic-pitch": "Basic Pitch"}


def catalogue():
    instruments = [dict(id=i, name=n) for i, n in SOLO.items()]
    instruments += [dict(id=EVERYTHING, name="Everything in the recording"),
                    dict(id="drums", name="Drums",
                         reason="Not available. Percussion is left out of scores."),
                    dict(id="lead-sheet", name="Lead sheet", reason=NO_CHORDS),
                    dict(id="chord-chart", name="Chord chart", reason=NO_CHORDS)]
    keys = list(KEYS)
    return dict(
        instruments=instruments,
        contains=[dict(id="one", name="Only one instrument"),
                  dict(id="many", name="Multiple instruments"), dict(id="unsure", name="I'm not sure")],
        results=[dict(id="transcription", name="Transcription, the notes as played"),
                 dict(id="arrangement", name="Arrangement or cover",
                      reason="Not available. Scoreflow only writes what it hears.")],
        # Major keys come first in KEYS, in the same order as their relative minors.
        keys=[[major, minor] for major, minor in zip(keys[:15], keys[15:])],
        meters=[dict(name=m) for m in METERS] + [
            dict(name=m, reason="Scoreflow writes 2/4, 3/4, 4/4 or 6/8") for m in OTHER_METERS])


def plan(answers, ready):
    """Engine and score options for the answers, using only engines that are ready."""
    chosen = answers.get("instruments")
    if not isinstance(chosen, list) or not chosen or not all(
            isinstance(i, str) and (i in SOLO or i == EVERYTHING) for i in chosen):
        raise ValueError("Tick at least one instrument that is available")
    everything = EVERYTHING in chosen
    # Only a single instrument can be alone in its recording.
    contains = answers.get("contains") if len(chosen) == 1 and not everything else "many"
    if contains not in ("one", "many", "unsure"):
        raise ValueError("Say what the recording contains")
    alone, notes = contains == "one", []
    solo_piano = alone and chosen == ["piano"]
    wanted = ["rubato", "dettato", "basic-pitch"] if solo_piano else ["dettato", "basic-pitch"]
    engine = next((e for e in wanted if ready.get(e)), wanted[0])
    if engine != wanted[0]:
        notes.append(f"{NAMES[wanted[0]]} suits this better, but it is not set up. "
                     f"Using {NAMES[engine]}.")
    separate = not alone and answers.get("separate") == "studio"
    model = answers.get("studio_model") if separate else None
    if separate and not (isinstance(model, str) and model):
        raise ValueError("Choose the Studio model that separates the recording")
    keep = None
    if separate and not everything and answers.get("keep") != "all":
        # dict.fromkeys drops repeats and keeps the order.
        keep = ",".join(dict.fromkeys(STEMS.get(i, REST) for i in chosen))
    if separate:
        if keep and REST in keep:
            notes.append("Instruments without a stem of their own come from the rest of the band, "
                         "so that part can hold more than you ticked.")
        if not keep and engine == "basic-pitch":
            notes.append("Drums are left out.")
    elif not alone:
        if engine == "basic-pitch":
            notes.append("Basic Pitch puts every instrument in one part.")
        elif not everything:
            notes.append("Every instrument is transcribed, not only the ones you ticked. "
                         "Their parts are marked in the result.")
        if "vocals" in chosen:
            notes.append("The singing may not get a part of its own. "
                         "Separate the recording first for that.")
    if solo_piano and engine == "rubato":
        notes.append("Rubato also writes its own score, which is usually the better one.")
    return dict(engine=engine, ready=bool(ready.get(engine)), notes=notes,
                separation="studio" if separate else "none", studio_model=model, keep_stems=keep,
                part_name=SOLO[chosen[0]] if alone and engine == "basic-pitch" else None,
                words=sorted({word for i in chosen for word in WORDS.get(i, [])}),
                score={"layout": "piano" if solo_piano else "parts"})
