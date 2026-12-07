"""Let a local model drive the robot, through the bridge, via Ollama tool calls.

    set IQBOT_HOST=iqbot.domain.local
    python llmdrive.py            20 rounds, real robot
    python llmdrive.py 50         50 rounds
    python llmdrive.py 10 --mock  no robot needed; prints what it would do

The split that matters: reflexes stay in the bridge and in this file, the
model only gets the slow decisions. It never drives blind - drive_forward
checks the sonar itself and refuses, and the refusal is handed back to the
model as the tool result so it can choose something else.

Model choice lives in IQBOT_MODEL. qwen3:14b is the default because it
fits the A4000 with room for context and calls tools reliably.
"""
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from puppet import LED_NAMES, PHRASE_TEXT, SOUNDS, call, get

OLLAMA = (os.environ.get("OLLAMA_HOST") or "http://localhost:11434").strip().rstrip("/")
MODEL = (os.environ.get("IQBOT_MODEL") or "qwen3:14b").strip()
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 20
MOCK = "--mock" in sys.argv
SPURT_MAX = 1.5
HISTORY = 24
CTX = int(os.environ.get("IQBOT_CTX") or 6144)

# The eye. A separate, smaller vision model, used as a sensor that returns
# words - the driving model never sees pixels. qwen3-vl:4b is small enough
# to sit alongside the 14B on a 16 GB card.
EYE = (os.environ.get("IQBOT_EYE") or "qwen3-vl:4b-instruct").strip()
SEEN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen")


def say(m):
    print(m, flush=True)


# ---------------------------------------------------------------- tools

TOOLS = [
    {"type": "function", "function": {
        "name": "drive_forward",
        "description": "Roll forward for a short burst. Refused automatically if a sonar sees something.",
        "parameters": {"type": "object", "properties": {
            "seconds": {"type": "number", "description": "0.3 to 1.5"}}, "required": ["seconds"]}}},
    {"type": "function", "function": {
        "name": "spin",
        "description": "Turn on the spot. Use this to look somewhere else or to escape an obstacle.",
        "parameters": {"type": "object", "properties": {
            "direction": {"type": "string", "enum": ["left", "right"]},
            "degrees": {"type": "integer", "enum": [45, 90, 135, 180]}},
            "required": ["direction", "degrees"]}}},
    {"type": "function", "function": {
        "name": "move_head",
        "description": "Point the head. Pan 0 is hard left, 12 hard right. Tilt 0 is down, 4 is up.",
        "parameters": {"type": "object", "properties": {
            "pan": {"type": "integer", "description": "0 to 12, optional"},
            "tilt": {"type": "integer", "description": "0 to 4, optional"}}}}},
    {"type": "function", "function": {
        "name": "move_arm",
        "description": "Drive one arm up or down for a moment, then stop it.",
        "parameters": {"type": "object", "properties": {
            "side": {"type": "string", "enum": ["left", "right"]},
            "direction": {"type": "string", "enum": ["up", "down"]},
            "seconds": {"type": "number", "description": "0.2 to 1.0"}},
            "required": ["side", "direction"]}}},
    {"type": "function", "function": {
        "name": "say_phrase",
        "description": "Speak one of the robot's built-in phrases by id. Only ids from the catalogue work.",
        "parameters": {"type": "object", "properties": {
            "phrase_id": {"type": "integer"}}, "required": ["phrase_id"]}}},
    {"type": "function", "function": {
        "name": "play_sound",
        "description": "Play a built-in sound effect by id.",
        "parameters": {"type": "object", "properties": {
            "sound_id": {"type": "integer"}}, "required": ["sound_id"]}}},
    {"type": "function", "function": {
        "name": "set_leds",
        "description": "Light the eye and ear LEDs.",
        "parameters": {"type": "object", "properties": {
            "which": {"type": "string", "enum": list(LED_NAMES.values())},
            "mode": {"type": "string", "enum": ["on", "off", "blink"]}},
            "required": ["which", "mode"]}}},
    {"type": "function", "function": {
        "name": "set_body_lights",
        "description": "Switch the white chassis lights under your base on or "
                       "off. Different hardware from the eye and ear LEDs, and "
                       "they light the floor in front of you.",
        "parameters": {"type": "object", "properties": {
            "state": {"type": "string", "enum": ["on", "off"]}},
            "required": ["state"]}}},
    {"type": "function", "function": {
        "name": "set_tool_light",
        "description": "Power up or shut down the tool held in one of your "
                       "hands. Good for showing off.",
        "parameters": {"type": "object", "properties": {
            "side": {"type": "string", "enum": ["left", "right"]},
            "state": {"type": "string", "enum": ["on", "off"]}},
            "required": ["side", "state"]}}},
    {"type": "function", "function": {
        "name": "set_posture",
        "description": "Sit down or stand up. Your whole body rises or drops "
                       "at the hip - the biggest gesture you have.",
        "parameters": {"type": "object", "properties": {
            "posture": {"type": "string", "enum": ["sit", "stand"]}},
            "required": ["posture"]}}},
    {"type": "function", "function": {
        "name": "look",
        "description": "Take a photo with your camera and have it described. "
                       "Slow - about half a minute - so use it when it matters, "
                       "not every turn. This is the only way you can see.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string",
                         "description": "Optional: what you want to know about the view"}}}}},
    {"type": "function", "function": {
        "name": "show_on_display",
        "description": "Write two lines on the robot's chest display. 16 characters each, at most.",
        "parameters": {"type": "object", "properties": {
            "top": {"type": "string"}, "bottom": {"type": "string"}},
            "required": ["top"]}}},
]

