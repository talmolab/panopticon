"""Session configuration and path management.

RigProfile is the one place a rig is described; SessionConfig is one
acquisition session on that rig. Both are plain dataclasses so the field
list, its defaults and its types are the single source of truth: RigProfile.load
builds itself from ``dataclasses.fields`` rather than repeating each default,
so a default can never drift between the class and the loader.

A profile's ``camera:`` block (CameraSpec) holds the camera settings of a
backend that has no settings file of its own, such as FLIR. It is parsed by
``parse_camera_spec`` into frozen dataclasses and handed to the backend's
``open()``; ``RigProfile.validate`` refuses the fields that belong to another
vendor, and ``RigProfile.settings_ready`` says whether the files a profile
points at are there.
"""
import dataclasses
import difflib
import json
import math
import os
import re
import types
import typing
import yaml
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from gui_app.backends import KNOWN_BACKENDS
from gui_app.logging_setup import DEFAULT_LOG_LEVEL, LOG_LEVELS
# One definition of the Serial0 pins, shared with the stimulation compiler, so
# the trigger-pin refusal and the stim-pin refusal can never disagree. The
# board defaults and the sketch's pin ceiling come from the compiler for the
# same reason: it is what compiles for the board and checks its pins.
from gui_app.stim_compiler import (
    FQBN as DEFAULT_BOARD_FQBN, MEGA_MAX_DIGITAL_PIN as DEFAULT_BOARD_MAX_PIN,
    RESERVED_SERIAL_PINS, SKETCH_MAX_PIN, gate_pin_problems)


REPO_ROOT = Path(__file__).parent.parent
PROFILES_DIR = REPO_ROOT / "profiles"

#: GigE receive drivers RigProfile.gige_driver may name. Anything else raises at
#: load: the backend treats an unknown string as "auto", and pylon's default
#: has been observed to drop frames silently, so a typo must not reach it.
GIGE_DRIVERS = ("socket", "filter", "auto")

#: Encoder selections RigProfile.encoder may name. "auto" picks NVENC when a
#: session is available and falls back to libx264; the others force a path.
#: Consumed by the encoder selection code, declared and validated here.
ENCODERS = ("auto", "nvenc", "x264", "raw")

#: How the NVENC encoder receives each frame (RigProfile.nvenc_upload).
#: "host" hands PyNvVideoCodec the ring slot as it is; "pinned" copies it into
#: page-locked memory outside the GIL first. gui_app/nvenc.py implements both.
NVENC_UPLOAD_MODES = ("host", "pinned")

#: CUDA context of the pinned upload path (RigProfile.nvenc_context): "shared"
#: runs every encoder in the device's primary context, "own" gives each
#: encoder a context of its own.
NVENC_CONTEXT_MODES = ("shared", "own")

#: Where the camera triggers come from (RigProfile.trigger_source). "board"
#: is Panopticon's trigger board on serial_port, which the host starts,
#: confirms and stops, and which also runs stimulation. "external" is a TTL
#: source the operator runs, such as a pulse generator or a DAQ; the host
#: opens no serial port for it. gui_app/trigger_source.py implements both.
TRIGGER_SOURCES = ("board", "external")

#: An arduino-cli board name (RigProfile.board_fqbn): vendor:arch:board, with
#: optional board options after a fourth colon as comma-separated key=value
#: pairs. arduino-cli refuses anything else at every compile, so the loader
#: refuses it first, with the form in the message.
_FQBN_PART = r"[A-Za-z0-9_.\-]+"
_FQBN = re.compile(rf"{_FQBN_PART}:{_FQBN_PART}:{_FQBN_PART}"
                   rf"(:{_FQBN_PART}={_FQBN_PART}(,{_FQBN_PART}={_FQBN_PART})*)?")

#: H.264 quantiser range. The encoders pass RigProfile.quality straight
#: through as the QP (NVENC as its P-frame QP, see nvenc.constqp_value), and
#: libx264 clamps a value above the top of the range to it, so an
#: out-of-range value would record at another quality.
QUALITY_RANGE = (0, 51)

#: Metadata fields a profile may pre-fill through ``metadata_defaults``. The
#: names match SessionConfig's fields so a profile cannot invent a key that
#: nothing writes into session_metadata.json.
METADATA_DEFAULT_KEYS = ("experimenter", "assay", "cohort", "cage", "notes")

#: Profile fields that hold a filesystem path. A relative value resolves
#: against the repository root so a profile works from any working directory.
_PATH_FIELDS = ("pfs_path", "output_dir", "board_config", "skeleton")

#: Element type for list-valued profile fields. Pin and core lists must be
#: ints because they reach ``pinMode``/affinity masks. ``camera_serials`` is
#: not here: its elements go through ``_coerce_serial``, which refuses
#: anything but a quoted string.
_LIST_ELEMENT_TYPES = {
    "trigger_pins": int,
    "stim_safe_pins": int,
    "gate_pins": int,
    "capture_core_exclude": int,
    "collect_dirs": str,
}

#: Folder names Panopticon itself writes in a recording folder, which a
#: collect_dirs folder would land beside under its own name: one per camera.
_RECORDING_SUBFOLDER = re.compile(r"cam\d+", re.IGNORECASE)


class ProfileError(ValueError):
    """A profile file cannot be read or loaded as written. The message names
    the file and the offending key so the operator can fix the YAML without a
    traceback. Every failure inside ``RigProfile.load`` (unreadable file, YAML
    syntax, unknown key, bad value, failed validation) is raised as this one
    type so callers that load every profile in a directory can catch it and
    skip the bad one instead of aborting launch."""


def _default_metadata() -> dict:
    return {"experimenter": "", "assay": ""}


# ------------------------------------------------------------ camera: block
#: Backends that read their camera settings from a pylon feature file named by
#: pfs_path. settings_ready() refuses to open them until that file exists.
_PFS_BACKENDS = ("basler",)
#: Backends whose trigger mode runs the AcquisitionFrameRate limiter that
#: trigger_rate_limit sets. The simulated camera models the same limiter, so
#: its profile keeps the frame_rate < trigger_rate_limit rule too.
_LIMITER_BACKENDS = ("basler", "sim")
#: Backends that accept a camera: block. The simulated backend accepts one so
#: the block's path through open() can be exercised without an SDK.
_CAMERA_BLOCK_BACKENDS = ("flir", "flir_sim", "sim")
#: Backends with no settings file of their own: the block is their only source
#: of the recording exposure, gain and trigger line, so it is required.
_CAMERA_BLOCK_REQUIRED = ("flir", "flir_sim")

#: Values the block's enumerated keys may take. Each is the camera's own node
#: entry name, so the backend writes it unchanged.
PIXEL_FORMATS = ("Mono8",)
TRIGGER_ACTIVATIONS = ("RisingEdge", "FallingEdge")
TRIGGER_OVERLAPS = ("ReadOut", "Off", "PreviousFrame")
FLIR_USER_SETS = ("Default", "UserSet0", "UserSet1", "none")
FLIR_ADC_BIT_DEPTHS = ("Bit8", "Bit10", "Bit12")
FLIR_STREAM_MODES = ("auto", "TeledyneGigEVision", "LWF", "Socket")
FLIR_BLOCK_ID_SOURCES = ("auto", "frame_id", "trigger_counter")
FLIR_TIMESTAMP_SOURCES = ("auto", "image", "chunk")
#: Words camera.flir.link_throughput_limit accepts besides a byte rate.
FLIR_LINK_LIMIT_WORDS = ("auto", "max")
#: GigE Vision stream packet sizes a profile may ask for, in bytes: the
#: smallest packet every IPv4 host must accept, and the usual jumbo frame.
FLIR_PACKET_SIZE_RANGE = (576, 9000)
#: A hardware input line as GenICam names it. A software trigger is refused:
#: Panopticon is always hardware-triggered, so every camera takes the same
#: edge.
_TRIGGER_LINE = re.compile(r"Line[0-9]+")


@dataclass(frozen=True)
class TriggerSpec:
    """``camera.trigger``: the input line the hardware trigger arrives on, and
    how the camera responds to it.

    ``overlap`` defaults to ReadOut because a camera that does not overlap
    exposure with readout disregards a trigger that arrives during readout,
    and a disregarded trigger consumes no frame ID. ``delay_us`` None leaves
    the camera's TriggerDelay as it is.
    """
    line: str
    activation: str = "RisingEdge"
    overlap: str = "ReadOut"
    delay_us: float | None = None


@dataclass(frozen=True)
class PerCameraSpec:
    """One camera's overrides, ``camera.per_camera[serial]``. None keeps the
    block-wide value."""
    exposure_us: float | None = None
    gain_db: float | None = None
    offset_x: int | str | None = None
    offset_y: int | str | None = None
    trigger_line: str | None = None


@dataclass(frozen=True)
class FlirSpec:
    """``camera.flir``: settings only a Spinnaker camera has.

    Every range is checked against the camera at open; the loader checks only
    what holds for every camera. None leaves the camera's value as the
    baseline user set left it.
    """
    #: User set loaded before anything else is written, so a camera left in
    #: an odd state by another program starts from factory settings. "none"
    #: keeps whatever the camera holds.
    user_set: str = "Default"
    gamma_enable: bool = False
    black_level: float | None = None
    adc_bit_depth: str | None = None
    #: Bytes per second, "auto" (sized from the frame and frame_rate by the
    #: backend), "max", or None to leave the camera's value.
    link_throughput_limit: int | str | None = "auto"
    packet_size: int | None = None
    packet_delay: int | None = None
    stream_mode: str = "auto"
    extended_ids: bool = True
    block_id_source: str = "auto"
    timestamp_source: str = "auto"
    #: Folder holding the Spinnaker C library, resolved against the
    #: repository root like every profile path. None searches the default
    #: install locations.
    sdk_dir: str | None = None


@dataclass(frozen=True)
class CameraSpec:
    """A profile's ``camera:`` block, as ``parse_camera_spec`` returns it.

    The block is the only source of every setting it names; the backend
    takes everything else from ``flir.user_set``, so a camera cannot carry a
    value into a recording that the profile does not state. ``exposure_us``,
    ``gain_db`` and ``trigger.line`` are required for the same reason.

    ``per_camera`` is a tuple of ``(serial, PerCameraSpec)`` pairs in serial
    order, so the spec stays hashable; ``for_camera(serial)`` gives the
    settings one camera runs with.
    """
    exposure_us: float
    gain_db: float
    trigger: TriggerSpec
    pixel_format: str = "Mono8"
    #: Pixels from the sensor's left/top edge, or "center" to centre the
    #: frame_width x frame_height region on the sensor.
    offset_x: int | str = "center"
    offset_y: int | str = "center"
    per_camera: tuple = ()
    flir: FlirSpec = field(default_factory=FlirSpec)

    def override(self, serial: str) -> PerCameraSpec | None:
        """The ``per_camera`` entry for ``serial``, or None."""
        for s, spec in self.per_camera:
            if s == serial:
                return spec
        return None

    def for_camera(self, serial: str) -> "CameraSpec":
        """This block with ``serial``'s overrides applied and ``per_camera``
        emptied: the settings that one camera is opened with."""
        o = self.override(serial)
        if o is None:
            return dataclasses.replace(self, per_camera=())
        trigger = self.trigger
        if o.trigger_line is not None:
            trigger = dataclasses.replace(trigger, line=o.trigger_line)
        return dataclasses.replace(
            self, per_camera=(), trigger=trigger,
            exposure_us=(self.exposure_us if o.exposure_us is None
                         else o.exposure_us),
            gain_db=self.gain_db if o.gain_db is None else o.gain_db,
            offset_x=self.offset_x if o.offset_x is None else o.offset_x,
            offset_y=self.offset_y if o.offset_y is None else o.offset_y)

    def to_dict(self) -> dict:
        """The block as JSON-ready data, laid out as the profile writes it.
        ``per_camera`` keeps only the keys each entry sets."""
        out = dataclasses.asdict(self)
        out["per_camera"] = {
            s: {k: v for k, v in dataclasses.asdict(o).items() if v is not None}
            for s, o in self.per_camera}
        return out


