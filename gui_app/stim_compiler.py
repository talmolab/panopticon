"""Generate the combined camera-trigger + stim sketch and upload it to the
trigger board the profile's board_fqbn names."""
import math
import re
import subprocess
import tempfile
import shutil
from pathlib import Path

#: The arduino-cli board name (FQBN) of the Arduino Mega 2560, the only
#: trigger board tested. It is the default of the profile's board_fqbn, which
#: every compile and upload takes.
FQBN = "arduino:avr:mega"

#: Where arduino-cli might live, in priority order. Overridable with the
#: PANOPTICON_ARDUINO_CLI environment variable. Kept as a search rather than a
#: constant because the old hardcoded absolute path silently broke Apply on any
#: machine with a different Arduino install — and the failure surfaced as a
#: generic upload error rather than "the tool is missing".
_ARDUINO_CLI_CANDIDATES = (
    r"C:\Program Files\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe",
    r"C:\Program Files (x86)\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe",
    # The Arduino IDE 2.x installer defaults to a per-user install when it is
    # not run elevated, the usual case on a lab PC; expanded at call time.
    r"%LOCALAPPDATA%\Programs\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe",
    "/usr/local/bin/arduino-cli",
    "/usr/bin/arduino-cli",
    "/opt/homebrew/bin/arduino-cli",
)


def arduino_cli_candidates() -> list[str]:
    """The fixed search list with environment variables expanded; an entry
    whose variable is unset is dropped rather than searched literally."""
    import os
    out = []
    for c in _ARDUINO_CLI_CANDIDATES:
        expanded = os.path.expandvars(c)
        if "%" in expanded:
            continue
        out.append(expanded)
    return out


def find_arduino_cli() -> Path | None:
    """Locate arduino-cli, or None. Checked at Apply time, not import time."""
    import os
    env = os.environ.get("PANOPTICON_ARDUINO_CLI")
    if env and Path(env).exists():
        return Path(env)
    on_path = shutil.which("arduino-cli")
    if on_path:
        return Path(on_path)
    for c in arduino_cli_candidates():
        if Path(c).exists():
            return Path(c)
    return None


def arduino_cli_help() -> str:
    """A message that says what to actually DO, for when it is not found."""
    return (
        "arduino-cli was not found, so the stim firmware cannot be compiled or "
        "uploaded.\n\n"
        "Panopticon looked in, in order:\n"
        "  1. $PANOPTICON_ARDUINO_CLI\n"
        "  2. arduino-cli on PATH\n"
        + "".join(f"  {i}. {c}\n" for i, c in enumerate(arduino_cli_candidates(), 3))
        + "\nFix it either way:\n"
        "  - install the Arduino IDE (which bundles arduino-cli), or\n"
        "  - install arduino-cli standalone and put it on PATH, or\n"
        "  - set PANOPTICON_ARDUINO_CLI to its full path.\n\n"
        "Camera acquisition does NOT need this — only the Stimulation editor's "
        "Apply/Test, which compile and flash the trigger board.")


# The safe pins come from the rig profile's `stim_safe_pins` (RigProfile) and
# are held LOW from the instant the sketch boots, before the serial handshake,
# so a powered laser driver never sits on a floating input pin. RULE: this
# module declares no default for them and every entry point takes them as a
# required argument. REASON: gui_app/ is shared between rigs, so a pin named
# here is right for one rig and wrong for the other; the standalone editor's
# own fallback lives beside its only user, in widgets/stimulation_window.py.


def resolve_starts(blocks: list[dict],
                   edges: list[dict]) -> tuple[set[str], set[str]]:
    """Work out where each connected group of blocks begins.

    Returns ``(start_ids, needs_start_ids)``.

    Within one weakly-connected group: an explicit ``start`` flag wins; failing
    that every block with no incoming arrow is a start. A pure loop has
    neither, so it lands in ``needs_start_ids`` — the user has to tick
    "Starting" on one of its blocks or it will not run.

    Two sources feeding one block (fan-in) both resolve as starts here, but the
    graph is then refused by structural_problems(): the shared block would run
    in two chains at once, which has no defined behaviour on the board. When
    one source carries the explicit flag it is the only start, so the other
    source is reached by no chain; structural_problems() refuses that too,
    because a drawn block the board never runs is the same silent collapse.
    """
    ids = [b["id"] for b in blocks]
    id_set = set(ids)
    flagged = {b["id"]: bool(b.get("start")) for b in blocks}
    incoming = {i: 0 for i in ids}
    adj: dict[str, set[str]] = {i: set() for i in ids}
    for e in edges:
        s, d = e["src"], e["dst"]
        if s not in id_set or d not in id_set:
            continue
        incoming[d] += 1
        adj[s].add(d)
        adj[d].add(s)

    starts: set[str] = set()
    needs: set[str] = set()
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            continue
        comp, stack = [], [i]
        seen.add(i)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for n in adj[cur]:
                if n not in seen:
                    seen.add(n)
                    stack.append(n)
        comp.sort(key=ids.index)  # stable, independent of traversal order
        explicit = [c for c in comp if flagged[c]]
        if explicit:
            starts.add(explicit[0])
        else:
            sources = [c for c in comp if incoming[c] == 0]
            if sources:
                starts.update(sources)
            else:
                needs.update(comp)
    return starts, needs


def _extract_chains(blocks: list[dict],
                    edges: list[dict]) -> list[tuple[list[dict], int]]:
    """Follow edges from each start block.

    Returns ``[(ordered_blocks, loop_to), ...]`` where ``loop_to`` is the index
    the chain jumps back to when it reaches the end, or -1 to stop. Walking is
    cycle-safe: revisiting a block closes the loop instead of running forever.
    """
    by_id = {b["id"]: b for b in blocks}
    succ: dict[str, str | None] = {b["id"]: None for b in blocks}
    for e in edges:
        if e["src"] in succ and e["dst"] in by_id:
            succ[e["src"]] = e["dst"]

    starts, _ = resolve_starts(blocks, edges)
    chains: list[tuple[list[dict], int]] = []
    for b in blocks:  # iterate blocks (not the set) to keep output order stable
        if b["id"] not in starts:
            continue
        order: list[dict] = []
        index_of: dict[str, int] = {}
        cur, loop_to = b["id"], -1
        while cur is not None:
            if cur in index_of:
                loop_to = index_of[cur]
                break
            index_of[cur] = len(order)
            order.append(by_id[cur])
            cur = succ[cur]
        chains.append((order, loop_to))
    return chains


def structural_problems(blocks: list[dict], edges: list[dict]) -> list[str]:
    """Graph shapes the compiler cannot turn into chains faithfully.

    Each returns a plain sentence naming the block, so the editor can show it
    and compile_ino can refuse. Both shapes are otherwise SILENT: the sketch
    compiles, stim_paradigm.json records the drawn graph, and the board runs
    something else.

    - **Two outgoing arrows from one block.** A chain has one successor per
      block, so the walker would keep the last edge and drop the other branch
      from the firmware without a word.
    - **Fan-in.** A block reached from two separate starts appears in both
      chains, so the board would run it twice concurrently on one pin. The
      remedy is to duplicate the block so each chain has its own copy. A block
      re-entered by its own chain (a lead-in feeding a loop) is fine: that is
      one chain looping, not two chains sharing a block.
    - **A block no chain reaches.** resolve_starts() lets an explicit Starting
      flag win over the no-incoming-arrow rule, so a second source feeding the
      flagged chain (B->C beside A(start)->C) is in no chain at all, and a
      pure loop with no flag has no start. Either way the block is drawn,
      saved in stim_paradigm.json, and absent from the firmware; pin_conflicts()
      cannot see it because there is only one chain.
    """
    ids = {b["id"] for b in blocks}
    out: list[str] = []
    succs: dict[str, set[str]] = {}
    for e in edges:
        if e["src"] in ids and e["dst"] in ids:
            succs.setdefault(e["src"], set()).add(e["dst"])
    for src in (b["id"] for b in blocks):
        dsts = succs.get(src, set())
        if len(dsts) > 1:
            out.append(f"block {src} has {len(dsts)} outgoing arrows "
                       f"({', '.join(sorted(dsts))}); a block can lead to only "
                       f"one next block")
    if out:
        return out       # chains are not meaningful until the branches are fixed
    owners: dict[str, int] = {}
    shared: list[str] = []
    for i, (chain, _loop_to) in enumerate(_extract_chains(blocks, edges)):
        for b in chain:
            if owners.setdefault(b["id"], i) != i and b["id"] not in shared:
                shared.append(b["id"])
    for bid in shared:
        out.append(f"block {bid} is reached by two chains (fan-in), so it would "
                   f"run twice at once; duplicate the block so each chain has "
                   f"its own copy")
    for bid in (b["id"] for b in blocks):
        if bid not in owners:
            out.append(f"block {bid} is not reached from any starting block, so "
                       f"it would never run; connect it or tick Starting on it")
    return out


