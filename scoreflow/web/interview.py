"""The questions before a transcription, and what the answers mean for Scoreflow."""

from ..rhythm import KEYS

METERS = ("2/4", "3/4", "4/4", "6/8")
OTHER_METERS = ("5/4", "3/8", "7/8", "9/8", "12/8", "2/2", "3/2")
NO_CHORDS = "Not available yet. Scoreflow writes no chord symbols or lyrics."
SOLO = {"piano": "Piano", "vocals": "Vocals", "violin": "Violin", "flute": "Flute",
        "acoustic-guitar": "Acoustic guitar", "bass-guitar": "Bass guitar",
        "double-bass": "Double bass", "trumpet": "Trumpet", "tenor-sax": "Tenor sax"}
SEVERAL = {"multi": "Multi-Instrument", "piano-vocals": "Piano + vocals"}
# Words that mark the instrument among an engine's part names.
WORDS = {"piano": ["piano"], "vocals": ["voice", "vocal", "choir"], "violin": ["violin"],
         "flute": ["flute"], "acoustic-guitar": ["guitar"], "bass-guitar": ["bass"],
         "double-bass": ["bass"], "trumpet": ["trumpet"], "tenor-sax": ["sax"],
         "piano-vocals": ["piano", "voice", "vocal"], "multi": []}
# Separation models name their stems like this. Guitar and piano need a six-stem model.
STEMS = {"vocals": "vocals", "bass-guitar": "bass", "double-bass": "bass", "piano": "piano",
         "acoustic-guitar": "guitar"}
NAMES = {"rubato": "Rubato", "dettato": "dettato", "basic-pitch": "Basic Pitch"}


def catalogue():
    solo = [dict(id=i, name=n, group="solo") for i, n in SOLO.items()]
    solo.append(dict(id="drums", name="Drums", group="solo",
                     reason="Not available. Percussion is left out of scores."))
    several = [dict(id=i, name=n, group="several") for i, n in SEVERAL.items()]
    several += [dict(id="lead-sheet", name="Lead sheet", group="several", reason=NO_CHORDS),
                dict(id="chord-chart", name="Chord chart", group="several", reason=NO_CHORDS)]
    keys = list(KEYS)
    return dict(
        instruments=solo + several,
        contains=[dict(id="one", name="Only one instrument"),
                  dict(id="many", name="Multiple instruments"), dict(id="unsure", name="I'm not sure")],
        present=[dict(id="yes", name="Yes"), dict(id="no", name="No"),
                 dict(id="unsure", name="I'm not sure")],
        stems=STEMS,
        results=[dict(id="transcription", name="Transcription, the notes as played"),
                 dict(id="arrangement", name="Arrangement or cover",
                      reason="Not available. Scoreflow only writes what it hears.")],
        # Major keys come first in KEYS, in the same order as their relative minors.
        keys=[[major, minor] for major, minor in zip(keys[:15], keys[15:])],
        meters=[dict(name=m) for m in METERS] + [
            dict(name=m, reason="Scoreflow writes 2/4, 3/4, 4/4 or 6/8") for m in OTHER_METERS])


def plan(answers, ready):
    """Engine and score options for the answers, using only engines that are ready."""
    instrument = answers.get("instrument")
    if instrument not in SOLO and instrument not in SEVERAL:
        raise ValueError("Choose an instrument that is available")
    contains = answers.get("contains") if instrument in SOLO else "many"
    if contains not in ("one", "many", "unsure"):
        raise ValueError("Say what the recording contains")
    alone, notes = contains == "one", []
    solo_piano = instrument == "piano" and alone
    wanted = ["rubato", "dettato", "basic-pitch"] if solo_piano else ["dettato", "basic-pitch"]
    engine = next((e for e in wanted if ready.get(e)), wanted[0])
    if engine != wanted[0]:
        notes.append(f"{NAMES[wanted[0]]} suits this better, but it is not set up. "
                     f"Using {NAMES[engine]}.")
    separate = not alone and answers.get("separate") == "studio"
    model = answers.get("studio_model") if separate else None
    if separate and not (isinstance(model, str) and model):
        raise ValueError("Choose the Studio model that separates the recording")
    keep = STEMS.get(instrument) if separate and answers.get("keep") == "only" else None
    if separate:
        if keep in ("piano", "guitar"):
            notes.append(f"This needs a model that gives {keep} its own stem, such as a six-stem one.")
        if engine == "basic-pitch":
            notes.append("Drums are left out.")
    elif not alone:
        if engine == "basic-pitch":
            notes.append("Basic Pitch puts every instrument in one part.")
        elif instrument in SOLO:
            notes.append("Every instrument is transcribed, not only the one you chose. "
                         "Its parts are marked in the result.")
        if instrument in ("vocals", "piano-vocals"):
            notes.append("The singing may not get a part of its own. "
                         "Separate the recording first for that.")
    if not alone:
        if answers.get("present") == "no":
            notes.append("If the instrument is not in the recording, choose Multi-Instrument.")
    if solo_piano and engine == "rubato":
        notes.append("Rubato also writes its own score, which is usually the better one.")
    return dict(engine=engine, ready=bool(ready.get(engine)), notes=notes,
                separation="studio" if separate else "none", studio_model=model, keep_stems=keep,
                part_name=SOLO[instrument] if alone and engine == "basic-pitch" else None,
                words=WORDS[instrument],
                score={"layout": "piano" if solo_piano else "parts"})