#: Trackers a closed_loop block may name: a SLEAP model exported to ONNX, or
#: dark pixels below a gray level (no model, for a backlit floor and the
#: simulated rig).
CLOSED_LOOP_TRACKERS = ("onnx", "threshold")
#: What runs an onnx tracker's model: ONNX Runtime's CUDA provider, or its
#: TensorRT provider, which builds an engine from the .onnx on this computer.
CLOSED_LOOP_RUNTIMES = ("cuda", "tensorrt")
CLOSED_LOOP_PRECISIONS = ("fp32", "fp16")


@dataclass(frozen=True)
class ClosedLoopSpec:
    """A profile's ``closed_loop:`` block, as ``parse_closed_loop_spec``
    returns it: what tracks the cameras live, and how a tracked mouse
    becomes the state of the zones that zone blocks follow. The zones, and
    the cameras they are drawn on, belong to the paradigm.

    ``model``, ``python``, ``engine_cache`` and ``pose_rules`` are resolved
    against the repository root like every profile path. ``python`` None
    runs the tracker in Panopticon's own interpreter, which has no ONNX
    runtime, so an onnx tracker names the interpreter of an environment that
    has one.
    """
    tracker: str = "onnx"
    model: str | None = None
    python: str | None = None
    #: Tracked frames per second, of each camera a zone is drawn on, in the
    #: preview as in a recording.
    rate_hz: float = 10.0
    #: Detections with a lower confidence are ignored. A sleap-nn 0.1 export
    #: marks nearly every slot valid, so this is the only filter; a 0.3.5
    #: export already drops peaks at or below its own peak threshold.
    min_confidence: float = 0.2
    #: Consecutive tracked frames with a mouse in the zone before the zone
    #: turns on, and without one before it turns off.
    enter_updates: int = 2
    leave_updates: int = 3
    #: Seconds without a tracked frame after which the zone turns off.
    lost_s: float = 0.5
    #: Threshold tracker only: the gray level a mouse is darker than, and the
    #: smallest dark area, in full-resolution pixels, that counts as one.
    threshold: int | None = None
    min_area_px: int | None = None
    #: onnx tracker only: ONNX Runtime's provider, the arithmetic's precision
    #: (fp16 needs tensorrt), and the folder TensorRT keeps the engines it
    #: builds in (None: .panopticon/tracker-cache in the user's home).
    runtime: str = "cuda"
    precision: str = "fp32"
    engine_cache: str | None = None
    #: A Python file of pose rules (gui_app/pose_rules.py), offered in the
    #: zone editor beside the built-in ones. None: the built-in rules only.
    pose_rules: str | None = None

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


_CLOSED_LOOP_KEYS = tuple(f.name for f in dataclasses.fields(ClosedLoopSpec))


def parse_closed_loop_spec(raw) -> ClosedLoopSpec | None:
    """The ``closed_loop:`` block as a ClosedLoopSpec, or None for an empty
    one. Raises ValueError naming the key at fault."""
    if raw is None:
        return None
    d = _check_keys(raw, _CLOSED_LOOP_KEYS, "closed_loop")
    tracker = _spec_choice("closed_loop.tracker", d.get("tracker", "onnx"),
                           CLOSED_LOOP_TRACKERS)
    spec = ClosedLoopSpec(
        tracker=tracker,
        model=_spec_scalar("closed_loop.model", str, d.get("model"), True),
        python=_spec_scalar("closed_loop.python", str, d.get("python"), True),
        rate_hz=_spec_scalar("closed_loop.rate_hz", float,
                             d.get("rate_hz", 10.0)),
        min_confidence=_spec_scalar("closed_loop.min_confidence", float,
                                    d.get("min_confidence", 0.2)),
        enter_updates=_spec_scalar("closed_loop.enter_updates", int,
                                   d.get("enter_updates", 2)),
        leave_updates=_spec_scalar("closed_loop.leave_updates", int,
                                   d.get("leave_updates", 3)),
        lost_s=_spec_scalar("closed_loop.lost_s", float, d.get("lost_s", 0.5)),
        threshold=_spec_scalar("closed_loop.threshold", int,
                               d.get("threshold"), True),
        min_area_px=_spec_scalar("closed_loop.min_area_px", int,
                                 d.get("min_area_px"), True),
        runtime=_spec_choice("closed_loop.runtime", d.get("runtime", "cuda"),
                             CLOSED_LOOP_RUNTIMES),
        precision=_spec_choice("closed_loop.precision",
                               d.get("precision", "fp32"),
                               CLOSED_LOOP_PRECISIONS),
        engine_cache=_spec_scalar("closed_loop.engine_cache", str,
                                  d.get("engine_cache"), True),
        pose_rules=_spec_scalar("closed_loop.pose_rules", str,
                                d.get("pose_rules"), True))
    if not (math.isfinite(spec.rate_hz) and spec.rate_hz > 0):
        raise ValueError(f"closed_loop.rate_hz {spec.rate_hz:g} must be a "
                         f"positive number of tracked frames per second")
    if not (0.0 <= spec.min_confidence <= 1.0):
        raise ValueError(f"closed_loop.min_confidence {spec.min_confidence:g} "
                         f"must be from 0 to 1")
    for key in ("enter_updates", "leave_updates"):
        if getattr(spec, key) < 1:
            raise ValueError(f"closed_loop.{key} must be 1 or more tracked "
                             f"frames")
    if not (math.isfinite(spec.lost_s) and spec.lost_s > 1.0 / spec.rate_hz):
        raise ValueError(
            f"closed_loop.lost_s {spec.lost_s:g} must be longer than one "
            f"tracked frame at rate_hz {spec.rate_hz:g} "
            f"({1.0 / spec.rate_hz:g} s), or every gap between tracked frames "
            f"would read as a lost mouse")
    if spec.precision == "fp16" and spec.runtime != "tensorrt":
        raise ValueError(
            "closed_loop.precision fp16 needs closed_loop.runtime tensorrt: "
            "ONNX Runtime's CUDA provider runs the model in fp32")
    if spec.tracker == "onnx" and not spec.model:
        raise ValueError("closed_loop.model is required for the onnx tracker: "
                         "the SLEAP centroid model exported to ONNX")
    if spec.tracker == "threshold":
        if spec.threshold is None or not (1 <= spec.threshold <= 254):
            raise ValueError(
                "closed_loop.threshold is required for the threshold tracker: "
                "the gray level from 1 to 254 that a mouse is darker than")
        if spec.min_area_px is None or spec.min_area_px < 1:
            raise ValueError(
                "closed_loop.min_area_px is required for the threshold "
                "tracker: the smallest dark area, in full-resolution pixels, "
                "that counts as a mouse")
    return spec


_CAMERA_KEYS = tuple(f.name for f in dataclasses.fields(CameraSpec))
_TRIGGER_KEYS = tuple(f.name for f in dataclasses.fields(TriggerSpec))
_PER_CAMERA_KEYS = tuple(f.name for f in dataclasses.fields(PerCameraSpec))
_FLIR_KEYS = tuple(f.name for f in dataclasses.fields(FlirSpec))


def _block_refused_message(backend: str) -> str:
    if backend == "basler":
        return ("camera block given but camera_backend is 'basler': Basler "
                "cameras take their settings from the .pfs named by pfs_path. "
                "Remove the camera: block, or set camera_backend: flir.")
    return (f"camera block given but camera_backend {backend!r} takes no "
            f"camera: block. Remove it, or set camera_backend to one of "
            f"{', '.join(_CAMERA_BLOCK_BACKENDS)}.")


def _required_reason(backend: str, what: str) -> str:
    if backend in _CAMERA_BLOCK_REQUIRED:
        return (f"FLIR cameras have no .pfs, so the recording {what} must be "
                f"written here")
    return f"the camera: block is where the recording {what} is written"


def _check_keys(raw, known: tuple, where: str) -> dict:
    """``raw`` as a dict with str keys, refusing a non-mapping and any key
    that is not in ``known``, with the closest known key as a suggestion."""
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected a mapping of settings, got "
                         f"{type(raw).__name__}")
    for key in raw:
        name = str(key)
        if name in known:
            continue
        close = difflib.get_close_matches(name, known, n=1)
        hint = (f"did you mean {close[0]!r}?" if close
                else f"the fields are {', '.join(known)}")
        raise ValueError(f"{where}: unknown field {name!r}; {hint}")
    return {str(k): v for k, v in raw.items()}


def _spec_scalar(where: str, tp, value, nullable: bool = False):
    """One block value coerced like a top-level field, or None when
    ``nullable`` and the YAML value is empty."""
    if value is None:
        if nullable:
            return None
        raise ValueError(f"{where} is empty; remove the key to keep the "
                         f"default")
    try:
        return _coerce_scalar(tp, value)
    except TypeError as e:
        raise ValueError(f"{where}: {e}") from None


def _spec_choice(where: str, value, choices: tuple, nullable: bool = False):
    value = _spec_scalar(where, str, value, nullable)
    if value is None or value in choices:
        return value
    by_lower = {c.lower(): c for c in choices}
    hint = (f"; did you mean {by_lower[value.lower()]!r}?"
            if value.lower() in by_lower else "")
    raise ValueError(f"{where} {value!r} is not one of "
                     f"{', '.join(choices)}{hint}")


def _spec_offset(where: str, value):
    """An ROI offset: "center" or a pixel count of 0 or more."""
    if isinstance(value, str) and value.strip() == "center":
        return "center"
    try:
        n = _spec_scalar(where, int, value)
    except ValueError:
        raise ValueError(f"{where} must be a pixel count of 0 or more, or "
                         f"center; got {value!r}") from None
    if n < 0:
        raise ValueError(f"{where} {n} must be 0 or more pixels, or center")
    return n


def _spec_trigger_line(where: str, value) -> str:
    line = _spec_scalar(where, str, value).strip()
    if line.lower() == "software":
        raise ValueError(f"{where} {line!r} is refused: Panopticon is always "
                         f"hardware-triggered.")
    if not _TRIGGER_LINE.fullmatch(line):
        fixed = line[:1].upper() + line[1:]
        hint = (f" Did you mean {fixed!r}?" if _TRIGGER_LINE.fullmatch(fixed)
                else "")
        raise ValueError(
            f"{where} {line!r} is not a camera input line. Lines are named "
            f"Line0, Line1 and so on; run 'uv run probe_flir.py --find-line' "
            f"to see which one your trigger wire is on.{hint}")
    return line


def _spec_exposure(where: str, value) -> float:
    us = _spec_scalar(where, float, value)
    if not (math.isfinite(us) and us > 0):
        raise ValueError(f"{where} {us:g} must be a positive number of "
                         f"microseconds")
    return us


def _spec_gain(where: str, value) -> float:
    db = _spec_scalar(where, float, value)
    if not (math.isfinite(db) and db >= 0):
        raise ValueError(f"{where} {db:g} must be 0 dB or more")
    return db


def _parse_trigger(raw, backend: str) -> TriggerSpec:
    missing = (f"camera.trigger.line is required for camera_backend "
               f"{backend}: it names the camera input the trigger wire is on "
               f"(run 'uv run probe_flir.py --find-line' to find it).")
    if raw is None:
        raise ValueError(missing)
    d = _check_keys(raw, _TRIGGER_KEYS, "camera.trigger")
    if d.get("line") is None:
        raise ValueError(missing)
    delay = _spec_scalar("camera.trigger.delay_us", float, d.get("delay_us"),
                         nullable=True)
    if delay is not None and not (math.isfinite(delay) and delay >= 0):
        raise ValueError(f"camera.trigger.delay_us {delay:g} must be 0 or "
                         f"more microseconds, or null to leave it")
    return TriggerSpec(
        line=_spec_trigger_line("camera.trigger.line", d["line"]),
        activation=_spec_choice("camera.trigger.activation",
                                d.get("activation", "RisingEdge"),
                                TRIGGER_ACTIVATIONS),
        overlap=_spec_choice("camera.trigger.overlap",
                             d.get("overlap", "ReadOut"), TRIGGER_OVERLAPS),
        delay_us=delay)


