"""Directing styles and genres, as cards the whole pipeline uses.

A style is how a film is shot and cut: camera, framing, light, colour, pace, sound, music, and how scenes are built.
A genre is what happens and where: story beats, settings, sound motifs. They are separate so any style goes with any
genre (a western shot with symmetrical pastel frames, a horror film cut at a racing pace).

Each card feeds three places:
  * the prompt writer (director.py): guide() adds the card to the language model's instructions, so the Shot, Sound
    and Music sections come out in that style, and the scene planner builds the film the style's way;
  * the fidelity monitor (fidelity.py): look_checks() are statements the monitor checks on the frames, like its other
    checks; a style that didn't come through goes to the owner ("ask"), it never blocks on its own;
  * the measured rules (video_rules.py): measure is what ffmpeg can put a number on (cut rate, symmetry, brightness,
    colour, contrast, calm or busy picture), also for the owner to judge.

The cards describe methods, in craft terms. Director names are labels for the picker only: they never go into a
prompt (the video model answers to the techniques, not to names), and no card copies a film's characters, lines,
scenes or music.
"""

NONE = "none"

# measure keys (see video_rules.look_stats): cuts_per_10s (lo, hi), symmetry (min), bright (lo, hi), sat (lo, hi),
# contrast (min), motion (lo, hi), warm (min share). None in a range means no bound on that side.
STYLES = {
    "scorsese": {
        "name": "Scorsese",
        "hint": "street level, inside the lead's head",
        "look": "gritty 35 mm film grain, night streets lit by neon and sodium light",
        "camera": "Stay close to the main character and often show what they see from their own eye line. Use slow "
                  "push-ins on a face at a turning point, overhead shots of objects and hands, and smooth tracking "
                  "shots that follow them through a space.",
        "light": "Hard practical light: neon signs, headlights, shop windows, wet reflective streets; saturated reds at night.",
        "pace": "Mostly smooth moves, broken by a sudden burst of slow motion at the key moment; 2-4 s per shot.",
        "sound": "Close city sound (traffic, sirens, steam, rain); an inner voice-over line from the main character where it fits.",
        "music": "A lonely late-night jazz saxophone over low strings, original.",
        "structure": "Follow one character closely; let the city press in; build to a moment that breaks their calm.",
        "avoid": "Wide neutral coverage, flat even lighting.",
        "checks": ["The camera stays close to the main character or shows what they see",
                   "The light comes from practical sources such as signs, lamps or headlights, with strong colour"],
        "measure": {"cuts_per_10s": (1, 5), "bright": (None, 110)},
        "join": "cut",
    },
    "spielberg": {
        "name": "Spielberg",
        "hint": "wonder, at a child's eye level",
        "look": "warm backlit haze, soft golden light, rich natural colour",
        "camera": "Put the camera at the eye level of the youngest character. Use long moving shots that follow the "
                  "action without cutting, and end a moment on a face looking up in wonder as the camera pushes in.",
        "light": "Strong backlight through haze, smoke or mist: beams and shafts of light, glowing silhouettes, warm sunset tones.",
        "pace": "Long unbroken moves; let a moment of discovery breathe; 4-8 s per shot.",
        "sound": "Natural sound of the place, quiet before the discovery, then a breath or a gasp.",
        "music": "A sweeping orchestral theme that swells at the moment of wonder, original.",
        "structure": "Ordinary life, a discovery, a bond, danger, a soaring release.",
        "avoid": "Cold, flat light and fast cutting.",
        "checks": ["The light comes from behind the subjects through haze or mist, with visible beams or glow",
                   "The camera is at a low, child-like eye level or looks up at the subject"],
        "measure": {"cuts_per_10s": (0, 2), "warm": 0.4},
        "join": "dissolve",
    },
    "lynch": {
        "name": "Lynch",
        "hint": "a bright surface, a dark underside",
        "look": "dreamlike, saturated primary colours against deep black shadow",
        "camera": "Hold still and a little too close; slow, drifting push-ins into dark openings, doorways and "
                  "details. Frames held longer than is comfortable.",
        "light": "A bright, too-perfect surface (blue sky, red flowers, white fences) against deep black shadow and pools of hard light.",
        "pace": "Slow; long holds and slow drifts; 5-10 s per shot.",
        "sound": "A low industrial hum and room tone under everything; small sounds made unnaturally loud.",
        "music": "A dreamy, slow 1950s-style ballad played straight, or a dark ambient drone, original.",
        "structure": "A calm surface, a small strange detail, a slow descent into something hidden beneath it.",
        "avoid": "Quick cutting, busy handheld camera, explaining the mystery.",
        "checks": ["The frame has deep black shadow areas next to brightly lit, strongly coloured areas",
                   "The shot holds still or drifts slowly rather than moving fast"],
        "measure": {"cuts_per_10s": (0, 1.5), "contrast": 120, "motion": (None, 10)},
        "join": "fade",
    },
    "miller": {
        "name": "Miller",
        "hint": "kinetic, centred, never stops",
        "look": "blown-out desert light, very strong orange and teal colour",
        "camera": "Keep the main action in the exact centre of the frame in every shot so the eye never hunts. Low "
                  "wide-angle shots close to the ground and to the vehicles; the camera moves with the speed.",
        "light": "Hard sun, bleached sky, saturated orange ground and teal sky.",
        "pace": "Very fast: many short shots, 1-2 s each, motion in every frame, sped-up moments.",
        "sound": "Engines, wind, impacts, a pounding rhythm under everything.",
        "music": "Relentless pounding drums with distorted guitar and big brass, original.",
        "structure": "A chase that never stops: escape, pursuit, a reversal, the run home.",
        "avoid": "Still frames, long dialogue, action at the edge of the frame.",
        "checks": ["The main action is in the centre of the frame",
                   "The colours are strongly saturated, with orange and teal tones"],
        "measure": {"cuts_per_10s": (3, None), "sat": (25, None), "motion": (12, None)},
        "join": "cut",
    },
    "lucas": {
        "name": "Lucas",
        "hint": "space-age myth, worn and lived in",
        "look": "a used, weathered future: dust, scratches, oil and patched metal, wide classical framing",
        "camera": "Classic wide establishing shots that show scale (a huge ship over a small figure), then simple "
                  "medium shots. Clear screen direction: heroes move left to right.",
        "light": "Natural light on worn surfaces: twin suns, dusty interiors, glowing control panels.",
        "pace": "Brisk, clean classical cutting; at the climax, cut between several places at once; 2-4 s per shot.",
        "sound": "Invented machine and creature sounds, hums, beeps and hisses that feel real and used.",
        "music": "A grand heroic orchestral fanfare and themes, original.",
        "structure": "A hero's journey: a call, a mentor, crossing over, a trial, cutting between several fronts at the climax.",
        "avoid": "Clean shiny surfaces, shaky camera.",
        "checks": ["Machines and surfaces look old, worn and weathered",
                   "A wide shot shows the scale of the place or a large vehicle"],
        "measure": {"cuts_per_10s": (1, 4)},
        "join": "wipe",
    },
    "anderson": {
        "name": "Anderson",
        "hint": "symmetrical, pastel, deadpan",
        "look": "perfectly symmetrical flat composition, a pastel palette of planned colours, storybook production design",
        "camera": "Frame everything flat and face-on, perfectly symmetrical, the subject in the exact centre. The "
                  "camera stays locked off or moves in straight lines: side-on tracking shots, overhead views of "
                  "objects, quick snap pans of 90 degrees between characters.",
        "light": "Soft, even light; pastel pinks, mint, mustard and powder blue, every colour planned.",
        "pace": "Brisk and precise: locked frames, snap pans, deadpan reactions held a beat; 2-4 s per shot.",
        "sound": "Clean and quiet; dialogue delivered flat and fast; small precise sound effects.",
        "music": "Playful, precise chamber music with harpsichord, banjo or choir, original.",
        "structure": "Chapters with titles; a large cast in a contained world; a formal, melancholy, funny tone.",
        "avoid": "Handheld camera, off-centre framing, dark grungy colour.",
        "checks": ["The frame is symmetrical, with the subject centred and seen face-on",
                   "The colours are soft pastels"],
        "measure": {"cuts_per_10s": (1, 5), "symmetry": 0.3, "bright": (110, None), "sat": (8, 45), "motion": (None, 10)},
        "join": "cut",
    },
    "leone": {
        "name": "Leone",
        "hint": "eyes and horizons, the long stand-off",
        "look": "harsh sun, sweat and dust, warm sun-bleached colour, ultra-wide framing",
        "camera": "Cut between extreme close-ups of eyes, hands and faces and extreme wide shots of a vast empty "
                  "landscape with tiny figures. Slow zooms in on a face. A face in the near foreground with a figure "
                  "far away in the same frame.",
        "light": "Hard midday or low evening sun, deep-lined faces, sweat, dust in the air; warm sun-bleached ochre.",
        "pace": "A long, near-silent build-up with shots that get shorter and closer, then a sudden burst; 2-6 s per shot.",
        "sound": "Wind, spurs, a creaking sign, flies; long silences; one sharp sound breaks them.",
        "music": "A haunting whistled melody with twanging electric guitar, choir and trumpet, original.",
        "structure": "Three rivals, one prize; slow manoeuvring; everything stops for a three-way stand-off.",
        "avoid": "Busy dialogue, soft flat light, medium shots only.",
        "checks": ["The frame is either an extreme close-up of a face, eyes or hands, or an extreme wide landscape",
                   "Harsh sunlight and dusty, warm sun-bleached tones"],
        "measure": {"cuts_per_10s": (0.5, 4), "warm": 0.5, "contrast": 100},
        "join": "cut",
    },
    "tarantino": {
        "name": "Tarantino",
        "hint": "talk, then a jolt, out of order",
        "look": "bold saturated 1970s colour, film grain, wide anamorphic frame",
        "camera": "Long talk scenes in one confined place (a diner, a car, a back room) with the camera slowly "
                  "circling the table; low-angle shots looking up at characters from below, as from the floor or a "
                  "car boot; sudden crash zooms; overhead shots looking straight down.",
        "light": "Bold primary colours (yellow, red), warm practical light, 70s film grain.",
        "pace": "Dialogue scenes held long, then a sudden burst of stylised action; 3-8 s per shot.",
        "sound": "Sharp, rhythmic, overlapping dialogue; the room's own sounds; silence before the jolt.",
        "music": "Retro surf-rock guitar or a soul groove, original.",
        "structure": "Chapters with title cards, told out of order; a tense conversation that ends in a sudden reversal.",
        "avoid": "Plain neutral coverage and muted colour.",
        "checks": ["The camera looks up at the characters from a low angle, or straight down from overhead",
                   "Bold, saturated, retro colours"],
        "measure": {"cuts_per_10s": (0, 4), "sat": (20, None)},
        "join": "cut",
    },
}

