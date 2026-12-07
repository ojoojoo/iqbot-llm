# iqbot-llm

A local language model driving a DeAgostini I-Droid:01 — a plastic
part-work robot from 2006 — around a room, deciding for itself where to
go, looking through its own camera, and saying what it thinks.

Nothing leaves the house. The model runs on your own GPU through
[Ollama](https://ollama.com); the robot is reached over your LAN through
[iqbot-bridge](https://github.com/ojoojoo/iqbot-bridge), an ESP32 that
turns the robot's Bluetooth serial protocol into HTTP.

A real sixteen-round run:

```
 1.  .. 20 kB fetched, asking qwen3-vl:4b-instruct
     -> you see: a dark, cluttered shelf unit with bottles and tools,
        about 1.5 m away. To my right, a metal table holds tangled wires
 3.  -> spun left 90 degrees
 4.  -> said "It's fun!"
 6.  -> drove forward 1.0s
10.  -> you see: a cluttered table with wires, a box, and some electronics
        To my right, a radiator is mounted on the wall
14.  -> spun left 180 degrees
16.  -> refused: sonar sees something to the left/centre. Turn away first.
```

That last line is the point: the model asked to drive, and was told no.

## How it is put together

Two models, with different jobs:

* **`qwen3:14b`** decides. It is handed the sonar readings and a set of
  tools, and picks one per turn. It never sees a pixel.
* **`qwen3-vl:4b-instruct`** is the eye. `look()` takes a photo, pulls it
  off the robot and asks this model what is in it. What comes back is a
  sentence of English, which is what the driving model consumes.

Treating vision as a sensor that returns words, rather than feeding images
to the driver, keeps the driving context small and cheap — and lets the
two models be sized independently.

**Reflexes do not belong in the model.** `drive_forward` reads the sonar
itself and refuses if something is in the way, before any motor moves. The
refusal is handed back as the tool result, so the model learns about the
wall and picks something else. A model that has to be asked nicely not to
drive into furniture will eventually drive into furniture.

## Two things that cost an evening

**Steering belongs in the harness, not the prompt.** qwen3 returns one
tool call per turn, so a prompt asking for "a move and a remark" cannot
be obeyed, however it is worded. Worse, an early prompt said the display
and phrases "are most of your personality" — and the robot dutifully
stood still for twenty rounds, posing. What works is telling the model
each turn what it has been overdoing and what it has been neglecting:

```python
if recent[-1] == recent[-2]:
    "You have done %s twice in a row now. Do something else."
if "look" not in recent[-7:]:
    "You have not used the camera in a while, so you are exploring blind."
```

Thirty lines of harness did what no amount of prompt wording would.

**`num_ctx` matters more than it looks.** Ollama's default 32K context
sizes a KV cache that, on top of a 14B model, fills a 16 GB card to 96%
and pushes the overflow into shared host memory. Prefill then crawls at
~150 tok/s while generation still reports a healthy 39, so the benchmark
looks fine and the loop feels broken. Dropping to 6144 took a round from
about twelve seconds to 3.3.

## Running it

You need Ollama, the two models, and a robot reachable through
iqbot-bridge:

```
ollama pull qwen3:14b
ollama pull qwen3-vl:4b-instruct
```

Put your robot's hostname in `local.cmd`, which git ignores:

```
set IQBOT_HOST=iqbot.yourdomain.local
```

Then:

```
drive.bat          120 rounds, about twenty minutes
drive.bat 40       40 rounds
drive.bat 20 --mock   no robot needed, prints what it would do
```

Ctrl-C stops it; the robot is halted and tidied up on the way out, so it
will not keep driving once you have walked away.

Everything is overridable from the environment:

| variable | default | what it does |
|---|---|---|
| `IQBOT_HOST` | `iqbot.domain.local` | the bridge |
| `IQBOT_MODEL` | `qwen3:14b` | the model that decides |
| `IQBOT_EYE` | `qwen3-vl:4b-instruct` | the model that looks |
| `IQBOT_CTX` | `6144` | context window; see above |
| `OLLAMA_HOST` | `http://localhost:11434` | where Ollama is |

## The tools the model is given

| family | tools |
|---|---|
| moving | `drive_forward` `spin` |
| gesturing | `move_head` `move_arm` `set_posture` |
| lights | `set_leds` `set_body_lights` `set_tool_light` |
| noise | `say_phrase` `play_sound` `show_on_display` |
| seeing | `look` |

`say_phrase` and `play_sound` draw on the robot's own 2006 speech and
sound ROM, so it is limited to things the factory thought a robot should
say. This is a feature.

**The families are the point.** A model handed twelve tools finds one it
likes — driving, always driving — and never touches the rest; the first
version of this spent twenty rounds spinning right and said nothing at
all. The nudges work on families rather than tool names, so what the
model is told each turn is "you have not moved your head, arms or body in
a while" rather than "be more varied", which is not advice anything can
act on.

## What the robot does without being asked

Three reflexes are switched on at startup and then left alone, because a
round trip through a language model is far too slow to be a reflex:

* **Obstacle avoidance** — base register 5, bit 0, with bit 1 powering the
  sonar. This is the 2006 firmware's own behaviour: it steers away from
  what the sonar sees without consulting anyone. The sonar guard inside
  `drive_forward` is a *second*, independent layer that refuses to issue a
  bad command at all. Keep both. The model can be slow or wrong, and the
  robot is the thing that has to live with the result.
* **The sound follower** — head register 8, bit 7, with bit 6 feeding the
  microphone. The head turns toward a noise by itself.
* **Touch and sound direction** — head register 9 carries both at once and
  **clears on read**, so each turn's report says what happened since the
  last one: bit 0 is the touch sensor, bits 1-3 are which of seven
  directions a sound came from. Both are fed to the model in the sensor
  line, and the prompt tells it that a touch is a person asking for
  attention and is the one thing it must never ignore.

`captest.py` and `headtest.py` in iqbot-bridge exercise all of this
against the real robot, which is how each register above was confirmed
rather than assumed.

## Costs, measured

| | |
|---|---|
| a turn with no camera | ~3.3 s |
| a turn with `look()` | ~30-40 s |
| the Bluetooth link | ~1.7-2 kB/s, one transfer at a time |
| a 640x480 photo | 10-120 kB, usually about 25 |

The camera is slow because the robot's link is slow, not because the
vision model is. Budget one look every five or six turns.

**The camera fills up, and the driver now clears it itself.** The robot
holds 50 pictures and the transfer protocol has no delete, so a long run
used to end its own eyesight: once the store was full every later look()
came back refused and the model drove the rest of the session blind.

`examples/picpurge.c` in iqbot-bridge is compiled into a program slot on
the robot once, and `look()` triggers it when a shot is refused, then
retries the shot. It clears slots 1-30 only — this driver's own spent
photographs, already turned into sentences and discarded. Anything above
slot 30 belongs to whoever owns the robot and is never touched.

```
set IQBOT_PURGE_SLOT=8      which program slot holds picpurge
```

If that slot holds something else, point the variable elsewhere or the
purge is simply skipped and look() reports the store as full, as before.

## Files

| | |
|---|---|
| `llmdrive.py` | the driver: tool schema, the loop, the harness nudges |
| `puppet.py` | the robot's vocabulary, and a random-action driver that needs no model at all |
| `drive.bat` | launcher, with Ollama and link checks |
| `timeollama.py` | where the `num_ctx` finding came from |
| `eyetest.py` | the vision path on its own |
| `stagedscan.py` | checks a staged diff for personal data before a push |

## Licence

MIT. The robot is DeAgostini's; this is not affiliated with them.
