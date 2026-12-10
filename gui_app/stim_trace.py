"""Map a recording's frames onto the stimulus paradigm that ran alongside them.

One Arduino drives both the camera triggers and the stimulus, and the sketch sets
``FRAME_START`` and calls ``initStim()`` microseconds apart — so stim t=0 *is*
trigger t=0, with no host clock involved. That makes the mapping exact:

    t = (unwrapped_blockid - 1) / fps

Exact also requires modelling the block lengths the board executes, not the
ones the operator typed: step lengths come from ``duration_ms`` (see
``_step_seconds``), which is the integer the sketch counts in.

Block IDs, not frame indices: cameras drop frames independently over GigE, so
frame *i* is not trigger *i*. ``blockids.npy`` records each frame's trigger
ordinal, and 16-bit IDs wrap every 65535 triggers (~11 min at 100 fps), which
``alignment._unwrap_blockids`` undoes.

Each row is one trigger. ``frame`` is the frame number in the reference
camera's video (the lowest-numbered camera that takes part in the alignment),
and a ``frame_<cam>`` column per camera gives that camera's own frame number,
blank where it has no frame for the trigger. When the cameras agree, as
kick-out and a completed alignment make them, every ``frame_<cam>`` equals
``frame``. When they disagree the rows cover every trigger any of them
recorded, the trace is still right for each camera through its own column,
and ``TraceResult.disagreement`` says so. A camera left out of the alignment
(retired, or excluded by the caller) gets its column for those rows only.
Anything that rewrites ``blockids.npy`` must rewrite this file too
(``2_align.py --replace`` does, and ``trace_mismatch`` finds a trace an
interrupted rewrite left stale).

IMPORTANT — this is derived, not observed. It says what the paradigm *should*
have delivered given the firmware that was uploaded. It cannot know whether the
laser was keyed on, the interlock was in, or the beam was blocked. For a real
witness, put the laser's sync LED in a camera's field of view (and note that at
100 fps with a ~2 ms exposure you resolve block envelopes, not individual
pulses).
"""
import csv
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from gui_app import recording_meta
from gui_app.alignment import _unwrap_blockids, camera_dirs
from gui_app.stim_compiler import block_timing, drive_mode

TRACE_NAME = "stim_trace.csv"
PARADIGM_NAME = "stim_paradigm.json"
#: The closed loop's record of a recording (gui_app/closed_loop.py); its
#: ``events`` give the zone state that zone steps followed.
CLOSED_LOOP_NAME = "closed_loop.json"


def _step_seconds(step: dict) -> float:
    """One step's length, in the rounding the board itself uses.

    RULE: read ``duration_ms`` where the provenance carries it and fall back to
    ``duration_s`` only for older records. REASON: the sketch counts whole
    milliseconds (``blk_start_ms += dur_ms``), so a duration off the
    millisecond grid puts a block boundary up to half a millisecond away from
    the board's — and a looping chain accumulates that difference every cycle,
    so the trace labels frames with the wrong block from the first boundary
    onward while claiming the mapping is exact.
    """
    ms = step.get("duration_ms")
    if ms is None:
        return float(step["duration_s"])
    return float(ms) / 1000.0


def _chain_totals(steps: list[dict], loop_to):
    total = sum(_step_seconds(s) for s in steps)
    head = sum(_step_seconds(s) for s in steps[:loop_to]) if loop_to is not None else 0.0
    return total, head


def locate(steps: list[dict], loop_to, t: float):
    """Which step of a chain is running at time t, and how far into it.

    Returns (step_index, t_into_step), or (None, None) once a non-looping chain
    has finished. Mirrors the sketch: a looping chain replays steps[loop_to:]
    forever, while the steps before loop_to run once as a lead-in.
    """
    if not steps or t < 0:
        return None, None
    total, head = _chain_totals(steps, loop_to)
    if loop_to is None:
        if t >= total:
            return None, None
        tt = t
    else:
        cycle = total - head
        if cycle <= 0:
            return None, None
        tt = t if t < head else head + (t - head) % cycle
    acc = 0.0
    for i, s in enumerate(steps):
        d = _step_seconds(s)
        if tt < acc + d:
            return i, tt - acc
        acc += d
    return None, None