# The films each style is drawn from: shown in the picker as the example, never written into a prompt.
SOURCES = {"scorsese": "Taxi Driver", "spielberg": "E.T.", "lynch": "Blue Velvet", "miller": "Mad Max",
           "lucas": "Star Wars", "anderson": "Asteroid City", "leone": "The Good, the Bad and the Ugly",
           "tarantino": "Pulp Fiction"}

# examples: the styles that show this genre best, first one first. The picker lists them on top for the genre.
GENRES = {
    "crime": {"name": "Crime", "examples": ["tarantino", "scorsese"],
              "story": "People on the wrong side of the law; a job, a debt, a double-cross, a price paid.",
              "setting": "Diners, back rooms, cars at night, city streets.",
              "sound": "Talk, traffic, a radio, sudden silence.",
              "check": "The scene feels like it belongs to a criminal world: tense, urban, after hours"},
    "action": {"name": "Action", "examples": ["miller", "tarantino"],
               "story": "A goal against the clock; pursuit, a clash, a reversal, a last push.",
               "setting": "Roads, wastelands, rooftops, anywhere with room to move fast.",
               "sound": "Engines, impacts, wind, a driving beat.",
               "check": "Something is moving fast or physically clashing"},
    "noir": {"name": "Noir", "examples": ["lynch", "scorsese"],
             "story": "A tired investigator, a temptation, a betrayal, a city of secrets.",
             "setting": "Rain-wet streets, offices with blinds, smoky bars at night.",
             "sound": "Rain, distant traffic, a lonely trumpet, a hard-boiled voice-over.",
             "check": "The scene is at night or in low light with hard shadows"},
    "western": {"name": "Western", "examples": ["leone", "tarantino"], "story": "A stranger arrives, a town under threat, a showdown.",
                "setting": "Open desert and plains, dusty main streets, saloons, big skies.",
                "sound": "Wind, spurs, horses, creaking wood.",
                "check": "The place is open, dusty country or a frontier town"},
    "horror": {"name": "Horror", "examples": ["lynch"], "story": "A safe place turns wrong; something is hidden; it gets closer.",
               "setting": "Dark houses, empty corridors, woods at night.",
               "sound": "Silence, creaks, breathing, a sudden loud sting.",
               "check": "Much of the frame is dark, with something unseen or half-seen"},
    "scifi": {"name": "Sci-fi and space adventure", "examples": ["lucas", "spielberg"], "story": "A discovery or machine changes the rules; the crew must adapt.",
              "setting": "Ships, stations, alien landscapes, future cities.",
              "sound": "Hums, alarms, airlocks, radio chatter.",
              "check": "Future technology or an alien place is visible"},
    "comedy": {"name": "Comedy", "examples": ["anderson", "tarantino"], "story": "A small goal, rising mix-ups, a payoff that lands.",
               "setting": "Everyday places made a little absurd.",
               "sound": "Clear dialogue, comic timing in the sound effects.",
               "check": "The characters' expressions and actions read as light or funny"},
    "coming_of_age": {"name": "Coming of age and family", "examples": ["spielberg", "anderson"], "story": "A young person's summer, a friendship, a lesson, a goodbye.",
                      "setting": "Suburbs, bikes, fields, bedrooms, the edge of town.",
                      "sound": "Kids' voices, cicadas, a radio in the distance.",
                      "check": "Young characters are at the centre of the scene"},
    "road": {"name": "Road movie", "examples": ["miller", "lynch"], "story": "Two people, one vehicle, a long road, a change on the way.",
             "setting": "Highways, motels, diners, empty landscapes rolling past.",
             "sound": "Engine, tyres on asphalt, the radio, wind through the window.",
             "check": "A vehicle or a road is part of the scene"},
    "thriller": {"name": "Thriller", "examples": ["scorsese", "lynch"], "story": "A threat, a deadline, a chase, a reveal.",
                 "setting": "Cities, stations, rooftops, tight interiors.",
                 "sound": "A ticking pulse, footsteps, phones, tense silence.",
                 "check": "The characters look tense or in a hurry"},
}