def _parse_per_camera(raw) -> tuple:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ValueError(f"camera.per_camera: expected a mapping of serial -> "
                         f"settings, got {type(raw).__name__}")
    pairs = []
    for key, value in raw.items():
        # A bare number is refused for the reason _coerce_serial gives: YAML
        # reads a leading-zero serial as octal, so it would name a camera
        # that does not exist.
        if not isinstance(key, str) or not key.strip():
            raise ValueError(
                f"camera.per_camera key {key!r} must be a quoted serial, "
                f"written as in camera_serials: YAML reads a bare number as "
                f"an integer, and a leading-zero one as octal.")
        serial = key.strip()
        where = f"camera.per_camera[{serial!r}]"
        if value is None:
            raise ValueError(f"{where} is empty; give the settings this "
                             f"camera overrides, or remove the entry")
        d = _check_keys(value, _PER_CAMERA_KEYS, where)
        spec = PerCameraSpec(
            exposure_us=(None if d.get("exposure_us") is None else
                         _spec_exposure(f"{where}.exposure_us",
                                        d["exposure_us"])),
            gain_db=(None if d.get("gain_db") is None else
                     _spec_gain(f"{where}.gain_db", d["gain_db"])),
            offset_x=(None if d.get("offset_x") is None else
                      _spec_offset(f"{where}.offset_x", d["offset_x"])),
            offset_y=(None if d.get("offset_y") is None else
                      _spec_offset(f"{where}.offset_y", d["offset_y"])),
            trigger_line=(None if d.get("trigger_line") is None else
                          _spec_trigger_line(f"{where}.trigger_line",
                                             d["trigger_line"])))
        pairs.append((serial, spec))
    serials = [s for s, _ in pairs]
    if len(set(serials)) != len(serials):
        raise ValueError(f"camera.per_camera lists a serial twice: {serials}")
    return tuple(sorted(pairs, key=lambda p: p[0]))


def _parse_flir(raw) -> FlirSpec:
    if raw is None:
        return FlirSpec()
    d = _check_keys(raw, _FLIR_KEYS, "camera.flir")
    w = "camera.flir."
    limit = d.get("link_throughput_limit", "auto")
    if isinstance(limit, str) and limit.strip() in FLIR_LINK_LIMIT_WORDS:
        limit = limit.strip()
    elif limit is not None:
        try:
            limit = _spec_scalar(w + "link_throughput_limit", int, limit)
        except ValueError:
            limit = 0
        if limit <= 0:
            raise ValueError(
                f"{w}link_throughput_limit {d['link_throughput_limit']!r} "
                f"must be a positive number of bytes per second, auto, max, "
                f"or null to leave the camera's value")
    packet = _spec_scalar(w + "packet_size", int, d.get("packet_size"),
                          nullable=True)
    lo, hi = FLIR_PACKET_SIZE_RANGE
    if packet is not None and not lo <= packet <= hi:
        raise ValueError(f"{w}packet_size {packet} is outside {lo}..{hi} "
                         f"bytes")
    delay = _spec_scalar(w + "packet_delay", int, d.get("packet_delay"),
                         nullable=True)
    if delay is not None and delay < 0:
        raise ValueError(f"{w}packet_delay {delay} must be 0 or more")
    black = _spec_scalar(w + "black_level", float, d.get("black_level"),
                         nullable=True)
    if black is not None and not math.isfinite(black):
        raise ValueError(f"{w}black_level must be a finite number")
    sdk_dir = _spec_scalar(w + "sdk_dir", str, d.get("sdk_dir"), nullable=True)
    return FlirSpec(
        user_set=_spec_choice(w + "user_set", d.get("user_set", "Default"),
                              FLIR_USER_SETS),
        gamma_enable=_spec_scalar(w + "gamma_enable", bool,
                                  d.get("gamma_enable", False)),
        black_level=black,
        adc_bit_depth=_spec_choice(w + "adc_bit_depth", d.get("adc_bit_depth"),
                                   FLIR_ADC_BIT_DEPTHS, nullable=True),
        link_throughput_limit=limit,
        packet_size=packet,
        packet_delay=delay,
        stream_mode=_spec_choice(w + "stream_mode",
                                 d.get("stream_mode", "auto"),
                                 FLIR_STREAM_MODES),
        extended_ids=_spec_scalar(w + "extended_ids", bool,
                                  d.get("extended_ids", True)),
        block_id_source=_spec_choice(w + "block_id_source",
                                     d.get("block_id_source", "auto"),
                                     FLIR_BLOCK_ID_SOURCES),
        timestamp_source=_spec_choice(w + "timestamp_source",
                                      d.get("timestamp_source", "auto"),
                                      FLIR_TIMESTAMP_SOURCES),
        sdk_dir=_resolve_path(sdk_dir.strip()) if sdk_dir else None)


def parse_camera_spec(raw, backend: str) -> CameraSpec | None:
    """The profile's ``camera:`` block as a CameraSpec, or None for none.

    ``backend`` is the profile's camera_backend. A known backend that takes
    its settings from elsewhere (Basler: the .pfs) refuses the block. The
    checks here are the ones that hold for every camera: types, enumerations,
    ranges that do not depend on the camera, and unknown keys at every level.
    Checks against another profile field (the exposure against frame_rate,
    per_camera keys against camera_serials) are in ``RigProfile.validate``,
    and checks against the camera's own node ranges run at open. Raises
    ValueError whose text starts with the key path (``camera.trigger.line``).
    """
    if raw is None:
        return None
    if backend in KNOWN_BACKENDS and backend not in _CAMERA_BLOCK_BACKENDS:
        raise ValueError(_block_refused_message(backend))
    d = _check_keys(raw, _CAMERA_KEYS, "camera")
    for key, what in (("exposure_us", "exposure"), ("gain_db", "gain")):
        if d.get(key) is None:
            raise ValueError(f"camera.{key} is required for camera_backend "
                             f"{backend}: {_required_reason(backend, what)}.")
    pixel_format = _spec_scalar("camera.pixel_format", str,
                                d.get("pixel_format", "Mono8")).strip()
    if pixel_format not in PIXEL_FORMATS:
        raise ValueError(
            f"camera.pixel_format {pixel_format!r} is not supported: the "
            f"capture path is 8-bit end to end, and a wider format is cut to "
            f"its low 8 bits, which turns every frame into noise. Use "
            f"pixel_format: Mono8.")
    return CameraSpec(
        exposure_us=_spec_exposure("camera.exposure_us", d["exposure_us"]),
        gain_db=_spec_gain("camera.gain_db", d["gain_db"]),
        trigger=_parse_trigger(d.get("trigger"), backend),
        pixel_format=pixel_format,
        offset_x=_spec_offset("camera.offset_x", d.get("offset_x", "center")),
        offset_y=_spec_offset("camera.offset_y", d.get("offset_y", "center")),
        per_camera=_parse_per_camera(d.get("per_camera")),
        flir=_parse_flir(d.get("flir")))