def ttl_level(step: dict, t_into_step: float) -> int:
    """Modelled pin level at an instant inside a step.

    Matches the firmware: stim_compiler.drive_mode() says whether the pin is
    held LOW, held HIGH (a pulse width at or above the period) or pulsed, and
    a train's pulse *leads* each period. Sampled at the trigger instant; the
    exposure spans ~2 ms after it, so treat this as indicative for a pulse
    train, exact for on/off blocks.

    RULE: classify with drive_mode() and sample on block_timing()'s integer
    microseconds. REASON: those integers are what updateStim() compares. A
    float test disagrees with the board where the pulse width rounds onto the
    period: at 7 Hz with a 142.857 ms pulse the board holds the pin HIGH,
    and a float test puts a LOW phase at the end of every period.
    """
    freq = float(step["freq_hz"])
    pw_ms = float(step["pulse_width_ms"])
    kind, _duty = drive_mode(freq, pw_ms)
    if kind == "low":
        return 0
    if kind != "train":
        return 1
    period_us, pw_us, _ = block_timing({"freq": freq, "pw": pw_ms, "dur": 0})
    return 1 if int(round(t_into_step * 1e6)) % period_us < pw_us else 0


def is_zone_step(step: dict) -> bool:
    """Whether a step pulses only while a mouse is in its zone (closed
    loop); describe() marks such a step with ``zone``, the zone's name."""
    return bool(step.get("zone"))


def zone_names(chains: list) -> list:
    """The zones a paradigm's steps follow, in name order."""
    return sorted({str(s["zone"]) for c in chains for s in c["steps"]
                   if is_zone_step(s)})


class ZoneModel:
    """One zone's state on the board, and the pulses a step in that zone
    fired, from ``closed_loop.json``'s events.

    Each event is a dict with ``zone`` (its name), ``blockid`` (the first
    trigger the change applied to) and ``in``; only the events of ``zone``
    are read. Before the first the zone is off, as the sketch starts it. Times are integer microseconds of paradigm time,
    ``(blockid - 1) / fps``, the clock the rest of the trace uses.

    RULE: a zone step's pulses follow the sketch's updateStim(), not a
    restart at every entry. REASON: the sketch keeps its period anchor at the
    last nominal rise (or the block's start) while the zone is out, so a
    mouse entering fires at once only when a full period has passed since
    then, and otherwise at the next rise of the old phase. A pulse running
    when the zone turns off finishes, and the block's end cuts one short.
    """

    def __init__(self, events, fps: float, zone: str):
        evs = sorted(((int(e["blockid"]), bool(e["in"]), k)
                      for k, e in enumerate(events or ())
                      if e.get("zone") == zone),
                     key=lambda e: e[0])
        self.intervals: list = []
        #: Per interval, its entry's place in the order the zones were
        #: entered: the position of its 'in' event in ``events``. The
        #: window logs each event as it sends the byte, so the order of the
        #: 'in' events is the order the board saw the zones entered.
        self.entries: list = []
        on = None
        for bid, z, k in evs:
            t = int(round((bid - 1) / fps * 1e6))
            if z and on is None:
                on, entry = t, k
            elif not z and on is not None:
                if t > on:
                    self.intervals.append((on, t))
                    self.entries.append(entry)
                on = None
        if on is not None:
            self.intervals.append((on, float("inf")))
            self.entries.append(entry)
        # RULE: every table searched once per frame is a numpy array, built
        # once. REASON: np.searchsorted converts a list to an array on every
        # call, which makes the trace quadratic in a recording's length and
        # holds a long closed-loop recording's finalize for minutes.
        self._starts = np.asarray([a for a, _b in self.intervals])
        self._rises: dict = {}
        self._rise_arrays: dict = {}

    def _interval(self, t_us) -> int | None:
        k = int(np.searchsorted(self._starts, t_us, side="right")) - 1
        return k if k >= 0 and t_us < self.intervals[k][1] else None

    def in_zone(self, t_us: int) -> bool:
        return self._interval(t_us) is not None

    def entry(self, t_us) -> int | None:
        """The entry the zone is in at ``t_us`` (its place in the order the
        zones were entered, larger for later), or None while it is out."""
        k = self._interval(t_us)
        return None if k is None else self.entries[k]

    def rises(self, key, start_us: int, end_us: int, period_us: int) -> list:
        """The rising edges a zone train fired between its block's start
        and end. Cached under ``key``, one per run of the block."""
        got = self._rises.get(key)
        if got is not None:
            return got
        anchor, out = start_us, []
        for a, b in self.intervals:
            a, b = max(a, start_us), min(b, end_us)
            if a >= b:
                continue
            first = (a if a == start_us or a - anchor >= period_us
                     else anchor + period_us)
            r, before = first, len(out)
            while r < b:
                out.append(r)
                r += period_us
            if len(out) > before:
                anchor = out[-1]
        self._rises[key] = out
        self._rise_arrays[key] = np.asarray(out)
        return out

    def level(self, key, step: dict, start_us: int, t_us: int) -> int:
        """The pin level a zone step drove at ``t_us``."""
        freq, pw_ms = float(step["freq_hz"]), float(step["pulse_width_ms"])
        kind, _duty = drive_mode(freq, pw_ms)
        if kind == "low":
            return 0
        if kind != "train":
            return int(self.in_zone(t_us))   # a level, dropped at once
        period_us, pw_us, _ = block_timing({"freq": freq, "pw": pw_ms,
                                            "dur": 0})
        end_us = start_us + int(round(_step_seconds(step) * 1e6))
        rises = self.rises(key, start_us, end_us, period_us)
        k = int(np.searchsorted(self._rise_arrays[key], t_us,
                                side="right")) - 1
        return int(k >= 0 and t_us - rises[k] < pw_us and t_us < end_us)


