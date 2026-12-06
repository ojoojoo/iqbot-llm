"""Drive the robot live through the bridge: random antics, random talk.

    set IQBOT_HOST=iqbot.domain.local
    python puppet.py [rounds]

This is deliberately not a program on the robot - every action is an
HTTP call to the bridge, so it can be watched, interrupted with Ctrl-C,
and it always tidies up after itself.

Safety, such as it is on a 2006 toy:
  * forward moves happen only when the centre sonar reports nothing in
    range, and never for more than SPURT seconds at a time;
  * the bridge's own deadman stops the wheels if this script dies while
    they are turning, because it stops hearing from us within 1.5 s;
  * whatever happens, the finally block stops the wheels, stops both
    arms, kills the LEDs and re-centres the head.
"""
import json
import os
import random
import sys
import time
import urllib.parse
import urllib.request

HOST = (os.environ.get("IQBOT_HOST") or "iqbot.domain.local").strip()
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 18
SPURT = 0.6          # seconds of forward motion in one go
TIMEOUT = 20

# Phrases worth hearing, by index into the robot's own bank of 140.
FUNNY = [8, 17, 30, 31, 33, 34, 38, 39, 44, 50, 52, 58, 60, 65, 68, 69,
         73, 81, 82, 84, 86, 88, 89, 93, 94, 99, 100, 101, 103, 104,
         111, 112, 113, 116, 121, 123, 126, 127, 131, 132, 140]
PHRASE_TEXT = {
    8: "I don't understand!", 17: "Don't be smart!", 30: "What are we playing?",
    31: "Now let me rest!", 33: "Help!", 34: "Then let's do something!",
    38: "Bored", 39: "Angry", 44: "Nice yes, but boring!",
    50: "What do you want now?", 52: "I believe it! You won't let me do anything!",
    58: "Come on!", 60: "It's fun!", 65: "Here I am!",
    68: "Let's do something together!", 69: "Let's do it again! It's fun!",
    73: "Let's play!", 81: "I'm having fun!", 82: "Leave me alone!",
    84: "But where have you been?", 86: "Test me!", 88: "I like this game!",
    89: "You are kidding me", 93: "Nobody wants to play with me!", 94: "No!",
    99: "Don't touch me!", 100: "I don't want to play!", 101: "I can't find my way",
    103: "I'm not ugly", 104: "I'm not tired", 111: "Why?", 112: "Perfect!",
    113: "Got it!", 116: "How much I like it !!!", 121: "Look who's talking",
    123: "Are you sure?", 126: "I'm just tired", 127: "Was I good?",
    131: "Do you like me when I'm angry!?! ??", 132: "Did you have fun?",
    140: "Do you want to play with me?",
}
SOUNDS = {1: "horn", 3: "boing", 4: "belch", 7: "explosion", 9: "trumpet",
          12: "laugh", 13: "laugh 2", 14: "WOW!", 15: "whistle"}
LED_NAMES = {8: "left green", 4: "left red", 2: "left yellow",
             128: "right green", 64: "right red", 32: "right yellow",
             17: "both ears", 255: "everything"}

QUIPS = ["Hello there", "I am awake", "Nonsense mode", "Look at me",
         "Still a toy", "Beep boop", "Mischief", "Who did that"]


def call(**params):
    q = urllib.parse.urlencode(params)
    url = "http://%s/api/cmd?%s" % (HOST, q)
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
            return json.load(r)
    except Exception as e:                      # noqa: BLE001
        return {"ok": False, "note": str(e)}


def get(path):
    try:
        with urllib.request.urlopen("http://%s%s" % (HOST, path), timeout=TIMEOUT) as r:
            return json.load(r)
    except Exception as e:                      # noqa: BLE001
        return {"ok": False, "note": str(e)}