@dataclass
class RigProfile:
    name: str = "default"
    frame_width: int = 1920
    frame_height: int = 1200
    frame_rate: int = 100
    calibration_frame_rate: int = 30
    quality: int = 28
    encode_parallel: int = 3
    realtime_encode: bool = True
    # Real-time frame kick-out: gate frames through the cross-camera coordinator
    # during capture so only frames every camera caught get encoded. Videos come
    # out trigger-aligned with no post-hoc re-encode, and the block-ID rate
    # check runs when the recording stops. The default is true so a profile that
    # omits the key gets that path; false selects post-hoc alignment
    # (gui_app/alignment.py).
    realtime_kick: bool = True
    # Kick-out coordinator depth, in frames: how far a camera may lag the
    # others before its missing triggers are force-dropped to keep the pipeline
    # flowing. Higher sacrifices fewer late frames and holds more RAM, because
    # the NV12 ring is kick_max_lag + grab_thread.ENCODE_QUEUE_DEPTH +
    # grab_thread.KICK_RING_SLACK frames per camera. validate() refuses a value
    # above max_num_buffer: the lagging camera's backlog waits in the driver
    # pool, so a shallower pool loses frames the coordinator would have waited
    # for.
    kick_max_lag: int = 240
    # Basler GigE receive driver: "socket" (user-space, robust packet resends),
    # "filter" (in-kernel pylon GigE Vision driver, less CPU, but with default
    # resend settings it discards a frame on a lost packet), or "auto" (leave
    # pylon's default). A flir profile refuses any value but auto; its
    # equivalent is camera.flir.stream_mode.
    gige_driver: str = "socket"
    # Camera backend name, resolved by gui_app.backends.load_backend and
    # checked against gui_app.backends.KNOWN_BACKENDS at load. The profile
    # selects the vendor, so porting a rig is a profile edit.
    camera_backend: str = "basler"
    # Serial numbers of the cameras this rig consists of, as quoted strings in
    # ascending order, or None to open every enumerated camera. When set,
    # open_all opens only these serials and refuses to start if any of them
    # is missing, so a replacement camera cannot slip into a session under a
    # calibrated camera's name. cam{i+1} is entry i of this list, and an
    # enumerated device the list does not name is ignored. validate() requires
    # ascending (string) order because that is the order the backend
    # enumerates in: the list then names every camera exactly as the rig names
    # it without the list, so adding or removing it never moves a calibration's
    # extrinsics onto a different physical camera.
    # Serials must be quoted: YAML reads a bare leading-zero number as octal,
    # so an unquoted serial can load as a different number and validate.
    camera_serials: list | None = None
    # Video encoder: "auto" (NVENC when a session is free, else libx264),
    # "nvenc", "x264" or "raw" (raw.bin + post-hoc encode). Declared here so
    # a rig without an NVIDIA GPU is a profile edit, not a code edit.
    encoder: str = "auto"
    # Basler GigE bandwidth reserve applied at open, or None to keep each
    # camera's .pfs value. The percentage (GevSCBWR) is the share of link
    # bandwidth held back for packet resends; the accumulation (GevSCBWRA) is
    # how many reserve slots may pool. Both are per-rig network facts, so they
    # belong here rather than in the shared camera file. A flir profile
    # refuses both: FLIR cameras have no equivalent node.
    gev_bandwidth_reserve_pct: float | None = None
    gev_bandwidth_reserve_accum: int | None = None
    # Metadata fields the sidebar pre-fills for a new session. The code default
    # is blank so that no operator's initials or assay can be written into
    # the session_metadata.json of a rig whose operator does not notice the
    # field; lab-specific values live in the profile.
    metadata_defaults: dict = field(default_factory=_default_metadata)
    # Basler pylon feature file (.pfs) every camera loads at open: the source
    # of a basler profile's recording exposure, gain and ROI. A flir profile
    # states its camera settings in the camera: block instead and refuses a
    # non-empty pfs_path.
    pfs_path: str = ""
    output_dir: str = ""
    board_config: str = ""
    # A SLEAP skeleton file (node-link JSON), usually in skeletons/. Each
    # recording gets a copy as SKELETON_FILENAME at its folder's root, where
    # LUC3D loads it with the session. Empty: no skeleton is written.
    skeleton: str = ""
    # Folders other programs write into during a recording, such as an audio
    # recorder's output folder. When a recording finishes, every file in them
    # that changed after its start moves into the recording folder, under a
    # folder of the same name (gui_app/collect.py). Relative paths resolve
    # against the repository root, as output_dir does. Empty: nothing moves.
    collect_dirs: list = field(default_factory=list)
    # Seconds the collection waits for a file another program still holds
    # open. A file still held then stays where it is, and WARNINGS.txt names
    # it.
    collect_wait_s: float = 30.0
    # Trigger-board serial port. No code default: the device name is per-host
    # (COMn on Windows, /dev/tty* elsewhere), so a profile must state it and an
    # empty value fails at the first serial open instead of guessing. A
    # profile with trigger_source: external uses no board and leaves it out.
    serial_port: str = ""
    trigger_pins: list = field(default_factory=lambda: [2, 4, 6, 8, 10, 12])
    # Expected camera count. 0 = don't check. Nonzero makes open_all refuse any
    # other number of cameras available to open, counted after camera_serials
    # has filtered the enumeration. Without camera_serials the names follow
    # enumeration order, so a camera that fails to enumerate would rename
    # every camera after it and attach the calibration extrinsics to the wrong
    # physical cameras.
    n_cameras: int = 0
    # Driver-side buffers queued per camera, and the largest single RAM
    # consumer: the pool alone is n_cameras x max_num_buffer x frame_width x
    # frame_height bytes, before the NV12 ring is counted. It is a profile
    # field (not a camera_manager constant) so the capacity preflight's advice
    # ("Lower max_num_buffer or kick_max_lag") can be followed. In kick-out
    # mode it must be at least kick_max_lag (see there).
    #
    # A deep pool absorbs network jitter, and it also hides a host that is
    # falling behind: nothing errors while the pool fills, and each frame
    # retrieved is staler than the last. Lower it for RAM, not for speed, and
    # read the buffer-underrun count in the session's stream statistics
    # afterwards: nonzero means the pool ran dry because the host could not
    # keep up.
    max_num_buffer: int = 1000
    # --- Calibration coverage HUD: when has enough board been captured? -------
    # These decide how long someone stands in the arena waving, so they are
    # worth setting against what the solve consumes rather than by feel.
    # 1_calibrate.py fits intrinsics on at most 120 frames per camera, spread
    # through the take, and stereo on at most 30 shared frames per pair;
    # everything beyond those caps only sharpens the outlier cut and the
    # spread. A camera's co-detection ticks are an upper bound on its views,
    # because a tick whose corners cannot be interpolated gives none. The
    # defaults therefore sit at the intrinsics cap and at 1.3x the stereo
    # cap; about 2x and 2.7x makes a many-camera calibration take far longer
    # than the data can be used for. Raise them if calibrations come
    # out marginal; the per-pair chart in reprojection_error_histogram.png is
    # the evidence.
    calibration_min_per_cam_shared: int = 120
    calibration_min_edge: int = 40
    # Quadrants of its own field of view each camera must see the board in.
    # This is the criterion that prevents the degenerate intrinsics of a board
    # waved in one spot, and it is cheap to satisfy, so relax it last.
    calibration_min_grid_cells: int = 3
    # The graph's algebraic connectivity (board_detector.spectral_cut), in
    # co-detections: a weak bridge between two groups of cameras holds READY
    # back until it carries enough views. 0 turns the test off; it depends on
    # the camera count and layout, so each rig sets its own from a good
    # calibration.
    calibration_min_connectivity: float = 0.0
    # View quality per camera, over its co-detection ticks, each off at 0:
    # the cells of a 4 x 4 image grid a marker corner must reach, the board's
    # size in view (the square root of its share of the image) and its tilt
    # to the image plane in degrees, each needed in
    # BoardDetector.QUALITY_VIEWS ticks.
    calibration_min_fill_cells: int = 0
    calibration_min_board_size: float = 0.0
    calibration_min_tilt_deg: float = 0.0
    # Pin each grab thread to a performance core and raise its priority.
    # On a hybrid CPU (P-cores + E-cores) with many cameras the scheduler has
    # to place most busy threads on E-cores, and picks differently each
    # launch, which is the shape of the rotating laggard. See cpu_affinity.py.
    # No effect on a non-hybrid CPU or off Windows.
    pin_capture_threads: bool = False
    # Confine encoder threads to the P-core set: not one per core, and not the
    # E-cores. Distinct from pin_encoder_threads below, which confines them to
    # the E-core set.
    #
    # Leaving encoders unpinned lets Windows place one on an E-core, and a
    # single E-core cannot always sustain encode submission for one camera's
    # stream. That encoder's queue then fills and the grab threads block on
    # ring slots the coordinator cannot release, which slows every camera.
    # Placement of unpinned encoders changes with each acquisition, so one
    # recording in a GUI session can pass and the next one fail.
    encoder_pcores: bool = False
    # Seconds between temperature polls while acquiring; 0 disables the check.
    # How hot a camera runs depends on its mounting and airflow, and a camera
    # that reaches its shutdown temperature stops delivering mid-session, so
    # the poll is what lets the operator act before that happens. Thresholds
    # are never hardwired here: each backend's thermals() reports the camera's
    # own status and shutdown temperature, so this works on any model. A
    # register read per camera is a cold path, hence the slow default rather
    # than the preview timer.
    thermal_poll_s: float = 20.0
    # Degrees C below the shutdown temperature a camera reports
    # (thermals()["temp_shutdown_c"]) at which the live thermal warning starts.
    # The margin is a profile field because how fast a camera heats is a
    # property of the installation; the shutdown point itself always comes
    # from the camera. A camera that reports no shutdown point is judged by its
    # own temperature status instead.
    thermal_warn_margin_c: float = 3.0
    # Logical CPUs that capture threads are kept off, when pinning is enabled.
    # CPU 0 is the Windows boot processor and the default target for timer and
    # DPC work, so a grab thread pinned there is descheduled by exactly the
    # network traffic it is trying to receive. With grab threads pinned, lag
    # behind the leader as median/p95/max, measured on the nine-camera
    # reference rig (the victim follows the core, not the camera):
    #   exclude nothing (cam1 on CPU 0)   cam1 0/6/12, others 0/1/1
    #   exclude [0]     (cam1 on CPU 1)   cam1 0/3/4,  others 0/1/1
    #   exclude [0, 1]                    all nine 0/1/1
    # Under the GUI the unexcluded case was far worse than headless: the same
    # camera diverged to kick_max_lag and was force-dropped.
    capture_core_exclude: list = field(default_factory=lambda: [0])
    # Confine encoder threads to the E-core set. Default off because it
    # measured worse than unpinned encoders on the nine-camera reference rig,
    # with grab threads pinned in every arm:
    #   encoders unpinned          avg_proc 2.19 ms  slack 7.03  worst lag 10
    #   encoders on the E-core set          2.53        6.62               10
    #   encoders one per E-core             3.48        5.52              321
    # A single E-core cannot always sustain encode submission for one camera's
    # stream, so that camera backs up and drags its grab thread with it. Kept
    # as a knob for a rig with more cameras than P-cores.
    pin_encoder_threads: bool = False
    # Optostim output pins held LOW from the instant the sketch boots — before
    # the serial handshake, which blocks until the GUI connects. Without this a
    # powered laser driver reads the floating pin as ON at power-up. Pins used by
    # the stimulation workflow are added automatically; list here anything that
    # must be safe even when no paradigm is loaded.
    stim_safe_pins: list = field(default_factory=lambda: [53])
    # Trigger-board pins held high from a recording's first trigger until its
    # triggers stop, and low otherwise: from boot, during a calibration and
    # while idle. A device that records on a TTL input, such as an audio
    # recorder, follows the recording through one. The sketch drives them low
    # before the serial handshake, as it does stim_safe_pins, and no stim
    # block may drive one. Empty: no gate.
    gate_pins: list = field(default_factory=list)
    # The trigger board's type, as arduino-cli names it (vendor:arch:board,
    # its FQBN). Every compile and upload of the sketch names it, so a board
    # other than the default is a profile edit. Only the Arduino Mega 2560,
    # the default, is tested; another board runs the sketch when its
    # arduino-cli core compiles it and it has the pins the profile names.
    board_fqbn: str = DEFAULT_BOARD_FQBN
    # The highest pin number the trigger board drives, the ceiling of the
    # stimulation pin check: a block on a higher pin compiles and drives
    # nothing, so Apply, Test and Record refuse it. The default is the Mega
    # 2560's, the only board tested. validate() refuses a value below 2 (pins
    # 0 and 1 are the serial link) or above stim_compiler.SKETCH_MAX_PIN (the
    # sketch stores a pin in 8 bits).
    board_max_pin: int = DEFAULT_BOARD_MAX_PIN
    # Calibration-only exposure/gain. The ChArUco board often needs far more
    # light than the experiment does, especially when the room is dimmed to
    # keep a wireless optostim receiver from triggering. Calibration can afford
    # it, because the calibration frame rate leaves a longer trigger period.
    # camera_manager.apply_exposure_gain() clamps the exposure to 90% of the
    # camera's exposure ceiling at the acquisition's frame rate (the backend's
    # exposure_ceiling_us) and logs `CLAMPED from ...` when it lowers a value.
    # These apply to calibration only; the recording values (the .pfs, or the
    # camera: block) are restored for recording, so a long calibration
    # exposure cannot reach a recording, where it would make the camera ignore
    # triggers.
    # calibration_exposure_us 0 keeps the recording exposure, and
    # calibration_gain_db -1 keeps the recording gain (0 dB is a real gain).
    calibration_exposure_us: float = 0.0
    calibration_gain_db: float = -1.0
    # Basler only: AcquisitionFrameRate written in trigger mode, or 0 to
    # disable the limiter. While triggered, the limiter still enforces a
    # minimum frame interval of exposure + 1/trigger_rate_limit, which sets the
    # exposure ceiling, and it paces each camera's readout onto the link.
    # validate() refuses a frame rate at or above it, because the camera would
    # ignore triggers. A flir profile refuses the field; FLIR pacing is
    # camera.flir.link_throughput_limit.
    trigger_rate_limit: float = 165.0
    # Camera settings for a backend with no settings file of its own (FLIR):
    # exposure, gain, trigger line, ROI offsets and the Spinnaker-only nodes.
    # Parsed by parse_camera_spec; required for flir and flir_sim, accepted
    # by sim, refused for basler, whose settings are the .pfs.
    camera: CameraSpec | None = None
    # Live tracking of one camera for closed-loop stimulation: the camera,
    # the tracker and how a tracked mouse becomes the zone state that the
    # Stimulation editor's zone blocks follow. Parsed by
    # parse_closed_loop_spec. None: no closed loop, and Record refuses a
    # paradigm with a zone block.
    closed_loop: ClosedLoopSpec | None = None
    # Worker processes the cameras are captured in; 0 captures in this
    # process. Cameras are dealt to workers contiguously by camera index.
    # Multi-process capture runs only on the real-time kick-out path, so
    # validate() refuses a nonzero value unless realtime_encode and
    # realtime_kick are both true.
    capture_processes: int = 0
    # How the NVENC encoder receives each frame; one of NVENC_UPLOAD_MODES.
    # "host" hands PyNvVideoCodec the ring slot, and PyNvVideoCodec copies it
    # to the GPU with the GIL held. "pinned" copies the frame into page-locked
    # memory without the GIL first. The default is "pinned" because the
    # GIL-held copy in "host" is what starves a capture thread until its
    # camera falls behind the others; "pinned" costs about 1 ms of CPU per
    # frame per camera, outside the GIL. An encoder that cannot get
    # page-locked memory or its CUDA context falls back to "host" on its own,
    # with a warning. No effect when the frames are encoded on the CPU.
    nvenc_upload: str = "pinned"
    # CUDA context the pinned upload path runs its encoders in; one of
    # NVENC_CONTEXT_MODES. "own" costs GPU memory per encoder. It applies to
    # nvenc_upload: pinned only, so validate() refuses "own" with "host".
    nvenc_context: str = "shared"
    # Where the camera triggers come from; one of TRIGGER_SOURCES. "board" is
    # Panopticon's trigger board on serial_port. "external" is a TTL source
    # the operator runs: Panopticon opens no serial port, arms every camera,
    # refuses the recording if a frame arrives before every camera is armed,
    # and asks the operator to start the source and, at the end, to stop it.
    # Stimulation runs on the board, so it is unavailable with "external",
    # and validate() refuses serial_port, trigger_pins and a non-empty
    # stim_safe_pins there: each names a board this mode never opens.
    trigger_source: str = "board"
    # How much the session log says; one of gui_app.logging_setup.LOG_LEVELS.
    # "normal" logs what every level logs: each line with its time and
    # thread, and the session header at launch and at each acquisition
    # start. "verbose" adds every camera setting written with the value read
    # back, each acquisition state transition, and the per-camera summary at
    # stop. "debug" adds more cold-path detail, such as every .pfs feature
    # read back. No level logs anything per frame or makes a capture thread
    # wait for the disk, so the level can be raised without costing frames.
    log_level: str = DEFAULT_LOG_LEVEL

    #: The keys the profile file sets, recorded by ``load``. A dataclass
    #: default cannot tell a key the file left out from one it set to the
    #: default value, and the backend-aware refusals in ``validate`` need that
    #: difference: ``trigger_rate_limit: 165`` in a flir profile is refused,
    #: an absent one is not. A profile built in code has none, and ``validate``
    #: then treats a field as set when it differs from its default.
    _explicit: typing.ClassVar[frozenset] = frozenset()

    # ------------------------------------------------------------------ load
    @classmethod
    def load(cls, path: Path) -> "RigProfile":
        """Read a profile YAML into a RigProfile, or raise ProfileError.

        Every key must be a field of this class, every value is coerced to the
        field's declared type, and the result is validated (``validate``)
        before it is returned. Refusing here, in the loader, is what keeps a
        misconfiguration out of the Qt slots that start an acquisition: a bad
        profile is a dialog at load time, not a traceback or a silently
        degraded recording later.
        """
        path = Path(path)
        try:
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise ProfileError(f"{path.name}: not valid YAML: {e}") from None
        except (OSError, UnicodeDecodeError) as e:
            raise ProfileError(f"{path.name}: cannot be read: {e}") from None
        if data is None:
            # An empty file is a mistake, not a request for every default:
            # a profile that ran the rig entirely on code defaults would
            # look valid while describing no rig at all.
            raise ProfileError(f"{path.name}: the profile file is empty")
        if not isinstance(data, dict):
            raise ProfileError(
                f"{path.name}: expected a mapping of profile fields at the top "
                f"level, got {type(data).__name__}")

        known = {f.name: f for f in dataclasses.fields(cls)}
        # Keys are stringified before sorting: YAML types an unquoted key
        # (``1:``, ``yes:``), and sorting a str against an int raises a
        # TypeError that would escape the ProfileError contract.
        unknown = sorted(str(k) for k in set(data) - set(known))
        if unknown:
            raise ProfileError(
                f"{path.name}: unknown profile field(s) {unknown}. Fields a "
                f"profile may set: {sorted(known)}")

        kwargs = {}
        for key, raw in data.items():
            if key == "camera":
                continue
            try:
                kwargs[key] = _coerce_field(known[key], raw)
            except (TypeError, ValueError) as e:
                raise ProfileError(f"{path.name}: field {key!r}: {e}") from None
        # The camera: block is parsed after camera_backend, because whether
        # the backend takes a block at all decides the first refusal. Its
        # messages already start with the key path (camera.trigger.line), so
        # only the file name is prefixed.
        if "camera" in data:
            backend = kwargs.get(
                "camera_backend", known["camera_backend"].default)
            try:
                kwargs["camera"] = _coerce_field(known["camera"],
                                                 data["camera"], backend)
            except (TypeError, ValueError) as e:
                raise ProfileError(f"{path.name}: {e}") from None
        if "name" not in kwargs:
            kwargs["name"] = path.stem
        for key in _PATH_FIELDS:
            if key in kwargs:
                kwargs[key] = _resolve_path(kwargs[key])
        if "collect_dirs" in kwargs:
            kwargs["collect_dirs"] = [_resolve_path(d) if d else d
                                      for d in kwargs["collect_dirs"]]
        loop = kwargs.get("closed_loop")
        if loop is not None:
            kwargs["closed_loop"] = dataclasses.replace(
                loop,
                model=_resolve_path(loop.model) if loop.model else loop.model,
                python=_resolve_path(loop.python) if loop.python else loop.python,
                engine_cache=(_resolve_path(loop.engine_cache)
                              if loop.engine_cache else loop.engine_cache),
                pose_rules=(_resolve_path(loop.pose_rules)
                            if loop.pose_rules else loop.pose_rules))
        if "metadata_defaults" in kwargs:
            merged = _default_metadata()
            merged.update(kwargs["metadata_defaults"])
            kwargs["metadata_defaults"] = merged

        profile = cls(**kwargs)
        profile._explicit = frozenset(str(k) for k in data)
        try:
            profile.validate()
        except ValueError as e:
            raise ProfileError(f"{path.name}: {e}") from None
        return profile

    def validate(self) -> None:
        """Raise ValueError on a combination of values the rig cannot run.

        These are the checks whose failure would otherwise be silent on the
        rig: a driver typo that lands on pylon's default, a trigger on the
        serial link or on the laser pin, a frame rate the camera's own rate
        limiter would make it skip triggers at, a quality the encoder clamps,
        a pool too shallow for the kick-out depth, or a field that belongs to
        another camera vendor. Paths are not checked here (a profile must load
        on a machine that lacks them); ``settings_ready`` checks them before
        the cameras open.
        """
        self._validate_backend()
        self._validate_trigger_source()
        if self.gige_driver not in GIGE_DRIVERS:
            raise ValueError(
                f"gige_driver {self.gige_driver!r} is not one of "
                f"{list(GIGE_DRIVERS)}; an unknown name would fall through to "
                f"pylon's default driver")
        if self.encoder not in ENCODERS:
            raise ValueError(
                f"encoder {self.encoder!r} is not one of {list(ENCODERS)}")

        pins = set(self.trigger_pins)
        on_serial = sorted(pins & set(RESERVED_SERIAL_PINS))
        if on_serial:
            raise ValueError(
                f"trigger_pins {on_serial} are the Serial0 link the trigger "
                f"board handshakes over; a camera trigger there severs it")
        on_stim = sorted(pins & set(self.stim_safe_pins))
        if on_stim:
            raise ValueError(
                f"trigger_pins {on_stim} are also in stim_safe_pins; a camera "
                f"trigger there would drive the stimulation output at the "
                f"frame rate")
        if len(pins) != len(self.trigger_pins):
            raise ValueError(f"trigger_pins {self.trigger_pins} lists a pin twice")
        # arduino-cli refuses a malformed board name at every compile, which
        # an operator first meets as a failed Apply or a failed launch flash.
        if not (isinstance(self.board_fqbn, str)
                and _FQBN.fullmatch(self.board_fqbn)):
            raise ValueError(
                f"board_fqbn {self.board_fqbn!r} is not an arduino-cli board "
                f"name: it takes the form vendor:arch:board, such as "
                f"{DEFAULT_BOARD_FQBN}")
        if not 2 <= self.board_max_pin <= SKETCH_MAX_PIN:
            raise ValueError(
                f"board_max_pin {self.board_max_pin} must be from 2 to "
                f"{SKETCH_MAX_PIN}: pins 0 and 1 are the board's serial link, "
                f"and the sketch stores a pin number in 8 bits")
        self._validate_gate_pins()

        limit = float(self.trigger_rate_limit)
        if limit < 0:
            raise ValueError("trigger_rate_limit must be 0 (off) or positive")
        for label, fps in (("frame_rate", self.frame_rate),
                           ("calibration_frame_rate", self.calibration_frame_rate)):
            if fps <= 0:
                raise ValueError(f"{label} must be positive, got {fps}")
            # The camera's rate limiter enforces a minimum frame interval of
            # 1/limit, so a trigger period at or under it is ignored by the
            # camera: no frame, no block ID consumed, and blockids.npy stays
            # contiguous while the videos drift. Refuse rather than record it.
            # Only a backend with that limiter has the rule; a FLIR camera's
            # limits are checked against the camera at open.
            if (self.camera_backend in _LIMITER_BACKENDS
                    and limit and fps >= limit):
                raise ValueError(
                    f"{label} {fps} >= trigger_rate_limit {limit:g}: the "
                    f"camera would skip triggers")

        for label, value in (("frame_width", self.frame_width),
                             ("frame_height", self.frame_height),
                             ("kick_max_lag", self.kick_max_lag),
                             ("max_num_buffer", self.max_num_buffer),
                             ("encode_parallel", self.encode_parallel)):
            if value <= 0:
                raise ValueError(f"{label} must be positive, got {value}")
        # NV12 stores its chroma at half resolution in both directions, so an
        # odd size cannot be encoded. On a camera that takes its ROI from the
        # profile the odd size would reach the camera and fail only at Record.
        for label, value in (("frame_width", self.frame_width),
                             ("frame_height", self.frame_height)):
            if value % 2:
                raise ValueError(
                    f"{label} {value} must be even: the NV12 frames the "
                    f"encoders take have half-resolution chroma, so an odd "
                    f"size cannot be encoded")
        lo, hi = QUALITY_RANGE
        if not lo <= self.quality <= hi:
            raise ValueError(
                f"quality {self.quality} is outside {lo}..{hi}, the H.264 QP "
                f"range the encoders take; lower values give higher quality "
                f"and larger files")
        # While the coordinator waits for a lagging camera, that camera's
        # backlog waits in its driver pool, so a pool shallower than the
        # kick-out depth runs dry first and loses frames the coordinator would
        # have released.
        if (self.realtime_encode and self.realtime_kick
                and self.max_num_buffer < self.kick_max_lag):
            raise ValueError(
                f"max_num_buffer {self.max_num_buffer} is below kick_max_lag "
                f"{self.kick_max_lag}. In kick-out mode a lagging camera's "
                f"backlog waits in the driver pool, so a pool shallower than "
                f"kick_max_lag loses frames the coordinator would have waited "
                f"for. Raise max_num_buffer or lower kick_max_lag.")
        cal = self.calibration_exposure_us
        if not (math.isfinite(cal) and cal >= 0):
            raise ValueError(
                f"calibration_exposure_us {cal:g} must be 0 (keep the "
                f"recording exposure) or a positive number of microseconds")
        # The coverage display's graph and view-quality thresholds. A value
        # no camera can reach keeps READY from ever showing.
        for key, hi in (("calibration_min_connectivity", math.inf),
                        ("calibration_min_fill_cells", 16),
                        ("calibration_min_board_size", 1.0),
                        ("calibration_min_tilt_deg", 89.0)):
            v = getattr(self, key)
            if not (math.isfinite(v) and 0 <= v <= hi):
                span = "0 or more" if hi == math.inf else f"0 to {hi:g}"
                raise ValueError(
                    f"{key} {v:g} is outside {span}; 0 turns the test off")
        margin = self.thermal_warn_margin_c
        if not (math.isfinite(margin) and margin > 0):
            raise ValueError(
                f"thermal_warn_margin_c {margin:g} must be a positive number "
                f"of degrees C: the thermal warning starts this far below the "
                f"shutdown temperature each camera reports")
        if self.log_level not in LOG_LEVELS:
            raise ValueError(
                f"log_level {self.log_level!r} is not one of "
                f"{list(LOG_LEVELS)}")
        if self.nvenc_upload not in NVENC_UPLOAD_MODES:
            raise ValueError(
                f"nvenc_upload {self.nvenc_upload!r} is not one of "
                f"{list(NVENC_UPLOAD_MODES)}")
        if self.nvenc_context not in NVENC_CONTEXT_MODES:
            raise ValueError(
                f"nvenc_context {self.nvenc_context!r} is not one of "
                f"{list(NVENC_CONTEXT_MODES)}")
        if self.nvenc_context != "shared" and self.nvenc_upload != "pinned":
            raise ValueError(
                f"nvenc_context {self.nvenc_context!r} chooses the CUDA "
                f"context of the pinned upload path, so it has no effect with "
                f"nvenc_upload {self.nvenc_upload!r}. Set nvenc_upload: "
                f"pinned, or remove nvenc_context.")
        if self.n_cameras < 0:
            raise ValueError("n_cameras must be 0 (unchecked) or positive")
        if self.camera_serials is not None:
            if not self.camera_serials:
                raise ValueError(
                    "camera_serials is empty; omit it to name cameras by "
                    "enumeration order")
            if not all(isinstance(s, str) and s for s in self.camera_serials):
                raise ValueError(
                    f"camera_serials {self.camera_serials} must be non-empty "
                    f"strings, as the backend reports them")
            if len(set(self.camera_serials)) != len(self.camera_serials):
                raise ValueError(f"camera_serials {self.camera_serials} lists "
                                 f"a serial twice")
            # cam{i+1} is entry i of the list. Ascending (string) order is the
            # order the backend enumerates in, so the list names every camera
            # as the rig names it without the list, and a calibration taken
            # with or without it attaches to the same physical cameras.
            if self.camera_serials != sorted(self.camera_serials):
                raise ValueError(
                    f"camera_serials {self.camera_serials} is not in ascending "
                    f"order. cam1..camN are named by position in this list, "
                    f"and ascending order keeps those names the same as the "
                    f"serial order the cameras enumerate in without it, so "
                    f"list them as {sorted(self.camera_serials)}")
            if self.n_cameras and self.n_cameras != len(self.camera_serials):
                raise ValueError(
                    f"n_cameras {self.n_cameras} disagrees with the "
                    f"{len(self.camera_serials)} entries in camera_serials")
        self._validate_capture_processes()
        pct = self.gev_bandwidth_reserve_pct
        if pct is not None and not 0 <= pct <= 100:
            raise ValueError(
                f"gev_bandwidth_reserve_pct {pct} must be within 0..100")
        accum = self.gev_bandwidth_reserve_accum
        if accum is not None and accum < 0:
            raise ValueError(
                f"gev_bandwidth_reserve_accum {accum} must be non-negative")
        bad_meta = sorted(set(self.metadata_defaults) - set(METADATA_DEFAULT_KEYS))
        if bad_meta:
            raise ValueError(
                f"metadata_defaults keys {bad_meta} are not session metadata "
                f"fields; allowed: {list(METADATA_DEFAULT_KEYS)}")
        self._validate_camera()
        self._validate_collect_dirs()
        self._validate_closed_loop()

    # -------------------------------------------------- validation helpers
    def _given(self, name: str) -> bool:
        """True when the profile sets field ``name``: the key is in the file
        it was loaded from, or its value differs from the code default."""
        if name in self._explicit:
            return True
        f = type(self).__dataclass_fields__[name]
        default = (f.default_factory() if f.default is dataclasses.MISSING
                   else f.default)
        return getattr(self, name) != default

    def _validate_backend(self) -> None:
        """The backend name, and the fields that belong to another vendor.

        A flir profile refuses each Basler-only field it sets, with the FLIR
        equivalent in the message. Ignoring them instead would leave a
        profile that reads as configuring a limiter, a receive driver or a
        bandwidth reserve that no camera applies.
        """
        backend = self.camera_backend
        if not isinstance(backend, str) or not backend:
            raise ValueError("camera_backend must be a non-empty backend name")
        if backend not in KNOWN_BACKENDS:
            raise ValueError(
                f"camera_backend {backend!r} is not a known backend. Known "
                f"backends: {', '.join(KNOWN_BACKENDS)}. A new one is a "
                f"module in gui_app/backends/, registered in KNOWN_BACKENDS.")
        if backend not in _CAMERA_BLOCK_REQUIRED:
            return
        if self.pfs_path:
            raise ValueError(
                f"pfs_path is a Basler pylon feature file; a {backend} profile "
                f"describes its cameras in the camera: block. Remove pfs_path.")
        if self._given("trigger_rate_limit"):
            raise ValueError(
                "trigger_rate_limit sets a Basler camera's "
                "AcquisitionFrameRate limiter, which FLIR cameras do not "
                "have. FLIR pacing is camera.flir.link_throughput_limit (and "
                "packet_delay on GigE). Remove trigger_rate_limit.")
        if self._given("gige_driver") and self.gige_driver != "auto":
            raise ValueError(
                f"gige_driver chooses the pylon GigE driver; on FLIR the "
                f"equivalent is camera.flir.stream_mode "
                f"({', '.join(FLIR_STREAM_MODES)}). Remove gige_driver.")
        for name, node in (("gev_bandwidth_reserve_pct", "GevSCBWR"),
                           ("gev_bandwidth_reserve_accum", "GevSCBWRA")):
            if getattr(self, name) is not None:
                raise ValueError(
                    f"{name} is a Basler GigE node ({node}); FLIR cameras "
                    f"have no equivalent. Remove it.")

    def _validate_trigger_source(self) -> None:
        """The trigger source, and the board fields an external source leaves
        unused.

        With an external source Panopticon opens no serial port, so it can
        neither clear a board's stimulation sketch at launch nor stand the
        board down at quit. A profile that still names the board's port, its
        trigger pins, its stimulation pins or its type reads as if Panopticon
        did both, so each is refused with what to do instead. A stim_safe_pins the file
        leaves out is not refused: its code default names no board the
        profile describes.
        """
        src = self.trigger_source
        if src not in TRIGGER_SOURCES:
            raise ValueError(
                f"trigger_source {src!r} is not one of {list(TRIGGER_SOURCES)}")
        if src != "external":
            return
        if self.serial_port:
            raise ValueError(
                f"serial_port {self.serial_port!r} names Panopticon's trigger "
                f"board, but trigger_source is external, so Panopticon opens "
                f"no serial port. It will not clear that board's stimulation "
                f"sketch at launch or stop the board at quit. Remove "
                f"serial_port and disconnect the board, or set "
                f"trigger_source: board.")
        if self._given("trigger_pins"):
            raise ValueError(
                "trigger_pins lists the trigger board's output pins, but "
                "trigger_source is external: your own source drives the "
                "cameras' trigger inputs. Remove trigger_pins.")
        if self.stim_safe_pins and self._given("stim_safe_pins"):
            raise ValueError(
                f"stim_safe_pins {self.stim_safe_pins} are pins the trigger "
                f"board holds low for a stimulator, but trigger_source is "
                f"external and Panopticon never opens the board, so nothing "
                f"holds them low. Stimulation needs trigger_source: board. "
                f"Remove stim_safe_pins, or set it to [].")
        for key in ("board_fqbn", "board_max_pin"):
            if self._given(key):
                raise ValueError(
                    f"{key} describes Panopticon's trigger board, but "
                    f"trigger_source is external, so Panopticon never "
                    f"compiles or flashes a board. Remove {key}.")
        if self.gate_pins:
            raise ValueError(
                f"gate_pins {self.gate_pins} are trigger-board pins held "
                f"high during a recording, but trigger_source is external, "
                f"so Panopticon never opens the board and nothing drives "
                f"them. Take the gate from your own trigger source, and "
                f"remove gate_pins.")

    def _validate_gate_pins(self) -> None:
        """The gate pins: each a pin the sketch can hold as the gate.

        stim_compiler.gate_pin_problems() is the compiler's own check, so the
        loader and the compile refuse the same pins. A pin may also be in
        stim_safe_pins: both hold it low at boot, and no stim block may drive
        a gate pin.
        """
        bad = gate_pin_problems(self.gate_pins, self.trigger_pins,
                                self.board_max_pin)
        if bad:
            detail = "; ".join(f"pin {p} is {why}" for p, why in bad)
            raise ValueError(
                f"gate_pins {self.gate_pins}: {detail}. A gate pin is a "
                f"board output of its own, from 2 to board_max_pin "
                f"{self.board_max_pin}.")

    def _validate_closed_loop(self) -> None:
        """The closed_loop block against the rest of the profile: the trigger
        board that carries the zones is Panopticon's."""
        loop = self.closed_loop
        if loop is None:
            return
        if self.trigger_source != "board":
            raise ValueError(
                f"closed_loop is set, but trigger_source is "
                f"{self.trigger_source}: the zone reaches the stimulation "
                f"through Panopticon's trigger board, which an external "
                f"source replaces. Remove closed_loop, or use "
                f"trigger_source: board.")

    def _validate_collect_dirs(self) -> None:
        """The collected folders: named, distinct, and outside the sessions.

        Each folder's files land in the recording folder under the folder's
        own name, so two folders with one name would mix, and a camera's
        name (cam1) would mix with that camera's files. A folder that holds
        output_dir would hold every session, the new recording included.
        """
        wait = self.collect_wait_s
        if not (math.isfinite(wait) and wait >= 0):
            raise ValueError(
                f"collect_wait_s {wait:g} must be 0 or a positive number of "
                f"seconds")
        seen = {}
        for raw in self.collect_dirs:
            if not raw or not raw.strip():
                raise ValueError("collect_dirs lists an empty folder name")
            path = Path(raw)
            name = path.name
            if not name:
                raise ValueError(
                    f"collect_dirs {raw!r} names a drive, not a folder: its "
                    f"files would land in the recording folder with no "
                    f"folder name to keep them apart")
            if _RECORDING_SUBFOLDER.fullmatch(name):
                raise ValueError(
                    f"collect_dirs {raw!r}: its files would go in the "
                    f"recording's {name} folder, beside that camera's video. "
                    f"Rename the folder.")
            key = name.lower()
            if key in seen:
                raise ValueError(
                    f"collect_dirs {seen[key]!r} and {raw!r} share the name "
                    f"{name}, so their files would mix in the recording's "
                    f"{name} folder")
            seen[key] = raw
            if self.output_dir and is_within(Path(self.output_dir), path):
                raise ValueError(
                    f"collect_dirs {raw!r} holds output_dir "
                    f"{self.output_dir!r}, so every session, the new "
                    f"recording included, is in it. Collect from a folder of "
                    f"its own.")

    def _validate_capture_processes(self) -> None:
        n = self.capture_processes
        if n < 0:
            raise ValueError(
                f"capture_processes {n} must be 0 (capture in this process) "
                f"or a positive number of worker processes")
        if not n:
            return
        count = self.n_cameras or len(self.camera_serials or ())
        if count and n > count:
            raise ValueError(
                f"capture_processes {n} is more than the {count} cameras the "
                f"profile expects (n_cameras); each worker needs a camera")
        if not (self.realtime_encode and self.realtime_kick):
            raise ValueError(
                f"capture_processes {n} needs realtime_encode: true and "
                f"realtime_kick: true, because multi-process capture runs only "
                f"on the real-time kick-out path. Turn both on, or set "
                f"capture_processes: 0.")

    def _validate_camera(self) -> None:
        """The camera: block against the backend and the other fields."""
        backend = self.camera_backend
        spec = self.camera
        if spec is None:
            if backend in _CAMERA_BLOCK_REQUIRED:
                raise ValueError(
                    f"camera block is required for camera_backend {backend}: "
                    f"FLIR cameras have no .pfs, so the recording exposure, "
                    f"gain and trigger line must be written in a camera: "
                    f"block. profiles/templates/ has examples.")
            return
        if backend not in _CAMERA_BLOCK_BACKENDS:
            raise ValueError(_block_refused_message(backend))
        period_us = 1e6 / self.frame_rate
        exposures = [("camera.exposure_us", spec.exposure_us)]
        exposures += [(f"camera.per_camera[{s!r}].exposure_us", o.exposure_us)
                      for s, o in spec.per_camera if o.exposure_us is not None]
        for where, us in exposures:
            if us >= period_us:
                raise ValueError(
                    f"{where} {us:g} cannot fit a frame_rate {self.frame_rate} "
                    f"trigger period ({period_us:g} us). Lower the exposure "
                    f"or the frame rate.")
        if spec.per_camera:
            if self.camera_serials is None:
                raise ValueError(
                    "camera.per_camera names cameras by serial, so the profile "
                    "must list them in camera_serials.")
            listed = set(self.camera_serials)
            for serial, _ in spec.per_camera:
                if serial not in listed:
                    raise ValueError(f"camera.per_camera key {serial!r} is not "
                                     f"in camera_serials.")

    def settings_ready(self) -> str | None:
        """Why this profile cannot open its cameras yet, or None when it can.

        ``validate`` checks what the file says; this checks what it points
        at, which can change between loading a profile and opening its
        cameras: a .pfs deleted or never copied, an SDK folder moved. Callers
        show the text in a dialog and do not open. A basler profile needs its
        .pfs; a flir profile needs its camera: block and, when it names one,
        its camera.flir.sdk_dir; the simulated backends need nothing.
        """
        why = skeleton_problem(self.skeleton)
        if why:
            return why
        backend = self.camera_backend
        if backend in _PFS_BACKENDS:
            pfs = self.pfs_path
            if not pfs or not Path(pfs).exists():
                return (f"The profile's camera settings file is missing:\n"
                        f"{pfs or '(not set)'}\n\nSet pfs_path in the profile "
                        f"YAML to a file in configs/.")
            return None
        if backend in _CAMERA_BLOCK_REQUIRED:
            if self.camera is None:
                return (f"The profile has no camera: block. A {backend} "
                        f"profile states each camera's exposure, gain and "
                        f"trigger line there; profiles/templates/ has "
                        f"examples.")
            sdk = self.camera.flir.sdk_dir
            if backend == "flir" and sdk and not Path(sdk).is_dir():
                return (f"camera.flir.sdk_dir is not a folder:\n{sdk}\n\n"
                        f"Point it at the Spinnaker SDK folder that holds the "
                        f"Spinnaker C library, or remove it to search the "
                        f"default install locations.")
            return None
        if backend in KNOWN_BACKENDS:
            return None
        return (f"camera_backend {backend!r} is not a known backend. Known "
                f"backends: {', '.join(KNOWN_BACKENDS)}.")

    @staticmethod
    def list_profiles() -> list[Path]:
        """The profiles the dropdown offers: ``profiles/*.yaml`` only.

        ``profiles/templates/`` is not listed. Its files are examples with
        placeholder serials, meant to be copied into ``profiles/`` and edited,
        so none of them can be selected and run as it stands.
        """
        if not PROFILES_DIR.exists():
            return []
        return sorted(PROFILES_DIR.glob("*.yaml"))