def shared_pins(chains: list) -> set:
    """Pins that steps of more than one chain drive. Only zone steps can
    share one (stim_compiler.pin_conflicts())."""
    owners: dict = {}
    for i, ch in enumerate(chains):
        for s in ch["steps"]:
            owners.setdefault(int(s["pin"]), set()).add(i)
    return {p for p, o in owners.items() if len(o) > 1}


def pin_owners(chains: list, steps_now: list, in_zone: dict,
               entered: dict) -> dict:
    """The chain that drives each shared pin now, as the sketch decides it.

    ``steps_now`` holds each chain's running step (None once it finished),
    ``in_zone`` each zone's state, and ``entered`` each zone's place in the
    order the zones were entered (larger for later, None unknown). A pin
    goes to the chain whose running step on it follows the zone entered
    last of those that hold an animal. Every other zone step on the pin
    yields it, as if its zone were out. A pin no such step holds is absent.
    """
    shared = shared_pins(chains)
    best: dict = {}
    for i, s in enumerate(steps_now):
        if s is None or not is_zone_step(s) or not step_active(s):
            continue
        p, z = int(s["pin"]), str(s["zone"])
        if p not in shared or not in_zone.get(z):
            continue
        k = entered.get(z)
        k = -1 if k is None else k
        if p not in best or k > best[p][1]:
            best[p] = (i, k)
    return {p: i for p, (i, _k) in best.items()}


#: How far SharedPinModel puts a step's boundaries before the same instant on
#: the trigger clock, in µs. It orders ties only: the board's block clock
#: (millis()) runs up to 1 ms ahead of its trigger clock.
_MS_LEAD = 0.5

#: The table of a chain that never drives the pin.
_NONE = np.empty(0)


def _step_us(step: dict) -> int:
    return int(round(_step_seconds(step) * 1e6))


def _step_starts_us(chain: dict, end_us: int) -> list:
    """The start of every step a chain runs from 0 to ``end_us``, and the
    end of a chain that does not loop."""
    steps, loop_to = chain["steps"], chain.get("loops_back_to_step")
    if not steps:
        return []
    if loop_to is not None and sum(_step_us(s) for s in steps[loop_to:]) <= 0:
        return [0]
    out, acc, i = [], 0, 0
    while acc <= end_us:
        out.append(acc)
        acc += _step_us(steps[i])
        i += 1
        if i >= len(steps):
            if loop_to is None:
                out.append(acc)
                break
            i = loop_to
    return out