def end_time_s(blocks: list[dict], edges: list[dict]) -> float | None:
    """Seconds from paradigm start until the block flagged ``end`` finishes.

    Returns None when nothing is flagged or the flagged block sits outside every
    chain. A looping chain is walked once, so the answer is the block's *first*
    completion — the loop itself keeps running until the recording stops it.
    """
    best = None
    for chain, _loop_to in _extract_chains(blocks, edges):
        t = 0.0
        for blk in chain:
            t += float(blk["dur"])
            if blk.get("end"):
                if best is None or t < best:
                    best = t
                break
    return best


def shared_pins(blocks: list[dict], edges: list[dict]) -> list[int]:
    """Pins that blocks of more than one chain drive."""
    owners: dict[int, set[int]] = {}
    for i, (chain, _loop_to) in enumerate(_extract_chains(blocks, edges)):
        for pin in {int(b["pin"]) for b in chain}:
            owners.setdefault(pin, set()).add(i)
    return sorted(p for p, chain_ids in owners.items() if len(chain_ids) > 1)


def pin_conflicts(blocks: list[dict], edges: list[dict]) -> list[int]:
    """Pins driven by more than one chain in a way the sketch cannot share.

    Chains run concurrently, so two of them on the same pin fight over the
    output — one drives it HIGH while the other drives it LOW and the waveform
    is neither. Reusing a pin *within* a chain is fine: those blocks run in
    sequence.

    Zone blocks are the exception. Chains may share a pin when every block
    of theirs that drives it follows a zone, and no zone is followed on it
    by blocks of two chains. The sketch then gives the pin to one zone at a
    time: of the zones on it that hold an animal, the one entered last
    (compile_ino()). A block that holds the pin LOW (0 Hz or a 0 ms pulse)
    never drives it, so a pause may sit on a shared pin too.
    """
    chains = _extract_chains(blocks, edges)
    out = []
    for pin in shared_pins(blocks, edges):
        followers: dict[str, set[int]] = {}
        plain = False
        for i, (chain, _loop_to) in enumerate(chains):
            for b in chain:
                if int(b["pin"]) != pin:
                    continue
                if is_zone_block(b):
                    followers.setdefault(zone_of(b), set()).add(i)
                elif drive_mode(b["freq"], b["pw"])[0] != "low":
                    plain = True
        if plain or any(len(c) > 1 for c in followers.values()):
            out.append(pin)
    return out


def describe(blocks: list[dict], edges: list[dict]) -> list[dict]:
    """Human-readable chain summary for the provenance record saved with a
    recording — readable without replaying the node graph."""
    out = []
    for chain, loop_to in _extract_chains(blocks, edges):
        steps = []
        for b in chain:
            freq, pw = float(b["freq"]), float(b["pw"])
            kind, duty = drive_mode(freq, pw)
            if kind == "low":
                mode = "off (pin LOW)"
            elif kind == "train":
                mode = duty_text(duty)
            else:
                mode = "constant ON"
            # duration_ms is the exact value the sketch executes; a trace that
            # models step lengths from it shares the board's rounding.
            step = {"pin": int(b["pin"]), "freq_hz": freq,
                    "pulse_width_ms": pw, "duration_s": float(b["dur"]),
                    "duration_ms": dur_to_ms(b["dur"]),
                    "mode": mode}
            # Only a zone block carries the key, so the record of a paradigm
            # without one reads as it did before zone blocks existed.
            if is_zone_block(b):
                step["zone"] = zone_of(b)
            steps.append(step)
        out.append({
            "loops": loop_to >= 0,
            "loops_back_to_step": loop_to if loop_to >= 0 else None,
            "steps": steps,
        })
    return out


def chain_block_ids(blocks: list[dict], edges: list[dict]) -> list[list[str]]:
    """The block ids of each chain, in the order describe() lists its steps.

    Step i of chain c in describe() is block ``chain_block_ids(...)[c][i]``,
    because both walk _extract_chains(). A display that names a step by its
    block on the canvas asks this, never its own walk of the arrows.
    """
    return [[b["id"] for b in chain]
            for chain, _loop_to in _extract_chains(blocks, edges)]


def test_duration_s(blocks: list[dict], edges: list[dict]) -> float | None:
    """How long a bench test of this paradigm runs.

    The end block if one is flagged, otherwise the longest terminating chain.
    None means open-ended — a looping chain that only stops when told to.
    """
    end = end_time_s(blocks, edges)
    if end:
        return end
    chains = _extract_chains(blocks, edges)
    if not chains or any(loop_to >= 0 for _c, loop_to in chains):
        return None
    return max(sum(float(b["dur"]) for b in c) for c, _ in chains)


#: Pins a stim chain must never drive, regardless of rig. 0/1 are the Mega's
#: UART RX0/TX0 — the link the GUI talks to the board over.
RESERVED_SERIAL_PINS = (0, 1)

#: Highest digital pin of the Arduino Mega 2560, the default of the profile's
#: board_max_pin: the board exposes D0-D53 and A0-A15 as digital 54-69. A
#: higher number compiles, but digitalWrite on a pin the board lacks does
#: nothing.
MEGA_MAX_DIGITAL_PIN = 69

#: Largest pin number the sketch's uint8_t pin field holds. A larger one
#: truncates onto a different physical pin, so no board's ceiling exceeds it.
SKETCH_MAX_PIN = 255

#: Widest value the sketch's uint32_t timing fields hold.
UINT32_MAX = 2**32 - 1


def forbidden_pin_uses(blocks: list[dict], trigger_pins=(),
                       max_pin: int = MEGA_MAX_DIGITAL_PIN,
                       gate_pins=()) -> list[tuple[int, str]]:
    """Stim blocks assigned to pins that must never carry a stim waveform.

    max_pin is the profile's board_max_pin, capped at SKETCH_MAX_PIN. A pin
    outside 2..max_pin is refused because the failure is silent: the
    paradigm "runs", stim_trace.csv labels the frames stimulated, and no pin
    was driven (or, above 255, the wrong pin was). A typo of 530 for 53 is one
    keystroke.

    Two further classes, both of which fail SILENTLY — nothing downstream can
    detect either, which is why this is enforced at compile time rather than reviewed:

    - **Camera trigger pins.** The rig's whole alignment model rests on GigE
      BlockID N denoting the same instant on every camera, which holds because
      one board drives every trigger line from one timer. A stim chain on a
      trigger pin makes `updateStim()` inject extra rising edges into ONE
      camera, so that camera's BlockIDs advance faster and BlockID identity
      quietly stops meaning simultaneity. `frame_sync`, `alignment.py` and
      `stim_trace` all take that identity as given.
    - **RX0/TX0 (pins 0 and 1).** Driving them garbles the serial protocol and
      the RDY ack that confirms every start (`TeensyController.start_triggers`),
      which is what tells a started board from a failed start. Pin 0 is
      especially easy to hit because a blank pin field in the editor coerces to
      0.
    - **Gate pins** (the profile's `gate_pins`). The gate is high for exactly
      the recording's triggers, and a device recording on it splits or ends
      its file wherever a stim block pulls the pin low.

    No legitimate paradigm drives any of them. Returns [(pin, reason), ...].
    """
    trig = {int(p) for p in trigger_pins}
    gate = {int(p) for p in gate_pins}
    max_pin = min(int(max_pin), SKETCH_MAX_PIN)
    out: list[tuple[int, str]] = []
    for pin in sorted({int(b["pin"]) for b in blocks}):
        if pin in trig:
            out.append((pin, "camera trigger line — extra edges on one camera "
                             "would break cross-camera block-ID alignment"))
        elif pin in gate:
            out.append((pin, "recording gate (gate_pins) — a stim waveform "
                             "would cut the gate the recording's devices "
                             "follow"))
        elif pin in RESERVED_SERIAL_PINS:
            out.append((pin, "UART RX0/TX0 — would garble the trigger-board "
                             "serial link and the RDY ack"))
        elif pin < 0 or pin > max_pin:
            out.append((pin, f"not a digital pin on this board (2..{max_pin}) — "
                             f"the block would compile but drive nothing, or "
                             f"a different pin"))
    return out


def dur_to_ms(dur_s) -> int:
    """Block duration in whole milliseconds, rounded to nearest.

    One rounding rule shared by the sketch and describe(), so the per-frame
    trace models the same block boundaries the board executes. Truncation
    would put 1.001 s at 1000 ms and drift a looping paradigm by a millisecond
    per block per cycle.
    """
    return int(round(float(dur_s) * 1000.0))