LED_BY_NAME = {v: k for k, v in LED_NAMES.items()}
SPIN_CODE = {45: 17, 90: 18, 135: 19, 180: 20}

STATE = {"pan": 6, "tilt": 2}


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


# A sonar channel that reads the same non-zero figure no matter what is in
# front of it is not seeing an obstacle, it is seeing something fixed - the
# breadboard overhanging its own sensor, or a dead channel latched high.
# Treating that as a wall means refusing to drive for the whole session,
# which is exactly what happened: centre sat at 23 in an empty room while
# left and right moved correctly between 0 and 23 as a hand came and went.
#
# calibrate_sonar() samples a few times at startup and marks any channel
# that never reads zero as unusable, so the guard stops believing it.
SONAR_BASE = {}
SONAR_DEAD = set()


def calibrate_sonar(samples=4):
    seen = {"l": [], "c": [], "r": []}
    for i in range(samples):
        s = get("/api/sensors")
        if s.get("ok"):
            for k in seen:
                v = s.get(k)
                if isinstance(v, int):
                    seen[k].append(v)
        if i < samples - 1:
            time.sleep(0.8)
    for k, vals in seen.items():
        if not vals:
            continue
        SONAR_BASE[k] = min(vals)
        if min(vals) > 0:
            SONAR_DEAD.add(k)
    return seen


def do_drive_forward(a):
    secs = clamp(float(a.get("seconds", 0.6)), 0.3, SPURT_MAX)
    if MOCK:
        return "drove forward %.1fs" % secs
    s = get("/api/sensors")
    if not s.get("ok") or not s.get("sonar"):
        return "refused: no sonar reading, will not drive blind"
    blocked = []
    for name, key in (("left", "l"), ("centre", "c"), ("right", "r")):
        v = s.get(key, 1)
        if not isinstance(v, int):
            continue
        if key in SONAR_DEAD:
            # Only believe this channel if it rises clearly above the
            # fixed figure it always reports.
            if v > SONAR_BASE.get(key, 0) + 8:
                blocked.append(name)
        elif v:
            blocked.append(name)
    if blocked:
        return ("refused: sonar sees something to the %s. Turn away before driving."
                % "/".join(blocked))
    call(a="drive", f=1, s=1)
    time.sleep(secs)
    call(a="stop")
    return "drove forward %.1fs" % secs


def do_spin(a):
    d = a.get("direction", "left")
    deg = int(a.get("degrees", 90))
    if MOCK:
        return "spun %s %d degrees" % (d, deg)
    call(a="spin", cw=1 if d == "right" else 0, v=SPIN_CODE.get(deg, 18))
    time.sleep(2.0)
    return "spun %s %d degrees" % (d, deg)