class SharedPinModel:
    """The pulses the sketch fires on a pin that zone steps of several
    chains share, from the zones' models (ZoneModel).

    RULE: the pin goes to one chain at a time (pin_owners()), and a chain
    taking it over raises it only once no other chain's pulse is in flight
    and the pin's last rise, when another chain made it, is a full period
    of the taking step old.
    Waiting, it holds its anchor as a step whose zone is out does, so its
    pulses then follow its own phase. REASON: that is the sketch's
    updateStim() on a shared pin, so the trace shows the pin the board
    drove, never two trains interleaved.

    Like ZoneModel, the model is exact on the zone events it is given.
    Those carry the host's clock, a trigger or two from when the board
    read the bytes, and a hand-over happens only at a zone event.

    RULE: a step's start and end sit ``_MS_LEAD`` µs before the same
    instant on the trigger clock, and a rise due at the same instant as a
    boundary on its own clock comes first. REASON: the board counts block
    lengths in millis() from the paradigm's start, so its block boundaries
    fall up to 1 ms early. It reads zone bytes on the trigger clock. A
    train keeps the clock of whatever set its phase, a block's start or a
    zone event, and its rises fall a poll or two early on it. So at a block's
    end a train phased by a block start fires a last runt pulse, and one
    phased by a zone event does not. The lead only orders ties: the board's
    true lead is unknown, up to 1 ms.
    """

    def __init__(self, chains: list, pin: int, models: dict, end_us: int):
        self.pin = int(pin)
        mine = [i for i, ch in enumerate(chains)
                if any(int(s["pin"]) == self.pin for s in ch["steps"])]
        zones = {str(s["zone"]) for i in mine for s in chains[i]["steps"]
                 if int(s["pin"]) == self.pin and is_zone_step(s)}
        lead = _MS_LEAD
        points = {0}
        for z in zones:
            for a, b in models[z].intervals:
                points.add(a)
                if b != float("inf"):
                    points.add(b)
        for i in mine:
            points.update(s - lead for s in _step_starts_us(chains[i], end_us))
        points = sorted(p for p in points if p <= end_us)
        # The segments between change points, each with the chain that owns
        # the pin there, decided at its midpoint, clear of every boundary.
        segs: list = []
        for k, a in enumerate(points):
            b = points[k + 1] if k + 1 < len(points) else end_us + 1
            if b <= a:
                continue
            mid = (a + b) / 2.0
            now, starts = [], {}
            for i, ch in enumerate(chains):
                # A step's boundaries sit `lead` early, so its own clock
                # reads `lead` later.
                idx, into = locate(ch["steps"], ch.get("loops_back_to_step"),
                                   (mid + lead) / 1e6)
                now.append(None if idx is None else ch["steps"][idx])
                if idx is not None:
                    starts[i] = (idx,
                                 int(round(mid + lead - into * 1e6)) - lead)
            owner = pin_owners(
                chains, now,
                {z: models[z].in_zone(mid) for z in zones},
                {z: models[z].entry(mid) for z in zones}).get(self.pin)
            if owner is None:
                continue
            run = (owner,) + starts[owner]
            if segs and segs[-1][1] == a and segs[-1][2] == run:
                segs[-1] = (segs[-1][0], b, run)
            else:
                segs.append((a, b, run))
        self.owned: dict = {i: [] for i in mine}
        self.pulses: dict = {i: [] for i in mine}
        # The pin's last rise and the chain that made it, None before any:
        # the sketch keeps them per shared pin (raisePin()), whichever chain
        # raised it and wherever that chain has gone since.
        last = None
        busy = 0                             # the end of the pin's last pulse
        anchors: dict = {}
        for a, b, (i, idx, start) in segs:
            self.owned[i].append((a, b))
            step = chains[i]["steps"][idx]
            kind, _duty = drive_mode(step["freq_hz"], step["pulse_width_ms"])
            period_us, pw_us, _ = block_timing({
                "freq": step["freq_hz"], "pw": step["pulse_width_ms"],
                "dur": 0})
            end = start + _step_us(step)
            b = min(b, end)
            w = max(a, busy)
            if last is not None and last[1] != i:
                w = max(w, last[0] + period_us)
            if w >= b:
                continue
            if kind != "train":
                # Held HIGH from the take-over until the pin is given up.
                self.pulses[i].append((w, b))
                last, busy = (w, i), b
                continue
            key = (i, idx, start)
            anchor = anchors.get(key, start)
            first = (a if a == start and w == a
                     else max(w, anchor + period_us))
            r = first
            # A rise due at the instant the pin changes hands, or the block
            # ends, on the rise's own clock comes first: the sketch anchors a
            # train at its last poll before the instant that set its phase,
            # so its rises fall a poll early on that clock.
            while r <= b and r <= end:
                self.pulses[i].append((r, min(r + pw_us, end)))
                anchors[key] = r
                last = (r, i)
                busy = max(busy, min(r + pw_us, end))
                r += period_us
        # Arrays built once, as ZoneModel's: searchsorted would convert a
        # list on every frame.
        self._own_starts = {i: np.asarray([s[0] for s in v])
                            for i, v in self.owned.items()}
        self._rise_at = {i: np.asarray([p[0] for p in v])
                         for i, v in self.pulses.items()}

    def owns(self, i: int, t_us) -> bool:
        """Whether chain ``i`` holds the pin at ``t_us``."""
        spans = self.owned.get(i, [])
        k = int(np.searchsorted(self._own_starts.get(i, _NONE), t_us,
                                side="right")) - 1
        return k >= 0 and t_us < spans[k][1]

    def level(self, i: int, t_us) -> int:
        """The level chain ``i`` drove the pin to at ``t_us``."""
        pulses = self.pulses.get(i, [])
        k = int(np.searchsorted(self._rise_at.get(i, _NONE), t_us,
                                side="right")) - 1
        return int(k >= 0 and t_us < pulses[k][1])