def block_timing(blk: dict) -> tuple[int, int, int]:
    """``(period_us, pw_us, dur_ms)`` for one block, as integers.

    Period and pulse width are resolved to integer microseconds here so the
    sketch does no floating-point math: updateStim() runs inside the camera
    trigger's busy-wait, where an AVR float divide (~30 us) would blunt the
    ~0.35 us edge precision of the trigger firmware.
    """
    freq, pw = float(blk["freq"]), float(blk["pw"])
    period_us = int(round(1e6 / freq)) if freq > 0 else 0
    pw_us = int(round(pw * 1000.0))
    return period_us, pw_us, dur_to_ms(blk["dur"])


def drive_mode(freq, pw) -> tuple[str, float]:
    """How a block's frequency (Hz) and pulse width (ms) drive its pin.

    Returns ``(kind, duty_percent)``. ``kind`` is ``"low"`` (the pin stays
    LOW), ``"train"`` (a pulse train), ``"constant"`` (the pulse width equals
    the period, so the pin is held HIGH) or ``"impossible"`` (the pulse width
    exceeds the period, which the firmware also holds HIGH).

    RULE: every place that says whether a block is a train or a constant level
    asks this, and this decides on block_timing()'s integer microseconds.
    REASON: those integers are what updateStim() compares. A float comparison
    disagrees with the board where the pulse width rounds onto the period: at
    7 Hz with a 142.857 ms pulse the board holds the pin HIGH while a float
    test calls it a 99.9999% train.
    """
    freq, pw = float(freq), float(pw)
    if not (freq > 0 and pw > 0) or math.isinf(freq):
        # Also NaN, and a frequency so high its period rounds to 0 us.
        return "low", 0.0
    if math.isinf(pw):
        return "impossible", math.inf
    period_us, pw_us, _ = block_timing({"freq": freq, "pw": pw, "dur": 0})
    if period_us <= 0 or pw_us <= 0:
        return "low", 0.0
    duty = pw_us / period_us * 100.0
    if pw_us > period_us:
        return "impossible", duty
    if pw_us == period_us:
        return "constant", duty
    return "train", duty


def duty_text(duty: float) -> str:
    """A train's duty cycle as a label, for example ``"7% duty"``.

    Four significant figures, because the duty is a ratio of integer
    microseconds: a 10 ms pulse at 7 Hz is 7.00001%, and the label should say
    7%. A train never reads 100% or 0%: its pin goes both HIGH and LOW every
    period, so a duty that would round to either keeps the figures that show
    it does.
    """
    for digits in range(4, 16):
        text = f"{duty:.{digits}g}"
        if 0.0 < float(text) < 100.0:
            break
    return f"{text}% duty"


def parameter_problems(blocks: list[dict]) -> list[tuple[str, str]]:
    """Blocks whose numbers the firmware cannot execute as written.

    Each is a silent failure on the board: the sketch runs, the trace labels
    frames stimulated, and the pin does something else. Returns
    ``[(block_id, reason), ...]``. A pulse width at or above the period is NOT
    a problem here: it means constant ON by design.

    - a frequency whose period rounds to 0 us (above 2 MHz): the firmware reads
      period 0 as "hold LOW" and the block never fires
    - a frequency set with a NON-ZERO pulse width that rounds to 0 us: the
      firmware holds LOW where describe() and the trace model a train. A pulse
      width of exactly 0 is not a problem: firmware, describe() and stim_trace
      all read it as an off period, and the editor's blank width field is 0
    - a duration under 1 ms: rounds to 0 ms, and a zero-length block makes the
      advance loop spin its full guard on every updateStim() call inside the
      trigger busy-wait
    - any value above 2**32-1: the uint32_t fields truncate it to a wrong value
    - a negative frequency, pulse width or duration
    """
    out: list[tuple[str, str]] = []
    for b in blocks:
        bid = str(b.get("id", "?"))
        freq, pw, dur = float(b["freq"]), float(b["pw"]), float(b["dur"])
        if freq < 0 or pw < 0 or dur < 0:
            out.append((bid, "frequency, pulse width and duration cannot be negative"))
            continue
        period_us, pw_us, dur_ms = block_timing(b)
        if freq > 0 and period_us == 0:
            out.append((bid, f"{freq:g} Hz has a period under 1 us, which the "
                             f"firmware holds LOW; the highest usable "
                             f"frequency is 1 MHz"))
        if freq > 0 and pw > 0 and pw_us == 0:
            out.append((bid, f"a pulse width of {pw:g} ms rounds to 0 us, so "
                             f"the block would hold LOW; the shortest pulse the "
                             f"firmware can emit is 0.001 ms, and 0 means an "
                             f"off period"))
        if dur_ms < 1:
            out.append((bid, f"a duration of {dur:g} s is below the 1 ms "
                             f"resolution of the firmware"))
        if is_zone_block(b) and zone_of(b) not in ZONE_NAMES:
            out.append((bid, f"zone {zone_of(b)!r} is not a zone name; zones "
                             f"are the letters A to P"))
        if is_zone_block(b) and drive_mode(freq, pw)[0] == "low":
            out.append((bid, "a zone block holds its pin LOW whether or not a "
                             "mouse is in the zone; give it a frequency and a "
                             "pulse width"))
        for name, val in (("period", period_us), ("pulse width", pw_us),
                          ("duration", dur_ms)):
            if val > UINT32_MAX:
                out.append((bid, f"the {name} exceeds the firmware's 32-bit "
                                 f"field ({val} > {UINT32_MAX})"))
    return out


def gate_pin_problems(gate_pins, trigger_pins=(),
                      max_pin: int = MEGA_MAX_DIGITAL_PIN) -> list[tuple[int, str]]:
    """Gate pins the sketch cannot drive as a gate. Returns [(pin, reason), ...].

    The profile loader refuses each of these first, and compile_ino refuses
    them again for a caller with no profile. A gate on the serial link garbles
    the RDY ack, a gate on a camera trigger line turns that line into one long
    pulse, and a pin outside 2..max_pin drives nothing.
    """
    trig = {int(p) for p in trigger_pins}
    max_pin = min(int(max_pin), SKETCH_MAX_PIN)
    out: list[tuple[int, str]] = []
    pins = [int(p) for p in gate_pins]
    for pin in sorted(set(pins)):
        if pin in RESERVED_SERIAL_PINS:
            out.append((pin, "UART RX0/TX0, the trigger board's serial link"))
        elif pin in trig:
            out.append((pin, "also a camera trigger line"))
        elif pin < 2 or pin > max_pin:
            out.append((pin, f"not a digital pin on this board (2..{max_pin})"))
        if pins.count(pin) > 1:
            out.append((pin, "listed twice"))
    return out


def _gate_snippets(gate_pins: list[int]) -> dict[str, str]:
    """The sketch text the gate adds, by the place it goes in compile_ino().

    Every entry is empty, and the RDY line keeps its four fields, when there
    are no gate pins. That keeps such a sketch identical to one compiled
    before the gate existed, so no board is reflashed for it.
    """
    if not gate_pins:
        return {"block": "", "raise": "", "boot": "", "read": "",
                "drop": "", "read_loop": "",
                "ack": "  Serial.println(SKETCH_ID);"}
    pin_list = ", ".join(str(p) for p in gate_pins)
    block = (
        "\n"
        "// ===== RECORDING GATE =====\n"
        "// The profile's gate_pins: LOW from boot, raised with the first trigger edge\n"
        "// of a start that asks for the gate, and dropped with the last trigger pulse\n"
        "// when the next command (the stop) arrives.\n"
        f"const uint8_t GATE_PINS[] = {{{pin_list}}};\n"
        f"const int N_GATE_PINS = {len(gate_pins)};\n"
        "bool GATE_ARMED = false;    // the last command asked for the gate\n"
        "bool GATE_PENDING = false;  // raise the gate at the next trigger edge\n"
        "\n"
        "// pinMode first, then LOW, as allStimLow() does.\n"
        "void gatesLow() {\n"
        "  for (int i = 0; i < N_GATE_PINS; i++) {\n"
        "    pinMode(GATE_PINS[i], OUTPUT);\n"
        "    digitalWrite(GATE_PINS[i], LOW);\n"
        "  }\n"
        "}\n"
        "\n"
        "void gatesHigh() {\n"
        "  for (int i = 0; i < N_GATE_PINS; i++) digitalWrite(GATE_PINS[i], HIGH);\n"
        "  GATE_PENDING = false;\n"
        "}\n"
        "\n"
        "// The command's optional field after the frame rate: 1 asks for the gate.\n"
        "// Read after the command's delay(500), when the whole line has arrived.\n"
        "// Without the field, parseFloat() spends on the trailing newline the same\n"
        "// timeout the drain after it would, so the ack is no later.\n"
        "void readGate() {\n"
        "  GATE_ARMED = Serial.available() && Serial.parseFloat() > 0.5;\n"
        "  GATE_PENDING = GATE_ARMED && FPS_OUT > 0;\n"
        "}\n")
    return {
        "block": block,
        # Microseconds after every camera's edge, so it never delays one.
        "raise": "    if (GATE_PENDING) gatesHigh();   // the first trigger edge\n",
        # Before readPins(), where setup() blocks on the handshake.
        "boot": "  gatesLow();\n",
        "read": "  readGate();\n",
        # loop() reads a command only at a period boundary, where camsLow()
        # ends the last trigger pulse, so the gate falls with that pulse.
        "drop": "    gatesLow();\n",
        "read_loop": "    readGate();\n",
        "ack": ("  Serial.print(SKETCH_ID);\n"
                "  Serial.print(' ');\n"
                "  Serial.println(GATE_ARMED ? 1 : 0);"),
    }