STRENGTHS = ("light", "full")


def pick(style=None, genre=None, strength="full"):
    """The cards for a run's choices, or None when nothing was picked."""
    s = STYLES.get(style or NONE)
    g = GENRES.get(genre or NONE)
    if not (s or g):
        return None
    return {"style": style if s else None, "genre": genre if g else None,
            "strength": strength if strength in STRENGTHS else "full", "s": s, "g": g}


def of(d):
    """The cards stored on a run's director settings (d: rec['director'])."""
    d = d or {}
    return pick(d.get("style"), d.get("genre"), d.get("strength", "full"))


def guide(choice, scenes=False):
    """Extra instructions for the prompt writer and the scene planner (and the fix writer, so a fix keeps the style)."""
    if not choice:
        return ""
    s, g = choice["s"], choice["g"]
    lines = ["", "DIRECTING STYLE AND GENRE. Write every part in this style. The style decides the camera, framing,"
             " light, colour, pace and cutting; the genre decides what happens, where, and its sound motifs."
             " Describe the techniques themselves in plain words; never name a director or a film."]
    if s:
        how = "Lean fully into this style." if choice["strength"] == "full" else "Use a light touch of this style: keep the shot natural."
        lines += [f"Style ({how})",
                  f"- Add to the shot's first line, after its opening words: {s['look']}.",
                  f"- Camera and framing: {s['camera']}",
                  f"- Light and colour: {s['light']}",
                  f"- Pace: {s['pace']}",
                  f"- Sound: {s['sound']}",
                  f"- Music: {s['music']}",
                  f"- Avoid: {s['avoid']}"]
        if scenes:
            lines.append(f"- How the film is built: {s['structure']} Choose shot lengths to match the pace above.")
    if g:
        lines += [f"Genre: {g['name']}", f"- Story: {g['story']}", f"- Settings: {g['setting']}", f"- Sound motifs: {g['sound']}"]
    return "\n".join(lines)