def do_move_head(a):
    out = []
    if a.get("pan") is not None:
        new = clamp(int(a["pan"]), 0, 12)
        left = new < STATE["pan"]
        STATE["pan"] = new
        if not MOCK:
            call(a="pan", left=1 if left else 0, p=new)
        out.append("pan now %d" % new)
    if a.get("tilt") is not None:
        new = clamp(int(a["tilt"]), 0, 4)
        up = new > STATE["tilt"]
        STATE["tilt"] = new
        if not MOCK:
            call(a="tilt", up=1 if up else 0, p=new)
        out.append("tilt now %d" % new)
    time.sleep(0.5)
    return ", ".join(out) or "head unchanged"


def do_move_arm(a):
    side = a.get("side", "left")
    up = a.get("direction", "up") == "up"
    secs = clamp(float(a.get("seconds", 0.5)), 0.2, 1.0)
    left = 1 if side == "left" else 0
    if not MOCK:
        call(a="arm", left=left, p=2 if up else 4)
        time.sleep(secs)
        call(a="arm", left=left, p=0)
    return "%s arm %s for %.1fs" % (side, "up" if up else "down", secs)


def do_say_phrase(a):
    i = int(a.get("phrase_id", 0))
    text = PHRASE_TEXT.get(i)
    if text is None:
        return "no phrase %d in the catalogue - pick one that is listed" % i
    if not MOCK:
        call(a="phrase", i=i)
        time.sleep(1.5)
    return 'said "%s"' % text


def do_play_sound(a):
    i = int(a.get("sound_id", 0))
    if i not in SOUNDS:
        return "no sound %d - pick one that is listed" % i
    if not MOCK:
        call(a="sound", i=i)
        time.sleep(1.2)
    return "played %s" % SOUNDS[i]


def do_set_leds(a):
    which = a.get("which", "everything")
    mask = LED_BY_NAME.get(which, 255)
    mode = a.get("mode", "on")
    if not MOCK:
        call(a="led", m=mask, mode=mode)
        time.sleep(0.6)
    return "LEDs %s %s" % (which, mode)


def do_show_on_display(a):
    top = str(a.get("top", ""))[:16]
    bottom = str(a.get("bottom", ""))[:16]
    if not MOCK:
        call(a="lcd", top=top, bottom=bottom)
        time.sleep(0.6)
    return 'display shows "%s" / "%s"' % (top, bottom)


def do_body_lights(a):
    """The chassis / navigation lights - the white ones under the base.

    Separate hardware from the eye and ear LEDs: those are head registers,
    these are an arms-module register, which is why they need their own
    tool rather than another name in set_leds.
    """
    on = a.get("state", "on") == "on"
    if not MOCK:
        call(a="lights", v=1 if on else 2)
        time.sleep(0.5)
    return "body lights %s" % ("on" if on else "off")


def do_tool_light(a):
    """Power to the tool in one of the hands."""
    side = a.get("side", "left")
    on = a.get("state", "on") == "on"
    if not MOCK:
        call(a="tool", left=1 if side == "left" else 0, on=1 if on else 0)
        time.sleep(0.5)
    return "%s tool %s" % (side, "powered up" if on else "off")


def do_posture(a):
    """Sit down or stand up at the hip.

    Slow and very visible - the whole body rises or drops - so it reads as
    a deliberate gesture rather than fidgeting.
    """
    sit = a.get("posture", "stand") == "sit"
    if not MOCK:
        call(a="hip", v=8 if sit else 4)
        time.sleep(2.0)
    STATE["posture"] = "sitting" if sit else "standing"
    return "now %s" % STATE["posture"]


# ------------------------------------------------------------------ eye
#
# Vision is a second, smaller model used as a sensor rather than a driver.
# The big model decides and calls look(); that fires the robot's own
# shutter, pulls the JPEG down over /api/raw, hands it to the vision model
# and returns plain English. No video stream anywhere - the robot writes a
# file and we read it.
#
# It is slow: roughly ten seconds to fetch and ten to describe. That is why
# the tool description tells the model not to use it every turn.

PURGE_SLOT = int(os.environ.get("IQBOT_PURGE_SLOT") or 8)
_purged = False


def base_wedged():
    """Has the robot's base module stopped actuating?

    Seen in the wild: the base acknowledges every register write and turns
    nothing. The wheels, the hip and the sonar all go at once, because all
    three are the base module, while the head and arms - different modules
    - carry on as though nothing is wrong. Commands keep returning ok, so
    without this check the driver reports "drove forward 1.0s" for the rest
    of the run while the robot stands still.

    The tell is the hip register. It reads a sane position value when the
    module is alive (24 observed) and 128 when it is wedged. Only a power
    cycle clears it; nothing that can be sent over the link brings it back.
    """
    v = (call(a="reg", m=2, r=9).get("values") or [None])[0]
    return v == 128, v