#: Milliseconds a zone keeps its state after the host's last byte for it. The
#: host resends every zone's state many times a second, so a host that hangs
#: or exits stops the zone blocks this long after its last byte.
ZONE_WATCHDOG_MS = 250

#: The zones a paradigm may name, in the order of their bits on the board.
#: The host's byte for a zone is its letter: in capitals while a mouse is in
#: it, in lower case while none is. No start or stop command holds a letter:
#: they are digits, commas, a minus sign and a newline.
ZONE_NAMES = "ABCDEFGHIJKLMNOP"


def zone_of(blk: dict) -> str | None:
    """The zone a block follows (closed loop), or None for a block that
    pulses regardless."""
    z = blk.get("zone")
    return str(z) if z else None


def is_zone_block(blk: dict) -> bool:
    """True for a block that runs only while the host reports a mouse in its
    zone (closed loop)."""
    return zone_of(blk) is not None


def zone_byte(name: str, in_zone: bool) -> bytes:
    """The byte that tells a zone sketch whether a mouse is in zone `name`."""
    if name not in ZONE_NAMES or len(name) != 1:
        raise ValueError(f"zone {name!r} is not one of {ZONE_NAMES}")
    return (name.upper() if in_zone else name.lower()).encode("ascii")


def _zone_snippets(n_zones: int, shared: dict | None = None) -> dict[str, str]:
    """The sketch text zone blocks add, by the place it goes in compile_ino().

    ``n_zones`` is one more than the highest zone index a block uses, 0 for
    none. Every entry is empty without zone blocks, which keeps such a sketch
    identical to one compiled before zone blocks existed, so no board is
    reflashed for them.

    ``shared`` maps each pin that zone blocks of several chains share
    (pin_conflicts() allows nothing else to) to the longest period, in
    microseconds, of the blocks on it. The sketch then numbers each zone's
    entries, and a zone block drives a shared pin only while its zone is,
    of the zones on that pin that hold an animal, the one entered last. It
    keeps each shared pin's last rise and the chain that raised it
    (raisePin()), which a hand-over waits on. Without a shared pin the text
    is what it was before pins could be shared, byte for byte.
    """
    if not n_zones:
        return {"field": "", "block": "", "update": "", "drain": "",
                "guard": "", "drop": "", "init": "", "clamp": ""}
    shared = dict(sorted((shared or {}).items()))
    entered = ""
    if shared:
        pins = ", ".join(str(p) for p in shared)
        holds = ", ".join(f"{max(1, h)}UL" for h in shared.values())
        entered = (
            "\n"
            "// Zones whose blocks share a pin: when each zone was last entered, as a\n"
            "// count of entries. A shared pin follows the zone entered last of those\n"
            "// that hold an animal.\n"
            "uint32_t ZONE_ENTRIES = 0;\n"
            "uint32_t ZONE_ENTERED[N_ZONES];\n"
            "\n"
            "// Pins that blocks of several chains share: when each last rose, and the\n"
            "// chain that raised it. A rise is kept no older than the longest period\n"
            "// of the pin's blocks, so micros() wrapping cannot make an old rise look\n"
            "// recent.\n"
            f"const uint8_t N_SHARED = {len(shared)};\n"
            f"const uint8_t SHARED_PINS[N_SHARED] = {{{pins}}};\n"
            f"const uint32_t SHARED_HOLD_US[N_SHARED] = {{{holds}}};\n"
            "uint32_t SHARED_ROSE_US[N_SHARED];\n"
            "int SHARED_ROSE_BY[N_SHARED];\n"
            "\n"
            "int sharedSlot(uint8_t pin) {\n"
            "  for (uint8_t k = 0; k < N_SHARED; k++) {\n"
            "    if (SHARED_PINS[k] == pin) return k;\n"
            "  }\n"
            "  return -1;\n"
            "}\n"
            "\n"
            "// Raises chain c's pin, and notes the rise when the pin is shared.\n"
            "void raisePin(uint8_t pin, int c, uint32_t nowUs) {\n"
            "  digitalWrite(pin, HIGH);\n"
            "  int k = sharedSlot(pin);\n"
            "  if (k >= 0) {\n"
            "    SHARED_ROSE_US[k] = nowUs;\n"
            "    SHARED_ROSE_BY[k] = c;\n"
            "  }\n"
            "}\n")
    bump = ("      if (!(ZONE_BITS & (uint16_t)(1u << k))) ZONE_ENTERED[k] = ++ZONE_ENTRIES;\n"
            if shared else "")
    block = (
        "\n"
        "// ===== CLOSED-LOOP ZONES =====\n"
        "// The host tracks the animals and sends one byte per zone and update: the\n"
        "// zone's letter in capitals ('A' for zone A) while a mouse is in it, in lower\n"
        "// case ('a') while none is. A zone block pulses only while its zone's bit is\n"
        "// set. The watchdog clears a zone's bit once no byte for it has arrived for\n"
        "// ZONE_WATCHDOG_MS, so a host that hangs or exits cannot leave a zone block\n"
        "// running.\n"
        f"const uint32_t ZONE_WATCHDOG_MS = {ZONE_WATCHDOG_MS}UL;\n"
        f"const uint8_t N_ZONES = {n_zones};\n"
        "uint16_t ZONE_BITS = 0;\n"
        "uint32_t ZONE_SEEN_MS[N_ZONES];\n"
        f"{entered}"
        "\n"
        "// Consumes one zone byte, 'A' to 'P' or 'a' to 'p', or returns false for any\n"
        "// other byte. A letter for a zone no block uses is consumed and ignored.\n"
        "// loop() calls it before its reconfigure check, because a zone byte that\n"
        "// reached readPins() would stop the triggers until a full command arrived.\n"
        "bool zoneByte() {\n"
        "  int c = Serial.peek();\n"
        "  bool upper = (c >= 'A' && c <= 'P');\n"
        "  if (!upper && !(c >= 'a' && c <= 'p')) return false;\n"
        "  Serial.read();\n"
        "  uint8_t k = upper ? (uint8_t)(c - 'A') : (uint8_t)(c - 'a');\n"
        "  if (k < N_ZONES) {\n"
        "    if (upper) {\n"
        f"{bump}"
        "      ZONE_BITS |= (uint16_t)(1u << k);\n"
        "      ZONE_SEEN_MS[k] = (uint32_t)millis();\n"
        "    } else {\n"
        "      ZONE_BITS &= (uint16_t)~(1u << k);\n"
        "    }\n"
        "  }\n"
        "  return true;\n"
        "}\n")
    arbitrate = (
        "    // On a pin that other chains' zone blocks share, a zone block yields\n"
        "    // the pin, as if its zone were out, while another zone on the pin\n"
        "    // that holds an animal was entered after its own. Taking the pin over,\n"
        "    // it also waits, as if its zone were out, while another chain holds\n"
        "    // the pin HIGH or raised it less than this block's period ago: a\n"
        "    // hand-over never cuts a pulse short, and never pulses the pin faster\n"
        "    // than the block that takes it over.\n"
        "    bool yields = false;\n"
        "    int k = (blk->zone && (ZONE_BITS & (1u << (blk->zone - 1))))\n"
        "            ? sharedSlot(blk->pin) : -1;\n"
        "    if (k >= 0) {\n"
        "      if (SHARED_ROSE_BY[k] != c && nowUs - SHARED_ROSE_US[k] < blk->period_us) {\n"
        "        yields = true;\n"
        "      }\n"
        "      for (int d = 0; d < NUM_CHAINS; d++) {\n"
        "        if (d == c || CS[d].done) continue;\n"
        "        StimBlock* o = &STIM_CHAINS[d].blocks[CS[d].idx];\n"
        "        if (o->pin != blk->pin) continue;\n"
        "        if (CS[d].pin_high) yields = true;\n"
        "        if (o->zone && (ZONE_BITS & (1u << (o->zone - 1)))\n"
        "            && ZONE_ENTERED[o->zone - 1] > ZONE_ENTERED[blk->zone - 1]) {\n"
        "          yields = true;\n"
        "        }\n"
        "      }\n"
        "    }\n") if shared else ""
    head = ("    if (blk->zone && (yields || !(ZONE_BITS & (1u << (blk->zone - 1))))) {\n"
            if shared else
            "    if (blk->zone && !(ZONE_BITS & (1u << (blk->zone - 1)))) {\n")
    update = (
        f"{arbitrate}"
        "    // A zone block pulses only while a mouse is in its zone. Outside it, a\n"
        "    // pulse in flight still finishes, since a pulse is never cut short, and\n"
        "    // the pin then holds LOW. The anchor is kept at most one period old, so\n"
        "    // a mouse entering fires the next pulse at once when a full period has\n"
        "    // passed since the last one, and never sooner: re-entry cannot raise\n"
        "    // the pulse rate above the block's frequency.\n"
        f"{head}"
        "      if (cs->pin_high && (blk->pw_us >= blk->period_us\n"
        "                           || nowUs - cs->rise_us >= blk->pw_us)) {\n"
        "        digitalWrite(blk->pin, LOW);\n"
        "        cs->pin_high = false;\n"
        "      }\n"
        "      if (nowUs - cs->period_anchor_us > blk->period_us) {\n"
        "        cs->period_anchor_us = nowUs - blk->period_us;\n"
        "      }\n"
        "      cs->fresh = false;\n"
        "      continue;\n"
        "    }\n")
    drain = (
        "  // Zone bytes first, at the period boundary, so they never reach the\n"
        "  // reconfigure branch below. The last one read for a zone wins.\n"
        "  while (Serial.available() && zoneByte()) {}\n"
        "  for (uint8_t k = 0; k < N_ZONES; k++) {\n"
        "    if ((ZONE_BITS & (1u << k))\n"
        "        && (uint32_t)millis() - ZONE_SEEN_MS[k] > ZONE_WATCHDOG_MS) {\n"
        "      ZONE_BITS &= (uint16_t)~(1u << k);\n"
        "    }\n"
        "  }\n")
    return {
        "field": "  uint8_t zone;         // 0, or 1 + its zone's bit: pulse only while set\n",
        "block": block,
        "update": update,
        "drain": drain,
        # The reconfigure branch decides on the byte at the head, not on a
        # second Serial.available(): a zone byte arriving between the drain
        # and that test would otherwise enter the branch, and readPins()
        # would skip it and every later zone byte, triggering nothing until
        # the stop.
        "guard": " && !zoneByte()",
        # Every start and stop begins with every zone empty.
        "drop": "    ZONE_BITS = 0;\n",
        # A start begins with no rise on any shared pin.
        "init": ("  for (uint8_t k = 0; k < N_SHARED; k++) {\n"
                 "    SHARED_ROSE_US[k] = nowUs - SHARED_HOLD_US[k];\n"
                 "    SHARED_ROSE_BY[k] = -1;\n"
                 "  }\n") if shared else "",
        "clamp": ("  for (uint8_t k = 0; k < N_SHARED; k++) {\n"
                  "    if (nowUs - SHARED_ROSE_US[k] > SHARED_HOLD_US[k]) {\n"
                  "      SHARED_ROSE_US[k] = nowUs - SHARED_HOLD_US[k];\n"
                  "    }\n"
                  "  }\n") if shared else "",
    }