def step_active(step: dict) -> bool:
    """Whether a step drives its pin at all.

    Decided by stim_compiler.drive_mode() from the numbers the firmware uses,
    never from the human-readable ``mode`` label: the label is display text
    that can be reworded, and a trace that keyed on it would flip every
    off-period frame to active without a test noticing. A pulse width or
    period that rounds to 0 us holds the pin LOW on the board, so it is not
    active here either.
    """
    return drive_mode(step["freq_hz"], step["pulse_width_ms"])[0] != "low"


def chain_progress(chains: list[dict], t: float) -> list[dict]:
    """Where each chain stands at time ``t``, the way build_rows labels it.

    One dict per chain: ``step`` (the step index, or None once a chain that
    does not loop has finished), ``into_s`` and ``left_s`` (seconds into the
    step and left in it, None with no step) and ``active`` (whether the step
    drives its pin, step_active()).

    RULE: a live display passes ``t = (unwrapped_blockid - 1) / fps``, the
    trigger ordinal build_rows uses, never a wall clock or a frame index.
    REASON: the display then names the step stim_trace.csv will give the
    same trigger, and a host clock or a frame count drifts off it with every
    dropped frame and every millisecond of scheduling delay.
    """
    out = []
    for ch in chains:
        steps = ch["steps"]
        idx, into = locate(steps, ch.get("loops_back_to_step"), t)
        if idx is None:
            out.append({"step": None, "into_s": None, "left_s": None,
                        "active": False})
            continue
        step = steps[idx]
        out.append({"step": idx, "into_s": into,
                    "left_s": max(0.0, _step_seconds(step) - into),
                    "active": step_active(step),
                    "zone": step.get("zone")})
    return out


def resolve_chains(paradigm: dict) -> list[dict]:
    """The chains a paradigm describes, rebuilt from its node graph when present.

    ``stim_paradigm.json`` stores both the graph (``blocks``/``edges``) and
    the pre-resolved ``chains`` the editor derived from it at record time.
    The graph is the editable half, so regenerating a trace after editing the
    file must compile the graph again; the stored ``chains`` are used only for
    a file that has no graph.
    """
    blocks, edges = paradigm.get("blocks"), paradigm.get("edges")
    if isinstance(blocks, list) and isinstance(edges, list):
        from gui_app.stim_compiler import describe
        return describe(blocks, edges)
    return list(paradigm.get("chains", []))