# ----------------------------------------------------------------- coercion
def is_within(path, folder) -> bool:
    """True when ``path`` is ``folder`` or inside it, compared as Windows
    compares paths: absolute, and case-blind."""
    p = os.path.normcase(os.path.abspath(path))
    f = os.path.normcase(os.path.abspath(folder))
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def _resolve_path(raw: str) -> str:
    if not raw:
        return ""
    p = Path(raw)
    if not p.is_absolute():
        p = REPO_ROOT / p
    return str(p)


def _optional_inner(tp):
    """For ``X | None`` return X; for anything else return None."""
    if isinstance(tp, types.UnionType) or typing.get_origin(tp) is typing.Union:
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return None


def _coerce_scalar(tp, value):
    """Coerce one YAML scalar to ``tp`` (int, float, bool or str).

    YAML already types unquoted values, so a mismatch is almost always a typo
    (a quoted "100", ``yes`` for a number). Ints accept an integral float or a
    digit string but never a bool; bools accept the YAML spellings only; a
    string never silently swallows a list or mapping.
    """
    if tp is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("true", "yes", "on"):
                return True
            if low in ("false", "no", "off"):
                return False
        raise TypeError(f"expected true/false, got {value!r}")
    if tp is int:
        if isinstance(value, bool):
            raise TypeError(f"expected an integer, got {value!r}")
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            return int(value.strip())
        raise TypeError(f"expected an integer, got {value!r}")
    if tp is float:
        if isinstance(value, bool):
            raise TypeError(f"expected a number, got {value!r}")
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                pass
        raise TypeError(f"expected a number, got {value!r}")
    if tp is str:
        if isinstance(value, (list, dict)):
            raise TypeError(f"expected text, got {type(value).__name__}")
        return "" if value is None else str(value)
    return value