def compile_ino(blocks: list[dict], edges: list[dict],
                safe_pins, trigger_pins=(),
                max_pin: int = MEGA_MAX_DIGITAL_PIN,
                gate_pins=()) -> str:
    """Return the .ino source for the combined camera-trigger + stim sketch.

    safe_pins is required: it comes from the rig profile's `stim_safe_pins` and
    names the pins held LOW from boot regardless of what the workflow uses. A
    caller without a profile must pass it explicitly (an empty list is a real
    statement that the rig has no laser pin), never rely on a default.

    trigger_pins come from the profile too, and are refused rather than
    compiled: see forbidden_pin_uses(). Raises ValueError so a graph that would
    corrupt cross-camera alignment can never reach the board. The RX0/TX0 and
    pin-range checks are unconditional; the trigger-pin check needs the
    profile, so callers that have one MUST pass it. max_pin is the profile's
    board_max_pin, the ceiling of the pin-range check, and callers that have
    a profile pass it for the same reason.

    gate_pins is the profile's `gate_pins`, and callers that have a profile
    MUST pass it too. A sketch with gate pins holds them LOW from boot and
    raises them with the first trigger edge of a start whose command asks
    for the gate (TeensyController.start_triggers' ``gate``), and they fall
    with the last trigger pulse when the next command arrives. With no gate
    pins the sketch is the same text, byte for byte, as one compiled before
    gate pins existed, so its identity and its RDY line do not change. A
    sketch with gate pins appends the gate's state to its RDY line.

    A block with ``zone`` set to a zone name (a letter of ZONE_NAMES) pulses
    only while the host reports a mouse in that zone (zone_byte(), read at
    each trigger period's boundary). The zone code is emitted only when some
    block is a zone block, so every other sketch is the same text, byte for
    byte, as before zone blocks existed. sketch_has_zone() tells the two
    apart.

    Also raises ValueError for parameter_problems() (numbers the firmware
    would silently execute as something else) and structural_problems()
    (branches or fan-in the chain walker would silently collapse). The editor
    runs the same three checks before Apply/Test/Record to explain the refusal.
    """
    gate_bad = gate_pin_problems(gate_pins, trigger_pins, max_pin)
    if gate_bad:
        detail = "; ".join(f"pin {p}: {why}" for p, why in gate_bad)
        raise ValueError(f"gate pin the sketch cannot drive — {detail}")
    bad = forbidden_pin_uses(blocks, trigger_pins, max_pin, gate_pins)
    if bad:
        detail = "; ".join(f"pin {p}: {why}" for p, why in bad)
        raise ValueError(f"stim block on a forbidden pin — {detail}")
    params = parameter_problems(blocks)
    if params:
        detail = "; ".join(f"block {bid}: {why}" for bid, why in params)
        raise ValueError(f"stim block the firmware cannot execute — {detail}")
    shape = structural_problems(blocks, edges)
    if shape:
        raise ValueError("stim graph cannot be compiled faithfully — "
                         + "; ".join(shape))

    clash = pin_conflicts(blocks, edges)
    if clash:
        raise ValueError(
            f"pin {', '.join(str(p) for p in clash)} is driven by more than "
            f"one chain, and the sketch can share a pin only between zone "
            f"blocks that follow different zones")

    chains = _extract_chains(blocks, edges)
    n = len(chains)
    used = [ZONE_NAMES.index(zone_of(b)) for chain, _ in chains for b in chain
            if is_zone_block(b)]
    has_zone = bool(used)
    # The pins zone blocks share, each with the longest period on it. A pin
    # that chains share through pauses alone is never raised, so it needs
    # none of the sharing code.
    shared: dict[int, int] = {}
    for pin in shared_pins(blocks, edges):
        on_pin = [b for chain, _ in chains for b in chain if int(b["pin"]) == pin]
        if any(is_zone_block(b) for b in on_pin):
            shared[pin] = max(block_timing(b)[0] for b in on_pin)
    zone = _zone_snippets(max(used) + 1 if used else 0, shared)
    # A pin shared between chains is written LOW at a block's end only by
    # the chain holding it HIGH: an unconditional write there would cut
    # short another chain's pulse in flight. A pin no other chain drives is
    # LOW already whenever its chain does not hold it HIGH, so a sketch
    # without a shared pin keeps the unconditional write, byte for byte.
    advance_low = ("      if (cs->pin_high) digitalWrite(blk->pin, LOW);\n"
                   if shared else "      digitalWrite(blk->pin, LOW);\n")

    chain_defs_parts: list[str] = []
    chain_refs: list[str] = []
    all_stim_pins: set[int] = {int(p) for p in safe_pins}

    for i, (chain, loop_to) in enumerate(chains):
        entries = []
        for blk in chain:
            pin = int(blk["pin"])
            freq = float(blk["freq"])
            pw = float(blk["pw"])
            dur_s = float(blk["dur"])
            # Integer microseconds and milliseconds only; see block_timing().
            period_us, pw_us, dur_ms = block_timing(blk)
            zone_field = (f", {ZONE_NAMES.index(zone_of(blk)) + 1 if is_zone_block(blk) else 0}u"
                          if has_zone else "")
            zone_note = (f", zone {zone_of(blk)} only" if is_zone_block(blk)
                         else "")
            entries.append(
                f"  {{{pin}u, {period_us}UL, {pw_us}UL, {dur_ms}UL{zone_field}}},"
                f"   // {freq:g} Hz, {pw:g} ms pulse, {dur_s:g} s{zone_note}"
            )
            all_stim_pins.add(pin)
        chain_defs_parts.append(
            f"const int CHAIN_{i}_LEN = {len(chain)};\n"
            f"StimBlock CHAIN_{i}[] = {{\n" + "\n".join(entries) + "\n};"
        )
        chain_refs.append(f"  {{CHAIN_{i}, CHAIN_{i}_LEN, {loop_to}}}")

    if n:
        chain_defs = "\n\n".join(chain_defs_parts)
        chain_table = (
            "StimChainRef STIM_CHAINS[] = {\n" + ",\n".join(chain_refs) + "\n};"
        )
    else:
        chain_defs = "// No stimulus chains defined."
        chain_table = (
            "StimBlock _dummy_blk = {0, 0UL, 0UL, 0UL};\n"
            "StimChainRef STIM_CHAINS[1] = {{&_dummy_blk, 0, -1}};"
        )

    pins_sorted = sorted(all_stim_pins)
    # A zero-length array is invalid C++, so emit a placeholder the loop skips.
    pin_list = ", ".join(str(p) for p in pins_sorted) if pins_sorted else "0"
    n_pins = len(pins_sorted)
    state_arr = max(n, 1)
    sketch_id = _SKETCH_ID_TOKEN
    gate = _gate_snippets(sorted({int(p) for p in gate_pins}))

    body = f"""\
// Panopticon: camera trigger + stimulus paradigm
// Auto-generated by Panopticon Stimulation Editor -- do not edit by hand.

// ===== CAMERA TRIGGER =====
const uint32_t BAUDRATE = 115200;
int CAM_PINS[100];
int N_CAMS = 0;
float FPS_OUT = 0;
unsigned long FRAME_PERIOD = 0;
unsigned long FRAME_START = 0;

// ===== STIM STRUCTURES =====
struct StimBlock {{
  uint8_t pin;
  uint32_t period_us;   // 0 = hold the pin LOW for this block
  uint32_t pw_us;       // >= period_us = hold the pin HIGH for the whole block
  uint32_t dur_ms;
{zone['field']}}};
struct StimChainRef {{
  StimBlock* blocks;
  int len;
  int loop_to;   // index to jump back to at the end, or -1 to stop
}};

// Every pin the paradigm can drive, plus the always-safe pins. Driven LOW as
// the very first thing in setup() so nothing fires before the record command.
const uint8_t STIM_PINS[] = {{{pin_list}}};
const int N_STIM_PINS = {n_pins};
{gate['block']}{zone['block']}
{chain_defs}

{chain_table}
const int NUM_CHAINS = {n};

struct ChainState {{
  int idx;
  uint32_t blk_start_ms;
  uint32_t period_anchor_us;  // nominal time of the last rising edge
  uint32_t rise_us;           // actual time of the last rising edge
  bool pin_high;
  bool fresh;      // just entered this block -- fire the first pulse immediately
  bool done;
}};
ChainState CS[{state_arr}];
bool STIM_ACTIVE = false;

// ===== CAMERA HELPERS =====
int readPins() {{
  while (!Serial.available()) {{}}
  int np = (int)(unsigned int)Serial.parseFloat();
  for (int i = 0; i < np; i++) {{
    while (!Serial.available()) {{}}
    int p = (int)(unsigned int)Serial.parseFloat();
    CAM_PINS[i] = p;
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
  }}
  return np;
}}

float readFPS() {{
  while (!Serial.available()) {{}}
  float f = Serial.parseFloat();
  return (f < 0) ? 0 : f;
}}

void camsLow() {{
  noInterrupts();
  for (int i = 0; i < N_CAMS; i++) digitalWrite(CAM_PINS[i], LOW);
  interrupts();
}}

void camsHigh() {{
  noInterrupts();
  for (int i = 0; i < N_CAMS; i++) digitalWrite(CAM_PINS[i], HIGH);
  interrupts();
}}

// Handshake ack: `RDY <n_cams> <fps> <sketch id>`. The host blocks on this
// before letting the cameras roll, because a mis-parsed config otherwise looks
// identical to a good start and yields a recording with no triggers. Emitted
// from BOTH setup() and the loop() reconfigure branch, so it confirms either
// path. The id names the sketch build, so the host can tell which firmware the
// board actually runs instead of trusting a record of what was last uploaded.
const char SKETCH_ID[] = "{sketch_id}";
void announceReady() {{
  Serial.print(F("RDY "));
  Serial.print(N_CAMS);
  Serial.print(' ');
  Serial.print((long)FPS_OUT);
  Serial.print(' ');
{gate['ack']}
}}

// ===== STIM HELPERS =====
// pinMode first, then LOW: writing LOW to a pin still configured as INPUT only
// disables the pullup and leaves it floating -- which is what turns the laser on.
void allStimLow() {{
  for (int i = 0; i < N_STIM_PINS; i++) {{
    pinMode(STIM_PINS[i], OUTPUT);
    digitalWrite(STIM_PINS[i], LOW);
  }}
}}

void initStim() {{
  allStimLow();
  uint32_t nowMs = (uint32_t)millis();
  uint32_t nowUs = (uint32_t)micros();
  for (int c = 0; c < NUM_CHAINS; c++) {{
    CS[c].idx = 0;
    CS[c].blk_start_ms = nowMs;
    CS[c].period_anchor_us = nowUs;
    CS[c].rise_us = nowUs;
    CS[c].pin_high = false;
    CS[c].fresh = true;
    CS[c].done = false;
  }}
{zone['init']}  STIM_ACTIVE = true;
}}

void updateStim() {{
  if (!STIM_ACTIVE || NUM_CHAINS == 0) return;
  uint32_t nowMs = (uint32_t)millis();
  uint32_t nowUs = (uint32_t)micros();
{zone['clamp']}  for (int c = 0; c < NUM_CHAINS; c++) {{
    ChainState* cs = &CS[c];
    if (cs->done) continue;
    // Advance past every block whose duration has elapsed. The guard bounds a
    // zero-duration loop, which would otherwise spin here forever.
    int guard = 0;
    while (!cs->done && guard++ < 64) {{
      StimBlock* blk = &STIM_CHAINS[c].blocks[cs->idx];
      if (nowMs - cs->blk_start_ms < blk->dur_ms) break;
{advance_low}      cs->pin_high = false;
      cs->blk_start_ms += blk->dur_ms;   // drift-free: no rounding per block
      cs->idx++;
      if (cs->idx >= STIM_CHAINS[c].len) {{
        if (STIM_CHAINS[c].loop_to >= 0) {{
          cs->idx = STIM_CHAINS[c].loop_to;
        }} else {{
          cs->done = true;
          break;
        }}
      }}
      cs->period_anchor_us = nowUs;
      cs->fresh = true;
    }}
    if (cs->done) continue;

    StimBlock* blk = &STIM_CHAINS[c].blocks[cs->idx];

    // 0 Hz or 0 pulse width: this block is an off-period.
    if (blk->period_us == 0 || blk->pw_us == 0) {{
      cs->fresh = false;
      continue;
    }}
{zone['update']}    // Pulse >= period is 100% duty -- hold the pin HIGH for the whole block
    // rather than treating it as an unrepresentable waveform.
    if (blk->pw_us >= blk->period_us) {{
      if (!cs->pin_high) {{
        digitalWrite(blk->pin, HIGH);
        cs->pin_high = true;
      }}
      cs->fresh = false;
      continue;
    }}
    // The pulse leads each period, so a block starts stimulating immediately.
    if (cs->fresh) {{
      digitalWrite(blk->pin, HIGH);
      cs->pin_high = true;
      cs->period_anchor_us = nowUs;
      cs->rise_us = nowUs;
      cs->fresh = false;
      continue;
    }}
    // The trigger busy-wait polls this function with gaps of tens of
    // microseconds (camsLow/camsHigh over every camera with interrupts off),
    // so each edge fires late by up to one gap. The two edges are timed from
    // different anchors so that lateness lands where it does no harm:
    //  - the FALLING edge is timed from the ACTUAL rising edge (rise_us), so a
    //    late rising poll never shortens the pulse. A pulse is only ever
    //    longer than pw_us, never shorter, and the off-time absorbs the gap;
    //    timing it from the nominal edge instead would cut a 100 us laser
    //    pulse by the whole poll gap.
    //  - the RISING edge is timed from a nominal anchor (period_anchor_us)
    //    that advances by period_us per pulse instead of to nowUs, so the gaps
    //    do not accumulate across the train and every pulse starts
    //    phase-locked to the block start.
    // A rising poll so late that a whole further period has passed re-anchors
    // to nowUs: one late pulse is better than a burst of catch-up pulses.
    if (cs->pin_high) {{
      if (nowUs - cs->rise_us >= blk->pw_us) {{
        digitalWrite(blk->pin, LOW);
        cs->pin_high = false;
      }}
    }} else {{
      uint32_t elapsed = nowUs - cs->period_anchor_us;
      if (elapsed >= blk->period_us) {{
        digitalWrite(blk->pin, HIGH);
        cs->pin_high = true;
        cs->rise_us = nowUs;
        if (elapsed - blk->period_us >= blk->period_us) {{
          cs->period_anchor_us = nowUs;
        }} else {{
          cs->period_anchor_us += blk->period_us;
        }}
      }}
    }}
  }}
}}

// ===== SETUP =====
void setup() {{
  allStimLow();          // before Serial: setup() blocks on the handshake below
  Serial.begin(BAUDRATE);
{gate['boot']}  delay(500);
  N_CAMS = readPins();
  FPS_OUT = readFPS();
  FRAME_PERIOD = (FPS_OUT > 0) ? (unsigned long)(1e6f / FPS_OUT) : 0xFFFFFFFFUL;
  delay(500);
{gate['read']}  while (Serial.available()) Serial.parseFloat();
  announceReady();       // before FRAME_START so the ~1 ms print can't skew it
  FRAME_START = micros();
  if (NUM_CHAINS > 0 && FPS_OUT > 0) initStim();
}}

// ===== LOOP =====
void loop() {{
{zone['drain']}  if (Serial.available(){zone['guard']}) {{
    camsLow();
{gate['drop']}{zone['drop']}    allStimLow();
    STIM_ACTIVE = false;
    N_CAMS = readPins();
    FPS_OUT = readFPS();
    FRAME_PERIOD = (FPS_OUT > 0) ? (unsigned long)(1e6f / FPS_OUT) : 0xFFFFFFFFUL;
    delay(500);
{gate['read_loop']}    while (Serial.available()) Serial.parseFloat();
    announceReady();
    FRAME_START = micros();
    if (NUM_CHAINS > 0 && FPS_OUT > 0) initStim();
  }}
  if (FPS_OUT > 0) {{
    camsLow();
    while (micros() - FRAME_START < FRAME_PERIOD / 2) {{ updateStim(); }}
    camsHigh();
{gate['raise']}    while (micros() - FRAME_START < FRAME_PERIOD) {{ updateStim(); }}
    FRAME_START += FRAME_PERIOD;
  }}
}}
"""
    if shared:
        # Every rise updateStim() makes goes through raisePin(), so a shared
        # pin's last rise is known whichever chain made it, finished or not.
        raises = body.count("digitalWrite(blk->pin, HIGH);")
        if raises != 3:
            raise AssertionError(f"updateStim() raises a pin in {raises} "
                                 f"places, 3 expected")
        body = body.replace("digitalWrite(blk->pin, HIGH);",
                            "raisePin(blk->pin, c, nowUs);")
    # The id is a digest of the sketch with the id itself blanked, so it names
    # the build deterministically and two paradigms never share one.
    return body.replace(_SKETCH_ID_TOKEN, _digest_id(body))