def build_rows(paradigm: dict, blockids: np.ndarray, fps: float,
               frames=None, camera_frames: dict | None = None,
               zone_events=None):
    """Return (fieldnames, rows): one row per block ID in ``blockids``.

    ``frames`` gives each row's ``frame`` value, -1 for a trigger the
    reference camera did not record (written blank); by default row k is
    frame k. ``camera_frames`` maps camera name -> per-row frame numbers in
    that camera's video (-1 where it has none), written as ``frame_<name>``
    columns after all the others, so the columns a reader already indexes do
    not move.

    A paradigm with zone steps adds a ``zone_<name>_in`` column per zone,
    before the frame columns, from ``zone_events`` (closed_loop.json, read
    by ZoneModel). A zone step is active only while its zone is in, and its
    pin follows the pulses the sketch fires (ZoneModel). On a pin that zone
    steps of several chains share, a zone step is active only while its
    chain holds the pin (SharedPinModel). A paradigm without zone steps has
    the columns it always had.
    """
    chains = resolve_chains(paradigm)
    pins = sorted({int(s["pin"]) for c in chains for s in c["steps"]})
    camera_frames = camera_frames or {}
    names = zone_names(chains)
    models = {n: ZoneModel(zone_events, fps, n) for n in names}

    fields = ["frame", "blockid", "t_s", "any_active"]
    for i, _c in enumerate(chains):
        fields += [f"chain{i}_step", f"chain{i}_active",
                   f"chain{i}_freq_hz", f"chain{i}_pw_ms"]
    fields += [f"pin{p}_ttl" for p in pins]
    fields += [f"zone_{n}_in" for n in names]
    fields += [f"frame_{nm}" for nm in camera_frames]

    b = _unwrap_blockids(np.asarray(blockids))
    end_us = int(round((int(b.max()) - 1) / fps * 1e6)) if b.size else 0
    shared = {p: SharedPinModel(chains, p, models, end_us)
              for p in shared_pins(chains)} if names else {}
    rows = []
    for k, bid in enumerate(b):
        t = (int(bid) - 1) / fps          # blockid is 1-based from trigger start
        frame = k if frames is None else int(frames[k])
        row = {"frame": frame if frame >= 0 else "", "blockid": int(bid),
               "t_s": round(t, 6)}
        levels = {p: 0 for p in pins}
        any_active = False
        t_us = int(round(t * 1e6))
        in_zone = {n: m.in_zone(t_us) for n, m in models.items()}
        for i, ch in enumerate(chains):
            idx, into = locate(ch["steps"], ch.get("loops_back_to_step"), t)
            if idx is None:
                row |= {f"chain{i}_step": "", f"chain{i}_active": 0,
                        f"chain{i}_freq_hz": "", f"chain{i}_pw_ms": ""}
                continue
            step = ch["steps"][idx]
            active = step_active(step)
            pin = int(step["pin"])
            if is_zone_step(step) and pin in shared:
                active = active and shared[pin].owns(i, t_us)
                level = shared[pin].level(i, t_us)
            elif is_zone_step(step):
                z = str(step["zone"])
                active = active and in_zone[z]
                start_us = t_us - int(round(into * 1e6))
                level = models[z].level((i, idx, start_us), step, start_us,
                                        t_us)
            else:
                level = ttl_level(step, into) if active else 0
            any_active |= active
            row |= {f"chain{i}_step": idx,
                    f"chain{i}_active": int(active),
                    f"chain{i}_freq_hz": step["freq_hz"],
                    f"chain{i}_pw_ms": step["pulse_width_ms"]}
            levels[pin] = max(levels[pin], level)
        row["any_active"] = int(any_active)
        row |= {f"pin{p}_ttl": levels[p] for p in pins}
        row |= {f"zone_{n}_in": int(v) for n, v in in_zone.items()}
        for nm, per_row in camera_frames.items():
            v = int(per_row[k])
            row[f"frame_{nm}"] = v if v >= 0 else ""
        rows.append(row)
    return fields, rows


@dataclass
class TraceResult:
    """What write_trace_result did.

    ``path`` is the written stim_trace.csv, or None when none was written and
    ``message`` says why. ``disagreement`` is set when the cameras that take
    part in the alignment do not hold the same block IDs (the videos are not
    trigger-aligned), or when none of them has frames (no camera numbers the
    rows). A caller must report it where the operator sees it.
    """
    path: Path | None
    message: str
    disagreement: str | None = None