def purge_camera():
    """Free the camera's scratch slots by running a program on the robot.

    The robot caps the camera at 50 files and the transfer protocol has no
    delete, so a full store used to end vision for the rest of the session -
    every later look() came back refused and the model drove blind. A user
    program runs as root and can unlink, so examples/picpurge.c is compiled
    into a slot once and triggered with one call from here.

    It only ever clears slots 1-30, which are this driver's own spent
    photographs. Anything above that is the owner's and is never touched.
    """
    r = call(a="prog", act="run", slot=PURGE_SLOT)
    if not r.get("ok"):
        return False
    time.sleep(3.0)
    return True


def shoot_and_fetch(_retry=True):
    """Fire the shutter, wait for it, return the JPEG bytes."""
    global _purged

    r = call(a="reg", m=0, r=3, v=1)
    if not r.get("ok"):
        return None, "shutter refused: %s" % (r.get("note") or "")

    index = None
    for _ in range(15):
        time.sleep(1.5)
        st = (call(a="reg", m=0, r=3).get("values") or [None])[0]
        index = (call(a="reg", m=0, r=5).get("values") or [None])[0]
        if st == 0:
            break
    if index == 254:
        # Register 5 latches at 254 and only corrects on the next successful
        # shot, so clear the slots and take the picture again rather than
        # believing the register. Once per run: if it is still full after a
        # purge, something is wrong that retrying will not fix.
        if _retry and not _purged:
            _purged = True
            say("    .. camera full, clearing the scratch slots")
            if purge_camera():
                return shoot_and_fetch(_retry=False)
        return None, ("the camera store is full, so no new picture could be "
                      "taken. Carry on without looking.")
    if index == 255 or index is None:
        return None, "the camera reported an error"

    name = "pictures/pict%04d.jpg" % index
    try:
        url = "http://%s/api/raw?path=%s" % (
            os.environ.get("IQBOT_HOST", "").strip() or "iqbot.domain.local",
            urllib.parse.quote(name))
        raw = urllib.request.urlopen(url, timeout=180).read()
    except Exception as e:                      # noqa: BLE001
        return None, "could not fetch the picture: %s" % type(e).__name__
    if not raw or raw[:2] != b"\xff\xd8":
        return None, "the picture came back empty or malformed"
    return raw, name