def _coerce_serial(value):
    """One camera serial: a non-empty quoted string, exactly as YAML read it.

    A bare number is refused rather than stringified. YAML 1.1 reads an
    unquoted leading-zero number as octal, so ``01234567`` loads as 342391;
    stringifying it would let the profile validate and leave open_all to
    report a serial that never existed as "did not enumerate", with no hint
    that the YAML was at fault.
    """
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"camera serials must be quoted strings, got {value!r}")
    return value.strip()


def _coerce_field(f: dataclasses.Field, value, backend: str | None = None):
    """Coerce a YAML value to the declared type of dataclass field ``f``.

    ``camera`` is parsed by ``parse_camera_spec``, which needs the profile's
    camera_backend: the generic mapping branch below would turn every value
    of the block into text.
    """
    if f.name == "camera":
        return parse_camera_spec(value, backend or "")
    if f.name == "closed_loop":
        return parse_closed_loop_spec(value)
    tp = f.type
    inner = _optional_inner(tp)
    if inner is not None:
        if value is None:
            return None
        tp = inner
    if tp is list:
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"expected a list, got {value!r}")
        if f.name == "camera_serials":
            return [_coerce_serial(v) for v in value]
        elem = _LIST_ELEMENT_TYPES.get(f.name)
        if elem is None:
            return list(value)
        return [_coerce_scalar(elem, v) for v in value]
    if tp is dict:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise TypeError(f"expected a mapping, got {value!r}")
        return {str(k): _coerce_scalar(str, v) for k, v in value.items()}
    if value is None:
        raise TypeError("value is empty; remove the key to keep the default")
    return _coerce_scalar(tp, value)