def _frames_of(ids: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """Position of each of ``rows`` in the sorted ``ids``, -1 where absent."""
    pos = np.searchsorted(ids, rows)
    ok = pos < ids.size
    ok[ok] = ids[pos[ok]] == rows[ok]
    return np.where(ok, pos, -1)


def _camera_blockids(recording_dir: Path):
    """(camera -> unwrapped block IDs, camera -> why it has none).

    A camera whose blockids.npy is missing or unreadable (truncated, not 1-D,
    a non-positive or non-monotonic ID) is reported with the reason rather
    than raised. The caller treats it like a camera with no frames, which the
    disagreement names, and builds the trace from the others: one corrupt
    camera must not cost every other camera its trace.
    """
    arrays, missing = {}, {}
    for d in camera_dirs(recording_dir):
        f = d / "blockids.npy"
        if not f.exists():
            missing[d.name] = "no blockids.npy"
            continue
        try:
            b = np.load(f)
            if b.ndim != 1:
                raise ValueError(f"expected 1-D block IDs, got shape {b.shape}")
            arrays[d.name] = _unwrap_blockids(b)
        except (OSError, EOFError, ValueError) as e:
            missing[d.name] = f"unreadable blockids.npy ({e})"
    return arrays, missing


def write_trace_result(recording_dir: Path, fps: float,
                       exclude=()) -> TraceResult:
    """Write stim_trace.csv beside the videos and report how it went.

    Cameras in ``exclude`` and cameras with a RETIRED.json still get their
    ``frame_<cam>`` column, but they are not held to the others' block IDs,
    never serve as the reference and add no rows: a camera left out of the
    alignment is expected to differ. A camera whose blockids.npy is missing
    or unreadable gets no column, and unless it is left out it is a
    disagreement that names the reason.
    """
    recording_dir = Path(recording_dir)
    paradigm_path = recording_dir / PARADIGM_NAME
    if not paradigm_path.exists():
        return TraceResult(None, "no stimulus paradigm recorded for this session")
    paradigm = json.loads(paradigm_path.read_text())

    arrays, missing = _camera_blockids(recording_dir)
    if not arrays:
        unreadable = {nm: why for nm, why in missing.items()
                      if why != "no blockids.npy"}
        if unreadable:
            return TraceResult(None, "no camera has a readable blockids.npy: "
                               + "; ".join(f"{nm} {why}"
                                           for nm, why in unreadable.items()))
        return TraceResult(None, "no blockids.npy (recording never stopped cleanly?)")
    left_out = dict(recording_meta.retired_cameras(recording_dir))
    left_out.update({nm: "excluded" for nm in exclude})
    held = [nm for nm in arrays if nm not in left_out]
    held_missing = {nm: why for nm, why in missing.items() if nm not in left_out}
    with_frames = [nm for nm in held if arrays[nm].size]
    # The reference is the lowest-numbered camera that takes part and has
    # frames; a camera with none cannot number the rows.
    ref = next(iter(with_frames), held[0] if held else next(iter(arrays)))
    ref_ids = arrays[ref]
    # RULE: agreement needs at least one participating camera with frames.
    # REASON: with every camera left out, or every held camera empty, the
    # comparison below is vacuously true, and a trace no camera's frames
    # number would be reported as consistent.
    agree = (bool(with_frames)
             and all(np.array_equal(arrays[nm], ref_ids) for nm in held)
             and not held_missing)
    # Rows are the triggers of the cameras that take part, so 'frame' is
    # never blank while they agree; a left-out camera only gets a column.
    held_arrays = [arrays[nm] for nm in held] or list(arrays.values())
    if all(np.array_equal(a, ref_ids) for a in held_arrays):
        rows_ids = ref_ids
    else:
        rows_ids = np.unique(np.concatenate(held_arrays))
    frames = _frames_of(ref_ids, rows_ids)
    camera_frames = {nm: _frames_of(a, rows_ids) for nm, a in arrays.items()}

    notes = []
    disagreement = None
    no_ids = "; ".join(f"{nm} has {why}" for nm, why in held_missing.items())
    if not held:
        disagreement = (
            f"no camera takes part in the alignment (left out: "
            f"{', '.join(left_out)}{'; ' + no_ids if no_ids else ''}), so no "
            f"camera is held to the others. stim_trace.csv has one row per "
            f"trigger any camera recorded, and 'frame' is {ref}'s frame number")
    elif not with_frames:
        disagreement = (
            f"no camera that takes part in the alignment has frames "
            f"({', '.join(held)} recorded none"
            f"{'; ' + no_ids if no_ids else ''}), so stim_trace.csv has no rows")
    elif not agree:
        lengths = {nm: int(arrays[nm].size) if nm in arrays else 0
                   for nm in [*held, *held_missing]}
        disagreement = (
            f"cameras disagree on block IDs {lengths}: the videos are not "
            f"trigger-aligned. stim_trace.csv has one row per trigger any of "
            f"them recorded; frame_<cam> gives each camera's frame for it, "
            f"blank where that camera has none, and 'frame' is {ref}'s frame "
            f"number{' (' + no_ids + ')' if no_ids else ''}")
    if disagreement:
        notes.append(disagreement)
    if rows_ids.size and int(rows_ids[0]) != 1:
        lead = int(rows_ids[0]) - 1
        notes.append(f"first block ID is {int(rows_ids[0])}, so {lead} leading "
                     f"trigger(s) were dropped — times account for this")

    zone_events = None
    if any(is_zone_step(s) for c in resolve_chains(paradigm)
           for s in c["steps"]):
        try:
            loop = json.loads((recording_dir / CLOSED_LOOP_NAME).read_text())
            zone_events = list(loop["events"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            zone_events = []
            notes.append(f"the zone's record ({CLOSED_LOOP_NAME}) is missing "
                         f"or unreadable ({type(e).__name__}), so zone steps "
                         f"are written as off")

    fields, rows = build_rows(paradigm, rows_ids, fps, frames=frames,
                              camera_frames=camera_frames,
                              zone_events=zone_events)
    out = recording_dir / TRACE_NAME
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    active = sum(r["any_active"] for r in rows)
    msg = (f"{len(rows)} frames, {active} with stimulation active "
           f"({100 * active / max(len(rows), 1):.1f}%)")
    if notes:
        msg = f"{msg} [{'; '.join(notes)}]"
    return TraceResult(out, msg, disagreement)


def trace_mismatch(recording_dir: Path, blockids) -> str | None:
    """Why stim_trace.csv does not describe cameras that all hold ``blockids``.

    Returns None when it does. For cameras that agree, the trace has one row
    per block ID in ``blockids``, in order, and ``frame`` counts 0, 1, 2, ...
    A trace that differs was written for other frames, typically before an
    alignment replaced the videos and stopped before rewriting it. Only the
    ``blockid`` and ``frame`` columns are read, so a long recording's trace
    is never held in memory whole.
    """
    path = Path(recording_dir) / TRACE_NAME
    if not path.exists():
        return f"there is no {TRACE_NAME}"
    want = _unwrap_blockids(np.asarray(blockids))
    try:
        with open(path, newline="") as f:
            reader = csv.reader(f)
            header = next(reader)
            i_bid, i_frame = header.index("blockid"), header.index("frame")
            n = 0
            for row in reader:
                if n == want.size:
                    return (f"it has more than {n} rows; the videos hold "
                            f"{want.size} frames")
                if int(row[i_bid]) != int(want[n]) or row[i_frame] != str(n):
                    return (f"row {n + 1} is block ID {row[i_bid]}, frame "
                            f"{row[i_frame] or 'blank'}; the videos hold block "
                            f"ID {int(want[n])} as frame {n}")
                n += 1
    except (OSError, StopIteration, ValueError, IndexError, csv.Error) as e:
        return f"{TRACE_NAME} is unreadable ({type(e).__name__}: {e})"
    if n != want.size:
        return f"it has {n} rows; the videos hold {want.size} frames"
    return None


def write_trace(recording_dir: Path, fps: float) -> tuple[Path | None, str]:
    """Write stim_trace.csv beside the videos. Returns (path, message).

    ``write_trace_result`` is the same with the disagreement reported
    separately; a caller that can show a warning should use that.
    """
    r = write_trace_result(recording_dir, fps)
    return r.path, r.message