#: Placeholder the sketch id replaces; never appears in an emitted sketch.
_SKETCH_ID_TOKEN = "@SKETCH_ID@"
_SKETCH_ID_RE = re.compile(r'const char SKETCH_ID\[\] = "([0-9a-f]{8})";')


def _digest_id(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def sketch_id(ino_content: str) -> str | None:
    """The 8-hex identity a sketch prints in its RDY ack, or None for a sketch
    without one (firmware predating the identity line).

    This is what TeensyController.board_id is compared against: equal ids mean
    the board runs exactly this source.
    """
    m = _SKETCH_ID_RE.search(ino_content)
    return m.group(1) if m else None


_GATE_PINS_RE = re.compile(r"const uint8_t GATE_PINS\[\] = \{([0-9, ]+)\};")


def sketch_gate_pins(ino_content: str) -> list[int]:
    """The gate pins a sketch drives, or [] for a sketch without a gate.

    The simulated board reads a flashed sketch with this, so its RDY line
    carries the gate field exactly when the sketch's would.
    """
    m = _GATE_PINS_RE.search(ino_content or "")
    return [int(p) for p in m.group(1).split(",")] if m else []


_ZONE_WATCHDOG_RE = re.compile(r"const uint32_t ZONE_WATCHDOG_MS = (\d+)UL;")


_N_ZONES_RE = re.compile(r"const uint8_t N_ZONES = (\d+);")


def sketch_zone_count(ino_content: str) -> int:
    """How many zones a sketch keeps bits for (zones A onward), 0 for a
    sketch without zone blocks."""
    m = _N_ZONES_RE.search(ino_content or "")
    return int(m.group(1)) if m else 0


def sketch_has_zone(ino_content: str) -> bool:
    """True when a sketch reads zone bytes, that is, it has a zone block.

    RULE: the host sends a zone byte only to a board whose last ack named such
    a sketch. REASON: any other sketch takes the byte as the start of a
    command, and its readPins() then waits for a frame rate that never comes,
    so the board stops triggering in the middle of the recording.
    """
    return bool(_ZONE_WATCHDOG_RE.search(ino_content or ""))


def recording_only_sketch(safe_pins, trigger_pins=(), gate_pins=(),
                          max_pin: int = MEGA_MAX_DIGITAL_PIN) -> str:
    """The sketch with NO stimulation: camera triggers plus the safe-pin guard.

    This is the state the board should be in unless a paradigm was deliberately
    Applied. Flashing it is the only way to be *sure* the board carries no stim:
    the paradigm lives in flash memory, so it survives closing the GUI, power
    cycles and USB unplugs, and there is no way to read it back over serial.

    gate_pins and max_pin are the profile's, as for compile_ino(): every
    sketch a profile flashes carries its gate, so a recording without a
    paradigm gates too.
    """
    return compile_ino([], [], safe_pins, trigger_pins, max_pin,
                       gate_pins=gate_pins)


def sketch_sha(ino_content: str) -> str:
    """Stable identity for a sketch, so we can tell what the board last took."""
    import hashlib
    return hashlib.sha256(ino_content.encode("utf-8")).hexdigest()


#: Seconds allowed for `arduino-cli compile` and `arduino-cli upload`.
COMPILE_TIMEOUT_S = 120.0
UPLOAD_TIMEOUT_S = 60.0
#: After an upload timeout, how long to wait for the flashing tool (a
#: grandchild of arduino-cli) to exit before giving up on it.
FLASH_GRACE_S = 90.0
#: Process names of the tools that write a board's flash for arduino-cli, per
#: core: avrdude (AVR: Mega, Uno, Nano, Leonardo), bossac (SAM and SAMD: Due,
#: Zero, the Nano 33 boards), esptool (ESP32, ESP8266), picotool (RP2040),
#: teensy_post_compile and teensy_reboot (Teensy), dfu-util and
#: STM32_Programmer_CLI (STM32, Uno R4) and openocd. Matched case-blind as
#: a part of the process name, so "esptool.exe" and "python esptool" both
#: count. RULE: every name here is waited for after a timeout and never
#: killed at quit. REASON: a flash stopped mid-write leaves the board without
#: its stimulation-pin boot guard.
FLASH_TOOL_NAMES = ("avrdude", "bossac", "esptool", "picotool",
                    "teensy_post_compile", "teensy_reboot", "teensy_loader_cli",
                    "dfu-util", "stm32_programmer_cli", "openocd")

#: Port name that selects the simulated board (gui_app.backends.sim_board).
SIM_PORT = "sim"


def is_sim_port(port) -> bool:
    """True when `port` names the simulated board rather than a serial device."""
    return str(port).strip().lower() == SIM_PORT


def _run_cli(cmd: list[str], timeout: float) -> tuple[int, str, str]:
    """Run one arduino-cli command to completion. Returns (returncode, out, err).

    Launched with the quiet STARTUPINFO so no console flashes over the GUI,
    and with stdin closed so the tool can never sit waiting on a prompt.
    Raises subprocess.TimeoutExpired with ``.process`` set to the still-live
    Popen so the caller decides what to do with its children.
    """
    from gui_app.ffmpeg_cmd import quiet_popen_kwargs
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, **quiet_popen_kwargs())
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as e:
        e.process = proc
        raise
    return proc.returncode, out or "", err or ""