def say(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- acts

def act_phrase():
    i = random.choice(FUNNY)
    call(a="phrase", i=i)
    say('   says: "%s"' % PHRASE_TEXT.get(i, "phrase %d" % i))
    time.sleep(1.6)


def act_sound():
    i = random.choice(list(SOUNDS))
    call(a="sound", i=i)
    say("   sound: %s" % SOUNDS[i])
    time.sleep(1.2)


def act_head(state):
    if random.random() < 0.5:
        step = random.choice([-3, -2, -1, 1, 2, 3])
        state["pan"] = max(0, min(12, state["pan"] + step))
        call(a="pan", left=1 if step < 0 else 0, p=state["pan"])
        say("   looks %s, pan now %d" % ("left" if step < 0 else "right", state["pan"]))
    else:
        step = random.choice([-2, -1, 1, 2])
        state["tilt"] = max(0, min(4, state["tilt"] + step))
        call(a="tilt", up=1 if step > 0 else 0, p=state["tilt"])
        say("   tilts %s, tilt now %d" % ("up" if step > 0 else "down", state["tilt"]))
    time.sleep(0.8)


def act_arm():
    left = random.choice([0, 1])
    up = random.choice([True, False])
    secs = round(random.uniform(0.4, 0.9), 2)
    call(a="arm", left=left, p=2 if up else 4)
    time.sleep(secs)
    call(a="arm", left=left, p=0)
    say("   %s arm %s for %.1fs" % ("left" if left else "right",
                                    "up" if up else "down", secs))
    time.sleep(0.3)


def act_led():
    mask = random.choice(list(LED_NAMES))
    mode = random.choice(["on", "blink", "on"])
    call(a="led", m=mask, mode=mode)
    say("   LEDs: %s %s" % (LED_NAMES[mask], mode))
    time.sleep(0.9)
    if random.random() < 0.5:
        call(a="led", m=255, mode="off")


def act_spin():
    cw = random.choice([0, 1])
    amount = random.choice([17, 18])          # 45 or 90 degrees
    call(a="spin", cw=cw, v=amount)
    say("   spins %s %d degrees" % ("clockwise" if cw else "anticlockwise",
                                    45 if amount == 17 else 90))
    time.sleep(2.2)


def act_drive():
    """Forward only into clear air.

    /api/sensors reports the three sonars as top-level l, c and r, with
    "sonar" being merely the flag that the read worked. Zero means
    nothing in range; any other number is something getting close."""
    s = get("/api/sensors")
    if not s.get("ok") or not s.get("sonar"):
        say("   no sonar reading - not driving blind")
        return
    blocked = [n for n, v in (("left", s.get("l", 1)),
                              ("centre", s.get("c", 1)),
                              ("right", s.get("r", 1))) if v]
    if blocked:
        say("   wanted to drive, but the sonar sees something %s - staying put"
            % "/".join(blocked))
        act_phrase()
        return
    call(a="drive", f=1, s=1)
    time.sleep(SPURT)
    call(a="stop")
    say("   nudges forward for %.1fs" % SPURT)
    time.sleep(0.4)


def act_lcd():
    top = random.choice(QUIPS)
    call(a="lcd", top=top, bottom="I-Droid 01")
    say('   display: "%s"' % top)
    time.sleep(0.8)


def act_lights():
    on = random.choice([1, 2])
    call(a="lights", v=on)
    say("   nav lights %s" % ("on" if on == 1 else "off"))
    time.sleep(0.6)


ACTS = ([act_phrase] * 5 + [act_sound] * 3 + [act_head] * 4 + [act_arm] * 3 +
        [act_led] * 3 + [act_spin] * 2 + [act_drive] * 2 + [act_lcd] * 2 +
        [act_lights] * 1)


def main():
    st = get("/api/state")
    say("bridge %s, linked=%s, host=%s" % (st.get("fw"), st.get("linked"), HOST))
    if not st.get("linked"):
        say("waking the link...")
        call(a="phrase", i=14)                 # "Hello"
        time.sleep(4)
        st = get("/api/state")
        say("linked=%s" % st.get("linked"))
    if not st.get("linked"):
        say("no link to the robot - is it switched on?")
        return 1

    state = {"pan": 6, "tilt": 2}
    call(a="lcd", top="Claude is driving", bottom="hold on")
    call(a="phrase", i=19)                     # "Hi, I'm I-Droid"
    time.sleep(1.8)

    try:
        for n in range(1, ROUNDS + 1):
            act = random.choice(ACTS)
            say("%2d." % n)
            if act is act_head:
                act(state)
            else:
                act()
            time.sleep(random.uniform(0.2, 0.7))
    except KeyboardInterrupt:
        say("\ninterrupted - tidying up")
    finally:
        call(a="stop")
        call(a="arm", left=1, p=0)
        call(a="arm", left=0, p=0)
        call(a="led", m=255, mode="off")
        call(a="lights", v=2)
        call(a="pan", left=0, p=6)
        time.sleep(0.4)
        call(a="tilt", up=1, p=2)
        call(a="lcd", top="I-Droid 01", bottom="ready")
        say("\nstopped, LEDs off, head centred.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