# --------------------------------------------------------- path components
#: Characters that cannot appear in a directory name on Windows, plus the two
#: path separators. Any of them in a session field would either fail mkdir
#: inside a Qt slot or, for the separators, silently nest or escape the data
#: directory.
_BAD_COMPONENT_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
#: Device names Windows reserves regardless of extension; a directory so named
#: cannot be created or, worse, aliases the device.
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)})
#: Upper bound on one path component. Session paths nest five levels under the
#: data directory and Windows limits the whole path, so a runaway field must
#: fail here rather than at the deepest mkdir.
MAX_COMPONENT_LEN = 80


def validate_path_component(value: str, label: str) -> str:
    """Return ``value`` stripped, or raise ValueError naming ``label``.

    Session fields typed into the sidebar become directory names and mp4
    filenames, so a value that pathlib would treat as anything but a single
    plain component is refused: separators, '.'/'..', Windows-reserved
    characters and device names, control characters, and a trailing dot or
    space (which Windows strips, making the name differ from what was typed).
    """
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text, got {type(value).__name__}")
    s = value.strip()
    if not s:
        raise ValueError(f"{label} is empty")
    if s in (".", ".."):
        raise ValueError(f"{label} {s!r} is a directory reference, not a name")
    bad = sorted(set(_BAD_COMPONENT_CHARS.findall(s)))
    if bad:
        shown = ", ".join(repr(c) for c in bad)
        raise ValueError(f"{label} {s!r} contains {shown}, which cannot be "
                         f"part of a folder name")
    if s[-1] in ". ":
        raise ValueError(f"{label} {s!r} ends with a dot or space")
    if s.split(".")[0].upper() in _RESERVED_NAMES:
        raise ValueError(f"{label} {s!r} is a reserved device name on Windows")
    if len(s) > MAX_COMPONENT_LEN:
        raise ValueError(f"{label} is {len(s)} characters; the limit is "
                         f"{MAX_COMPONENT_LEN}")
    return s


def validate_session_date(value: str) -> str:
    """Return ``value`` stripped if it is a YYYYMMDD date, else raise ValueError.

    The date is the first directory level under the data directory and the
    prefix of every mp4 name, so it must be a real calendar date in the one
    layout the post-hoc tools glob for.
    """
    s = validate_path_component(value, "date")
    # strptime accepts a 7-digit "2026918", so the width is checked explicitly.
    if len(s) != 8 or not s.isdigit():
        raise ValueError(f"date {s!r} is not eight digits (YYYYMMDD)")
    try:
        datetime.strptime(s, "%Y%m%d")
    except ValueError:
        raise ValueError(f"date {s!r} is not a YYYYMMDD calendar date") from None
    return s


def _environment_metadata() -> dict:
    """Host/GPU facts worth freezing into every recording.

    Cheap, entirely best-effort, and never allowed to break saving metadata:
    a session that failed to record its environment is still a session, but a
    session whose environment is unknown is much harder to explain later.
    """
    import platform
    import subprocess
    import sys

    env = {
        "host": platform.node(),
        "os": platform.platform(),
        "python": sys.version.split()[0],
    }
    try:
        # The child must not open a console window over the GUI under pythonw,
        # so it takes the same quiet launch kwargs every ffmpeg launch uses.
        try:
            from gui_app.ffmpeg_cmd import quiet_popen_kwargs
            quiet = quiet_popen_kwargs()
        except Exception:
            quiet = {}
        r = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=name,driver_version,memory.total",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10,
            stdin=subprocess.DEVNULL, **quiet)
        if r.returncode == 0 and r.stdout.strip():
            name, driver, mem = [x.strip() for x in
                                 r.stdout.strip().splitlines()[0].split(",")]
            env.update(gpu=name, gpu_driver=driver, gpu_memory=mem)
    except Exception:
        pass
    try:
        from gui_app import hardware_check
        # Cached from the acquisition preflight; do not probe again here.
        n = getattr(hardware_check, "_nvenc_sessions", None)
        if n is not None:
            env["nvenc_sessions_available"] = n
    except Exception:
        pass
    return env


def _camera_identity(camera_info, profile) -> dict:
    """camera_serials, camera_models and camera_backend for the metadata.

    The lists are in cam1..camN order, one entry per opened camera, with
    None where the backend did not report a value. The backend name is the
    one every camera reports, else the profile's.
    """
    backend = profile.camera_backend if profile is not None else None
    if camera_info is None:
        return dict(camera_serials=None, camera_models=None,
                    camera_backend=backend)
    infos = [info if isinstance(info, dict) else {} for info in camera_info]
    named = {info.get("backend") for info in infos if info.get("backend")}
    if len(named) == 1:
        backend = named.pop()
    return dict(camera_serials=[info.get("serial") for info in infos],
                camera_models=[info.get("model") for info in infos],
                camera_backend=backend)


METADATA_FILENAME = "session_metadata.json"

#: The skeleton's name in a recording's folder. LUC3D loads a .json whose
#: name holds "skeleton" from the root of the session folder it opens.
SKELETON_FILENAME = "skeleton.json"


def _skeleton_nodes(doc) -> int | None:
    """How many nodes a SLEAP node-link skeleton lists, or None when ``doc``
    is not one (a mapping with a ``nodes`` list and a ``links`` list)."""
    if (not isinstance(doc, dict) or not isinstance(doc.get("nodes"), list)
            or not isinstance(doc.get("links"), list)):
        return None
    return len(doc["nodes"])