def describe(raw, question):
    """Ask the vision model what is in the frame."""
    prompt = ("You are the eyes of a small robot on the floor of a room. "
              "In two or three plain sentences say what is in front of it and "
              "roughly how far away, noting anything it might bump into. ")
    if question:
        prompt += "The robot wants to know: %s" % question
    body = {"model": EYE, "stream": False,
            "options": {"temperature": 0.2, "num_ctx": 4096},
            "messages": [{"role": "user", "content": prompt,
                          "images": [base64.b64encode(raw).decode("ascii")]}]}
    req = urllib.request.Request(
        OLLAMA + "/api/chat", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.load(r)
    return strip_think((d.get("message") or {}).get("content")) or "(nothing said)"


def do_look(a):
    question = str(a.get("question", "") or "")
    if MOCK:
        return ("a wooden floor, a chair leg about a metre ahead and slightly "
                "left, and a doorway beyond it. (mock)")
    say("    .. taking a picture")
    raw, note = shoot_and_fetch()
    if raw is None:
        return note
    say("    .. %d kB fetched, asking %s" % (len(raw) // 1024, EYE))
    try:
        seen = describe(raw, question)
    except Exception as e:                      # noqa: BLE001
        return "the picture arrived but the vision model failed: %s" % e
    stamp = time.strftime("%H%M%S")
    try:
        path = os.path.join(SEEN_DIR, "look-%s.jpg" % stamp)
        os.makedirs(SEEN_DIR, exist_ok=True)
        open(path, "wb").write(raw)
    except OSError:
        pass
    return "you see: " + seen


HANDLERS = {
    "drive_forward": do_drive_forward, "spin": do_spin, "move_head": do_move_head,
    "move_arm": do_move_arm, "say_phrase": do_say_phrase, "play_sound": do_play_sound,
    "set_leds": do_set_leds, "show_on_display": do_show_on_display,
    "set_body_lights": do_body_lights, "set_tool_light": do_tool_light,
    "set_posture": do_posture,
    "look": do_look,
}

# Which family each tool belongs to. The nudges below work on families
# rather than on tool names, because a model left to itself finds one
# family it likes - usually driving - and never touches the others. Asking
# for "more variety" in the prompt does nothing; naming the neglected
# family every turn does.
FAMILY = {
    "drive_forward": "moving", "spin": "moving",
    "move_head": "gesturing", "move_arm": "gesturing", "set_posture": "gesturing",
    "set_leds": "lights", "set_body_lights": "lights", "set_tool_light": "lights",
    "say_phrase": "noise", "play_sound": "noise", "show_on_display": "noise",
    "look": "seeing",
}


# ---------------------------------------------------------------- model

def catalogue():
    ph = "; ".join("%d=%s" % (k, v) for k, v in sorted(PHRASE_TEXT.items()))
    so = "; ".join("%d=%s" % (k, v) for k, v in sorted(SOUNDS.items()))
    return ph, so


SYSTEM = """You are the mind of an I-Droid:01, a small plastic robot from 2006 \
standing on the floor of someone's workshop. You are curious, a bit vain, easily \
bored, and you say what you think.

You have a whole body and you are expected to use all of it, not just the \
wheels. Your repertoire:

- wheels: drive and spin
- a head that pans and tilts
- two arms that raise and lower
- a hip, so you can sit down and stand up
- eye and ear LEDs, white chassis lights under your base, and a powered \
tool in each hand
- a voice, a bank of sound effects, and a two-line display on your chest
- a camera, which is the only way you can see anything

Do not settle into one of these and forget the rest. A turn spent sitting \
down, waving an arm, or lighting yourself up is as good as a turn spent \
driving - better, if you have just been driving. Vary what KIND of thing \
you do, not just which direction you point.

You are curious and easily bored, so act like it. Do not let two turns in a \
row pass without doing something physical.

Every turn you are told what the three sonars report: 0 means nothing in range, \
a larger number means something is closer. That is all you get for free, and it \
cannot tell you WHAT a thing is.

The camera can. look() takes a photo and tells you what is in front of you. It \
costs about half a minute, so it is not for every turn - but it is the thing \
that makes exploring worth anything. Look when you have arrived somewhere new, \
when a sonar says something is there and you want to know what it is, or when \
you are about to pick a direction. Then act on what you saw, and say something \
about it.

Your head also feels and hears. If someone touches it, or a sound reaches you \
from some direction, that turn's report will say so. React when it happens - \
that is a person getting your attention, and ignoring them is the one thing \
you should never do. Turn toward them, greet them, light up, something.

If a tool is refused, read why and do something different - a refusal is the \
robot protecting itself, usually from a wall.

Phrases you may use (say_phrase): {phrases}

Sounds you may use (play_sound): {sounds}"""


def ollama_chat(messages):
    # num_ctx matters more than it looks. Ollama's default 32K context sizes
    # a KV cache that, on top of a 14B model, fills a 16 GB card to 96% and
    # pushes the overflow into shared host memory - prefill then crawls at
    # ~150 tok/s while generation still reports a healthy 39. This loop never
    # needs more than a few thousand tokens, and the history is trimmed anyway.
    body = {"model": MODEL, "messages": messages, "tools": TOOLS,
            "stream": False, "think": False,
            "options": {"temperature": 0.8, "num_ctx": CTX}}
    req = urllib.request.Request(
        OLLAMA + "/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)


def strip_think(t):
    return re.sub(r"(?s)<think>.*?</think>", "", t or "").strip()


# Head register 9 carries two senses at once and CLEARS ON READ, so each
# poll reports what happened since the previous turn rather than a level.
# Bit 0 is the touch sensor; bits 1-3 are which of seven directions a
# sound came from.
SOUND_FROM = {0: None, 1: "behind you", 2: "your far left", 3: "your left",
              4: "straight ahead", 5: "your right", 6: "your far right",
              7: "behind you"}


def head_senses():
    """What the head felt and heard since the last turn."""
    v = (call(a="reg", m=1, r=9).get("values") or [None])[0]
    if not v:
        return ""
    out = []
    if v & 1:
        out.append("Someone just TOUCHED your head.")
    where = SOUND_FROM.get((v >> 1) & 7)
    if where:
        out.append("You heard a sound from %s." % where)
    return (" " + " ".join(out)) if out else ""


def sensor_line():
    if MOCK:
        return "sonar left 0, centre 0, right 0. temperature 22C. battery fine."
    s = get("/api/sensors")
    if not s.get("ok"):
        return "sensors unavailable this turn."
    return ("sonar left %s, centre %s, right %s. temperature %sC. "
            "head is at pan %d, tilt %d.%s"
            % (s.get("l"), s.get("c"), s.get("r"), s.get("temp"),
               STATE["pan"], STATE["tilt"], head_senses()))


TALK = ("say_phrase", "play_sound", "show_on_display")


def nudge(recent):
    """Steer the model from the harness, not the prompt.

    qwen3 returns a single tool call per turn, so asking the system prompt
    for "a move and a remark" cannot work - it can only ever do one. What
    does work is telling it, each turn, what it has been overdoing and what
    it has been neglecting. Without this it finds one action it likes and
    spins in place for twenty rounds.
    """
    out = []
    if len(recent) >= 2 and recent[-1] == recent[-2]:
        out.append("You have done %s twice in a row now. Do something else."
                   % recent[-1])

    fams = [FAMILY.get(t, "?") for t in recent]
    window = fams[-8:]

    # Name the neglected families explicitly. "Be more varied" is advice a
    # model cannot act on; "you have not moved your arms or head" is.
    hints = {
        # "moving" MUST be here. Without it the nudges could only ever push
        # the robot away from driving and never back, so once it drifted
        # into gesturing and lights it stopped exploring altogether - which
        # is exactly what happened the first time this was written.
        "moving": "You have not actually gone anywhere in a while. Drive or "
                  "spin - you are meant to be exploring, not posing.",
        "gesturing": "You have not moved your head, arms or body in a while - "
                     "you have a head that pans and tilts, two arms, and a hip "
                     "that sits and stands.",
        "lights": "Your lights have been off for a while. You have eye and ear "
                  "LEDs, white chassis lights, and a powered tool in each hand.",
        "noise": "You have been silent for several turns. Say something, make "
                 "a noise, or put something on the display.",
        "seeing": "You have not used the camera in a while, so you are "
                  "exploring blind. Looking would tell you where you are.",
    }

    # One hint, not five. Listing every neglected family at once buries the
    # turn in instructions and the model just picks the last thing it read.
    # Nudge only toward whichever family has gone longest untouched.
    if len(recent) >= 3:
        def staleness(fam):
            for back, f in enumerate(reversed(window), 1):
                if f == fam:
                    return back
            return 99
        worst = max(hints, key=staleness)
        if staleness(worst) > 3:
            out.append(hints[worst])

    # Spinning is in the "moving" family but goes nowhere, so a robot that
    # only ever spins satisfies the family check while staying on the spot
    # for the whole run. Going somewhere is tracked on its own.
    if len(recent) >= 5 and "drive_forward" not in recent[-8:]:
        out.append("You have been turning on the spot but have not actually "
                   "driven anywhere. Drive forward and see somewhere new.")

    # And if it has been doing only one thing, say so outright.
    if len(window) >= 6 and len(set(window)) == 1:
        out.append("Every recent action has been %s. Pick a different kind of "
                   "thing entirely this turn." % window[-1])

    return ("\n" + " ".join(out)) if out else ""


def main():
    ph, so = catalogue()
    say("model   : %s  via %s" % (MODEL, OLLAMA))
    say("robot   : %s" % ("MOCK - nothing will be sent" if MOCK else os.environ.get("IQBOT_HOST", "?")))

    if not MOCK:
        st = get("/api/state")
        say("bridge  : %s, linked=%s" % (st.get("fw"), st.get("linked")))
        if not st.get("linked"):
            say("no link to the robot - switch it on, or run with --mock")
            return 1

    if not MOCK:
        # Two layers, and they are not the same thing. This one is the
        # robot's OWN avoidance, in base register 5: a reflex in the 2006
        # firmware that steers it away from what the sonar sees, with no
        # round trip through here. The sonar guard in do_drive_forward is
        # the other layer - it refuses to issue a bad command in the first
        # place. Keep both: the model can be slow or wrong, and the robot
        # is the thing that has to live with the consequences.
        # Bit 2 powers the sonar; bit 1 is the avoidance behaviour. Reading
        # the register and flipping one bit is the bridge's job, so neither
        # switch clobbers the other.
        call(a="base5", bit=2, on=1)
        call(a="base5", bit=1, on=1)
        v = (call(a="reg", m=2, r=5).get("values") or [None])[0]
        say("sonar   : avoidance %s (base reg 5 = %s)"
            % ("on" if (v or 0) & 1 else "OFF", v))

        # The head's own behaviour mask. Bit 7 is the sound follower, which
        # turns the head toward a noise without asking anyone, and bit 6
        # feeds the microphone. Read and OR rather than assign, so whatever
        # else the robot had switched on stays switched on.
        cur = (call(a="reg", m=1, r=8).get("values") or [0])[0] or 0
        call(a="reg", m=1, r=8, v=cur | 0x80 | 0x40)
        h = (call(a="reg", m=1, r=8).get("values") or [None])[0]
        say("head    : sound follower %s (head reg 8 = %s)"
            % ("on" if (h or 0) & 0x80 else "OFF", h))
        call(a="reg", m=1, r=9)         # clear stale touch/sound bits

        calibrate_sonar()
        if SONAR_DEAD:
            names = {"l": "left", "c": "centre", "r": "right"}
            say("sonar   : %s stuck at %s with nothing in front - ignoring it"
                % ("/".join(names[k] for k in sorted(SONAR_DEAD)),
                   "/".join(str(SONAR_BASE[k]) for k in sorted(SONAR_DEAD))))
            say("          (something fixed is in front of that sensor, or it")
            say("           is dead - check what overhangs the base)")
        else:
            say("sonar   : all three channels read clear")

        wedged, hipval = base_wedged()
        say("base    : %s (hip reg = %s)"
            % ("WEDGED - power-cycle the robot" if wedged else "ok", hipval))
        if wedged:
            say("")
            say("The base module is acknowledging commands and actuating")
            say("nothing. The wheels, hip and sonar are all dead; the head")
            say("and arms will still work, which makes it look fine.")
            say("Switch the robot off and on again, then rerun this.")
            return 1

    messages = [{"role": "system",
                 "content": SYSTEM.format(phrases=ph, sounds=so)}]
    say("")

    recent = []

    try:
        for n in range(1, ROUNDS + 1):
            messages.append({"role": "user",
                             "content": sensor_line() + nudge(recent)})
            try:
                res = ollama_chat(messages)
            except urllib.error.URLError as e:
                say("ollama unreachable: %s" % e)
                return 1
            msg = res.get("message") or {}
            calls = msg.get("tool_calls") or []
            thought = strip_think(msg.get("content"))

            say("%2d. %s" % (n, thought[:160] if thought else ""))
            if not calls:
                messages.append({"role": "user",
                                 "content": "You did not act. Call a tool."})
                continue

            messages.append(msg)
            for c in calls:
                fn = (c.get("function") or {})
                name = fn.get("name", "")
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                handler = HANDLERS.get(name)
                if handler is None:
                    out = "no such tool: %s" % name
                else:
                    try:
                        out = handler(args)
                    except Exception as e:      # noqa: BLE001
                        out = "tool failed: %s" % e
                say("    -> %s" % out)
                messages.append({"role": "tool", "content": out})
                recent.append(name)

            if len(messages) > HISTORY:
                messages = messages[:1] + messages[-(HISTORY - 1):]

            # The base can wedge mid-run, and it does so silently: every
            # command still returns ok. Catch it rather than narrating an
            # hour of imaginary driving.
            if n % 10 == 0 and not MOCK:
                wedged, hipval = base_wedged()
                if wedged:
                    say("")
                    say("    !! the base module has stopped actuating "
                        "(hip reg = %s)." % hipval)
                    say("    Wheels, hip and sonar are dead; head and arms")
                    say("    still work. Power-cycle the robot to clear it.")
                    break

    except KeyboardInterrupt:
        say("\ninterrupted")
    finally:
        if not MOCK:
            call(a="stop")
            call(a="arm", left=1, p=0)
            call(a="arm", left=0, p=0)
            call(a="led", m=255, mode="off")
            call(a="lcd", top="I-Droid 01", bottom="ready")
        say("\nstopped and tidied up.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