# Checks that only make sense on a shot that asks for them (a wide shot can't pass on a close-up): the words its
# shot text must have. A clip with no such shot doesn't get the check; the other clips of the film carry it.
NEEDS = {
    "A wide shot shows the scale of the place or a large vehicle": r"\bwide\b|establishing|panoram",
    "The frame is either an extreme close-up of a face, eyes or hands, or an extreme wide landscape":
        r"close[- ]?up|\bwide\b|landscape",
    "The camera looks up at the characters from a low angle, or straight down from overhead":
        r"low[- ]angle|overhead|from below|looking up|straight down|top[- ]down",
    "Something is moving fast or physically clashing":
        r"\brun|chase|fight|clash|shove|push|race|leap|jump|crash|charg|sprint|punch|swing|slam|lunge|tackle|fast|speed",
}


def look_checks(choice, shot_text=None):
    """Statements the fidelity monitor checks on the frames (kind 'style'; a 'no' goes to the owner).
    shot_text: the shot the checks go with; a check in NEEDS is left out when that shot doesn't ask for it."""
    import re
    if not choice:
        return []
    out = []
    if choice["s"]:
        out += [{"id": f"st{i + 1}", "kind": "style", "want": f"Style ({choice['s']['name']}): {w}", "_w": w}
                for i, w in enumerate(choice["s"]["checks"])]
    if choice["g"]:
        out.append({"id": "gn1", "kind": "style", "want": f"Genre ({choice['g']['name']}): {choice['g']['check']}",
                    "_w": choice["g"]["check"]})
    keep = lambda c: shot_text is None or c["_w"] not in NEEDS or re.search(NEEDS[c["_w"]], shot_text, re.I)
    return [{k: v for k, v in c.items() if k != "_w"} for c in out if keep(c)]


def check_needs(check):
    """The NEEDS pattern of a look check (by its 'want'), or None when it fits any shot."""
    return next((p for w, p in NEEDS.items() if check.get("want", "").endswith(w)), None)


def catalogue():
    """For the page's picker."""
    return {"styles": [{"id": k, "name": v["name"], "hint": v["hint"], "source": SOURCES.get(k, ""),
                        "genres": [g for g, gv in GENRES.items() if k in gv["examples"]]} for k, v in STYLES.items()],
            "genres": [{"id": k, "name": v["name"], "examples": v["examples"]} for k, v in GENRES.items()],
            "strengths": list(STRENGTHS)}