def skeleton_problem(path: str) -> str | None:
    """Why the profile's skeleton cannot be used, or None (also when unset).

    RULE: a skeleton the profile names but cannot supply stops the cameras
    opening, like a missing .pfs. REASON: the file is written into every
    recording for LUC3D, and a typo that let the rig record would leave a
    day's sessions without one and nothing on screen to say so."""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return (f"The profile's skeleton file is missing:\n{path}\n\nSet "
                f"skeleton in the profile YAML to a file in skeletons/, or "
                f"leave it empty for no skeleton.")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"The profile's skeleton file cannot be read as JSON:\n{path}\n\n{e}"
    if _skeleton_nodes(doc) is None:
        return (f"The profile's skeleton file is not a SLEAP skeleton (a "
                f"mapping with nodes and links):\n{path}")
    return None


@dataclass
class SessionConfig:
    """One acquisition session: who, what, where, on which rig.

    RULE: rig facts live on ``profile`` and are read from there; this class
    mirrors none of them except the two frame rates ``rate_for`` resolves.
    REASON: two sources for one fact is how a session comes to be encoded at a
    geometry the cameras were never configured for, and a mirror drifts
    silently because nothing compares the copies. Nothing rig-specific is
    defaulted here.
    """
    date: str = ""
    mouse_1: str = ""
    mouse_2: str = ""
    assay: str = ""
    experimenter: str = ""
    cohort: str = ""
    cage: str = ""
    notes: str = ""

    base_data_dir: Path = Path("")
    #: The rig this session runs on. None only for a config built by hand.
    profile: RigProfile | None = None
    #: The two rates stay here because ``rate_for`` is a config method: an
    #: acquisition's fps is a property of what is being recorded, not only of
    #: the rig. Every other rig fact is read from ``profile``.
    frame_rate: int = 100
    calibration_frame_rate: int = 30
    #: Operator-facing camera names, cam1..camN, set from the OPENED camera
    #: set. Empty until then: a fixed count here would be a rig assumption
    #: outside the backend layer.
    camera_names: list = field(default_factory=list)
    #: Per-camera temperature readings taken at stop, or None if never read.
    #: Declared so save_metadata has a field to write, not a guessed attribute.
    camera_thermals: list | None = None

    def __post_init__(self):
        # Blank identity fields take placeholders so a quick test session can
        # start without typing. Nothing is refused here: a config is built
        # inside Qt slots from whatever the sidebar holds, and an exception
        # there aborts the slot with the toggle left ON. The path-component
        # checks live in validate(), which the entry point calls where it can
        # show a dialog and reset the toggles.
        self.date = str(self.date or "").strip() or datetime.now().strftime("%Y%m%d")
        self.mouse_1 = str(self.mouse_1 or "").strip() or "m1"
        self.mouse_2 = str(self.mouse_2 or "").strip() or "m2"
        # cohort and cage are metadata values only (session_dir is
        # base/date/mouse_1_mouse_2), so any text is kept as typed.
        for label in ("cohort", "cage", "assay", "experimenter"):
            setattr(self, label, str(getattr(self, label) or "").strip())
        if not isinstance(self.base_data_dir, Path):
            self.base_data_dir = Path(self.base_data_dir or "")

    def validate(self) -> "SessionConfig":
        """Raise ValueError if a field that becomes a path is not a plain
        component; return self otherwise.

        date, mouse_1 and mouse_2 form session_dir and the prefix of every mp4
        name, so each must be one plain directory component (and the date a
        YYYYMMDD calendar date) or the mkdir fails deep inside an acquisition,
        or worse, a separator nests or escapes the data directory. The
        contract for an entry point (acquisition start, snapshot, solve) is
        to call this before any directory is created and turn the ValueError
        into a dialog; a caller that skips it gets the mkdir failure, or the
        misplaced directory, that this exists to prevent.
        """
        self.date = validate_session_date(self.date)
        self.mouse_1 = validate_path_component(self.mouse_1, "mouse_1")
        self.mouse_2 = validate_path_component(self.mouse_2, "mouse_2")
        return self

    @classmethod
    def from_profile(cls, profile: RigProfile, **overrides) -> "SessionConfig":
        """A session on ``profile``. Metadata fields not given in
        ``overrides`` take the profile's ``metadata_defaults``."""
        defaults = dict(
            profile=profile,
            base_data_dir=Path(profile.output_dir) if profile.output_dir else Path(""),
            frame_rate=profile.frame_rate,
            calibration_frame_rate=profile.calibration_frame_rate,
        )
        for key in METADATA_DEFAULT_KEYS:
            if key in profile.metadata_defaults:
                defaults[key] = profile.metadata_defaults[key]
        defaults.update(overrides)
        return cls(**defaults)

    @property
    def session_id(self) -> str:
        return f"{self.mouse_1}_{self.mouse_2}"

    @property
    def session_dir(self) -> Path:
        return self.base_data_dir / self.date / self.session_id

    #: The folder a recording goes in, under session_dir: RECORDING_DIR_FORMAT
    #: with the session id, e.g. ``m1_m2_recording``.
    RECORDING_DIR_FORMAT = "{session_id}_recording"

    def video_dir(self, acq_type: str) -> Path:
        """The acquisition's folder in the session.

        RULE: a recording's folder carries the session id
        (``<mouse_1>_<mouse_2>_recording``); a calibration's is
        ``calibration``. REASON: the recording folder is what goes to LUC3D,
        which matches a session to a folder by the folder's name, so several
        recordings uploaded side by side each need a name of their own. The
        calibration folder keeps its fixed name, which the solve
        (1_calibrate.py) and the calibration copy look for."""
        if acq_type == "recording":
            return self.session_dir / self.RECORDING_DIR_FORMAT.format(
                session_id=self.session_id)
        return self.session_dir / acq_type

    def rate_for(self, acq_type: str) -> int:
        """Trigger/encode frame rate for an acquisition type."""
        return self.calibration_frame_rate if acq_type == "calibration" else self.frame_rate

    def metadata(self, acq_type: str | None = None, camera_info=None,
                 encoder: str | None = None,
                 capture_processes_used: int | None = None) -> dict:
        """The session_metadata.json contents for ``acq_type``.

        ``camera_info`` is the opened cameras in cam1..camN order, one dict
        each with ``serial``, ``model`` and ``backend``
        (``CameraManager.camera_info``). It becomes ``camera_serials``,
        ``camera_models`` and ``camera_backend``, the only record of which
        physical camera each name was: without it a camera swapped between a
        calibration and a recording leaves nothing on disk that shows the
        extrinsics now describe another camera. None writes None for the two
        lists, and the profile's camera_backend.

        ``encoder`` is the encoder actually installed for this acquisition
        (``nvenc``, ``x264`` or ``raw``), which can differ from the profile's
        ``encoder`` selection (``encoder_requested``): ``auto`` resolves at
        launch. None records that the caller did not say.

        ``capture_processes_used`` is how many worker processes captured the
        cameras (0: the calling process). The profile's ``capture_processes``
        is only a request, and the entry point decides what runs. None
        records that the caller did not say.
        """
        now = datetime.now()
        prof = self.profile
        # The GPU driver and the NVENC session count are recorded because both
        # are silent failure sources that move underneath a working rig: the
        # driver's concurrent-session cap changes across generations, and one
        # that drops below the camera count pushes cameras onto the raw
        # fallback. Without them in the metadata a session that breaks after a
        # driver update cannot be explained afterwards.
        meta = dict(
            date=self.date, session_id=self.session_id,
            mouse_1=self.mouse_1, mouse_2=self.mouse_2,
            assay=self.assay, cohort=self.cohort, cage=self.cage,
            experimenter=self.experimenter, notes=self.notes,
            rig=self.profile.name if self.profile else None,
            num_cameras=len(self.camera_names), camera_names=self.camera_names,
            frame_rate=self.frame_rate, calibration_frame_rate=self.calibration_frame_rate,
            # Read from the profile, which is what the cameras were actually
            # configured from. None for a config built without one.
            resolution=([self.profile.frame_width, self.profile.frame_height]
                        if self.profile else None),
            time_of_day=now.strftime("%H:%M:%S"),
            timestamp_iso=now.isoformat(),
            # Per-camera thermals, read at stop. Same rationale as the GPU
            # driver version above: it moves underneath a working rig and is
            # undiagnosable afterwards. `temp_max_c` is the one to read —
            # `temp_c` decays as soon as the load comes off.
            camera_thermals=self.camera_thermals,
            **_camera_identity(camera_info, prof),
            # The quality the encoders were given, so a post-hoc re-encode
            # (2_align.py, 0_encode.py) can match it instead of assuming the
            # code default.
            quality=prof.quality if prof else None,
            encoder=encoder,
            encoder_requested=prof.encoder if prof else None,
            # Profile fields whose effect is invisible in the videos, so the
            # file is the only place a session's setting can be read back.
            camera=(prof.camera.to_dict() if prof and prof.camera else None),
            capture_processes=prof.capture_processes if prof else None,
            capture_processes_used=capture_processes_used,
            thermal_warn_margin_c=prof.thermal_warn_margin_c if prof else None,
            nvenc_upload=prof.nvenc_upload if prof else None,
            nvenc_context=prof.nvenc_context if prof else None,
            # "external" means no board acked the rate: the profile's
            # frame_rate is assumed, and the block-ID rate check is the only
            # test of it.
            trigger_source=prof.trigger_source if prof else None,
            # The board pins a recording holds high from its first trigger to
            # its stop, for a device that records on them. A calibration
            # leaves them low.
            gate_pins=list(prof.gate_pins) if prof else None,
            # How much of this acquisition the session log (session.log)
            # holds, so a reader knows whether a missing line means the event
            # did not happen or the level did not log it.
            log_level=prof.log_level if prof else None,
            **_environment_metadata(),
        )
        if acq_type is not None:
            # Which acquisition this file describes, so a calibration's and a
            # recording's metadata are never mistaken for one another.
            meta["acq_type"] = acq_type
            meta["acq_fps"] = self.rate_for(acq_type)
        return meta

    def write_skeleton(self, acq_type: str) -> dict | None:
        """Copy the profile's skeleton into a recording's folder for LUC3D.

        Returns what session_metadata.json records about it (the source, the
        file written, its SHA-256 and node count), or None when there is
        nothing to write: not a recording, or no skeleton in the profile.
        Raises OSError or ValueError when the file cannot be read or is not a
        skeleton."""
        prof = self.profile
        if acq_type != "recording" or prof is None or not prof.skeleton:
            return None
        import hashlib
        src = Path(prof.skeleton)
        data = src.read_bytes()
        nodes = _skeleton_nodes(json.loads(data.decode("utf-8")))
        if nodes is None:
            raise ValueError(f"{src} is not a SLEAP skeleton")
        target = self.video_dir(acq_type)
        target.mkdir(parents=True, exist_ok=True)
        (target / SKELETON_FILENAME).write_bytes(data)
        return {"source": str(src), "file": SKELETON_FILENAME,
                "sha256": hashlib.sha256(data).hexdigest(), "nodes": nodes}

    def save_metadata(self, acq_type: str | None = None, camera_info=None,
                      encoder: str | None = None,
                      capture_processes_used: int | None = None) -> Path:
        """Write session_metadata.json and return its path.

        ``camera_info``, ``encoder`` and ``capture_processes_used`` go to
        ``metadata``.

        With ``acq_type`` the file goes into ``video_dir(acq_type)``, beside
        the videos it describes, so a calibration and a recording in the same
        session each keep their own timestamp, thermals and environment. A
        session-level copy is written only when none exists yet, for readers
        that look there; it is never overwritten, so it describes the first
        acquisition of the session rather than whichever ran last. Without
        ``acq_type`` only the session-level file is written and overwritten,
        which is the older layout.
        """
        meta = self.metadata(acq_type, camera_info=camera_info,
                             encoder=encoder,
                             capture_processes_used=capture_processes_used)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        session_copy = self.session_dir / METADATA_FILENAME
        if acq_type is None:
            with open(session_copy, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)
            return session_copy
        target_dir = self.video_dir(acq_type)
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / METADATA_FILENAME
        with open(path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
        if not session_copy.exists():
            with open(session_copy, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)
        return path