def flash_tool_of(process_name: str) -> str | None:
    """The FLASH_TOOL_NAMES entry a process name holds, or None."""
    name = (process_name or "").lower()
    return next((n for n in FLASH_TOOL_NAMES if n in name), None)


def _flash_children(pid: int) -> list:
    """Live descendants of `pid` that are the flashing tool, or [] when psutil
    is unavailable or the process is already gone."""
    try:
        import psutil
    except ImportError:
        return []
    try:
        kids = psutil.Process(pid).children(recursive=True)
    except Exception:
        return []
    out = []
    for k in kids:
        try:
            if flash_tool_of(k.name()):
                out.append(k)
        except Exception:
            continue
    return out


def _wait_for_flash_children(children, grace_s: float) -> list:
    """Block until every child exits or grace_s passes. Returns the children
    still running.

    The flashing tool is waited for, never killed: interrupting it
    mid-write leaves the board with a half-programmed flash and therefore no
    allStimLow() boot guard, so the stimulation pins float on the next
    power-up.
    """
    import time
    deadline = time.monotonic() + grace_s
    still = []
    for ch in children:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            ch.wait(timeout=remaining)
        except Exception:
            try:
                if ch.is_running():
                    still.append(ch)
            except Exception:
                pass
    return still


def _settle_timed_out_upload(proc, grace_s: float) -> str:
    """After `arduino-cli upload` overran its budget: let the flashing tool
    finish, then stop arduino-cli, and say what the operator may safely do
    next."""
    kids = _flash_children(proc.pid)

    def tools(procs):
        names = set()
        for k in procs:
            try:
                names.add(flash_tool_of(k.name()) or "the flashing tool")
            except Exception:
                names.add("the flashing tool")
        return ", ".join(sorted(names)) or "the flashing tool"
    found = tools(kids)
    still = _wait_for_flash_children(kids, grace_s)
    try:
        proc.kill()
        proc.communicate(timeout=5)
    except Exception:
        pass
    if still:
        return (f"{tools(still)} is STILL RUNNING {grace_s:.0f} s after the "
                f"upload timed out. Do NOT power-cycle the board while it runs: "
                f"interrupting a write leaves a half-programmed flash with no "
                f"stimulation-pin boot guard. Wait for it to exit (Task "
                f"Manager), then "
                f"power-cycle the board and Apply again.")
    if kids:
        return (f"{found} finished after the upload timed out, so "
                f"no write was interrupted, but the board's firmware — including "
                f"the stimulation-pin boot guard — is unverified. Power-cycle "
                f"the board "
                f"and Apply again.")
    return ("No flashing tool was found running. The board's firmware may have "
            "been partially written and is in an unknown state; wait 30 s in "
            "case a write is still in progress, then power-cycle the board and "
            "Apply again.")


class UploadResult(tuple):
    """``(ok, message)`` from upload(), plus whether the board may have been
    written.

    Unpacks as the two-tuple every caller takes. ``touched_board`` is False
    only for a failure that came before anything could write the board's
    flash: no arduino-cli, a compile error, a compile timeout. Any later
    failure may have left the flash half-written, so what the board carries
    is unknown and must not be trusted from a record of an earlier flash.
    """

    def __new__(cls, ok: bool, message: str, touched_board: bool):
        result = super().__new__(cls, (bool(ok), str(message)))
        result.touched_board = bool(touched_board)
        return result


def _core_of(fqbn: str) -> str:
    """The ``vendor:arch`` core an arduino-cli board name belongs to, which is
    what ``arduino-cli core install`` takes."""
    return ":".join(str(fqbn).split(":")[:2])


def upload(ino_content: str, port: str, *, fqbn: str = FQBN,
           compile_timeout_s: float = COMPILE_TIMEOUT_S,
           upload_timeout_s: float = UPLOAD_TIMEOUT_S,
           flash_grace_s: float = FLASH_GRACE_S) -> UploadResult:
    """Compile the .ino for the board ``fqbn`` names and upload it to ``port``.

    ``fqbn`` is the profile's board_fqbn; both arduino-cli commands and the
    failure messages name it. Returns an UploadResult: ``ok, message =
    upload(...)`` as before, with ``.touched_board`` saying whether a failure
    may have written the board.

    With port ``"sim"`` nothing is compiled or flashed: the sketch is handed to
    the simulated board when that module is present and reported as accepted
    otherwise, so the GUI's Apply path runs end to end with no hardware.
    """
    ok, message, stage = _upload(ino_content, port, fqbn=fqbn,
                                 compile_timeout_s=compile_timeout_s,
                                 upload_timeout_s=upload_timeout_s,
                                 flash_grace_s=flash_grace_s)
    return UploadResult(ok, message, touched_board=ok or stage == "upload")


def _upload(ino_content: str, port: str, *, fqbn: str,
            compile_timeout_s: float, upload_timeout_s: float,
            flash_grace_s: float) -> tuple[bool, str, str]:
    """upload()'s work. Returns (ok, message, stage the failure happened in)."""
    if is_sim_port(port):
        try:
            from gui_app.backends import sim_board
        except ImportError:
            sim_board = None
        accept = getattr(sim_board, "accept_upload", None)
        if accept is not None:
            accept(ino_content)
        return True, "Simulated board: sketch accepted, nothing flashed.", "upload"

    # Resolve at call time, not import time: the tool may be installed while the
    # GUI is open, and a missing tool should read as "install this" rather than
    # as a generic upload failure.
    cli = find_arduino_cli()
    if cli is None:
        return False, arduino_cli_help(), "compile"

    tmp = Path(tempfile.mkdtemp())
    sketch_dir = tmp / "panopticon_stim"
    sketch_dir.mkdir()
    (sketch_dir / "panopticon_stim.ino").write_text(ino_content, encoding="utf-8")
    stage = "compile"
    try:
        rc, out, err = _run_cli(
            [str(cli), "compile", "--fqbn", fqbn, str(sketch_dir)], compile_timeout_s)
        if rc != 0:
            return False, (
                f"Compile failed (arduino-cli exit {rc}).\n\n"
                f"This is a problem with the generated sketch or the toolchain, "
                f"not with the board — nothing was flashed, so the board still "
                f"runs whatever it ran before.\n\n"
                f"If the error mentions a missing core, install the one for "
                f"the profile's board_fqbn ({fqbn}):\n"
                f"    arduino-cli core install {_core_of(fqbn)}\n\n"
                f"{err}\n{out}"), stage
        stage = "upload"
        rc, out, err = _run_cli(
            [str(cli), "upload", "--fqbn", fqbn, "--port", port, str(sketch_dir)],
            upload_timeout_s)
        if rc != 0:
            return False, (
                f"Upload failed on {port} (arduino-cli exit {rc}).\n\n"
                f"The sketch compiled, so this is the link to the board. Common "
                f"causes: the port is held by something else (Arduino Serial "
                f"Monitor, another Panopticon instance), the wrong port is set "
                f"in the profile, or the board is not the profile's "
                f"board_fqbn, {fqbn}.\n\n"
                f"WARNING: an upload that failed part-way leaves the board's "
                f"firmware in an UNKNOWN state, which means the stimulation "
                f"pins' state is also unknown. Power-cycle the board before relying "
                f"on it.\n\n"
                f"{err}\n{out}"), stage
        return (True, "Upload successful — Arduino will restart and wait for "
                      "record command.", stage)
    except subprocess.TimeoutExpired as e:
        proc = getattr(e, "process", None)
        if stage == "compile":
            # Nothing has touched the board; the compiler is safe to stop.
            if proc is not None:
                try:
                    proc.kill()
                    proc.communicate(timeout=5)
                except Exception:
                    pass
            return False, (f"Timed out after {e.timeout:.0f} s during compile. "
                           f"Nothing was flashed; the board still runs whatever "
                           f"it ran before."), stage
        advice = (_settle_timed_out_upload(proc, flash_grace_s) if proc is not None
                  else "Power-cycle the board and Apply again.")
        return False, (f"Timed out after {e.timeout:.0f} s during upload on "
                       f"{port}.\n\n{advice}"), stage
    except Exception as e:
        return False, (f"{type(e).__name__}: {e}\n\n"
                       f"arduino-cli used: {cli}"), stage
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
