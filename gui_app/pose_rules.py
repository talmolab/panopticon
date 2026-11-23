"""Pose rules: which tracked animals count for a zone.

A zone turns on once an animal has counted for it in enter_updates tracked
frames in a row, and off once none has for leave_updates
(closed_loop.ZoneLogic). Whether an animal counts is the zone's pose rule: a
function of the animal and the zone that returns True or False. The default,
"Body centre in zone", counts an animal whose centroid lies in one of the
zone's shapes, which is what every zone did before pose rules. A rule can
read the animal's keypoints when the tracker's model is a top-down pose
model, so a zone can count only an animal in a given pose.

Rules beyond the built-in ones live in the Python file that the profile's
``closed_loop.pose_rules`` names:

    from gui_app.pose_rules import pose_rule, distance

    @pose_rule("Stretched out in zone", nodes=("nose", "tti"))
    def stretched(animal, zone):
        nose, tail = animal.point("nose"), animal.point("tti")
        return (zone.contains(animal.x, animal.y)
                and distance(nose, tail) > 120)

``nodes`` names the keypoints the rule reads, and Record refuses a zone
whose rule reads a node the model does not give. ``animal.point()`` is None
for a node the model did not find in this frame. The helpers give NaN for a
missing point, and NaN compares False with every number, so a rule that
compares a helper's result says False when a point it needs is missing.

A rule runs on the closed loop's thread, for every confident animal in every
tracked frame of its zone's camera, so it has to be quick (well under a
millisecond) and must never wait on anything. A rule that raises counts that
animal out, and the recording's warnings say how often it happened.

``read_recording`` gives a closed-loop recording's tracked frames back as
Animals, so a rule can be tried on recordings before it runs live.

Nothing here imports Qt.
"""
import csv
import importlib.util
import json
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

#: The rule a zone follows when it names none.
DEFAULT_RULE = "Body centre in zone"
#: The keypoints a recording keeps, beside closed_loop.csv.
CLOSED_LOOP_POSES = "closed_loop_poses.npz"


# ------------------------------------------------------------------ animals
@dataclass
class Animal:
    """One animal the tracker found in a frame: its centroid and the
    centroid's confidence, in the camera's full-resolution pixels, and its
    keypoints by node name when the model gives them. A node the model did
    not find in this frame is left out of ``keypoints``."""
    x: float
    y: float
    confidence: float
    keypoints: dict = field(default_factory=dict)

    def point(self, node: str, min_confidence: float = 0.0):
        """(x, y) of a keypoint, or None when the model did not find it, or
        found it with a confidence below `min_confidence`."""
        k = self.keypoints.get(node)
        if k is None or k[2] < min_confidence:
            return None
        return (k[0], k[1])

    @property
    def centre(self) -> tuple:
        return (self.x, self.y)


def animal_from_detection(det, nodes=None) -> Animal:
    """An Animal from one of the tracker's detections: ``[x, y, confidence]``,
    or ``[x, y, confidence, keypoints]`` from a pose model, where keypoints
    holds one ``[x, y, confidence]`` or None per node of `nodes`."""
    kps = {}
    if len(det) > 3 and det[3] and nodes:
        for name, k in zip(nodes, det[3]):
            if k is not None:
                kps[name] = (float(k[0]), float(k[1]), float(k[2]))
    return Animal(float(det[0]), float(det[1]), float(det[2]), kps)


# ------------------------------------------------------------------ helpers
def distance(p, q) -> float:
    """Pixels between two points, or NaN when either is missing."""
    if p is None or q is None:
        return math.nan
    return math.hypot(q[0] - p[0], q[1] - p[1])


def heading_deg(tail, head) -> float:
    """The direction from `tail` to `head`, in degrees: 0 points right in
    the image, 90 down, -90 up. NaN when either point is missing."""
    if tail is None or head is None:
        return math.nan
    return math.degrees(math.atan2(head[1] - tail[1], head[0] - tail[0]))


def angle_deg(a, b, c) -> float:
    """The angle at `b` between the lines to `a` and to `c`, from 0 to 180
    degrees. NaN when a point is missing or two coincide."""
    if a is None or b is None or c is None:
        return math.nan
    v = (a[0] - b[0], a[1] - b[1])
    w = (c[0] - b[0], c[1] - b[1])
    n = math.hypot(*v) * math.hypot(*w)
    if n == 0:
        return math.nan
    cos = max(-1.0, min(1.0, (v[0] * w[0] + v[1] * w[1]) / n))
    return math.degrees(math.acos(cos))


# -------------------------------------------------------------------- rules
@dataclass(frozen=True)
class PoseRule:
    """A named rule: ``func(animal, zone)`` says whether the animal counts
    for the zone. ``nodes`` are the keypoints it reads, and ``source`` is
    "built-in" or the file that defines it."""
    name: str
    func: object
    nodes: tuple = ()
    source: str = "built-in"
    doc: str = ""

    def __call__(self, animal: Animal, zone) -> bool:
        return bool(self.func(animal, zone))


def _centre_in_zone(animal, zone):
    """The animal's centroid lies in one of the zone's shapes."""
    return zone.contains(animal.x, animal.y)


def _nose_in_zone(animal, zone):
    """The animal's nose lies in one of the zone's shapes, wherever its
    body is."""
    nose = animal.point("nose")
    return nose is not None and zone.contains(*nose)


def _doc(func) -> str:
    return " ".join((func.__doc__ or "").split())


BUILT_IN = {r.name: r for r in (
    PoseRule(DEFAULT_RULE, _centre_in_zone, (), "built-in",
             _doc(_centre_in_zone)),
    PoseRule("Nose in zone", _nose_in_zone, ("nose",), "built-in",
             _doc(_nose_in_zone)),
)}

#: Rules the decorator has made while a rule file loads.
_registered: list = []
_load_lock = threading.Lock()
#: Per rule file: (its modification time and size, its rules, its error).
_cache: dict = {}
_loads = 0


def pose_rule(name: str, nodes=()):
    """Make the function below a pose rule named `name`, which reads the
    keypoints `nodes`. Use it in the file closed_loop.pose_rules names."""
    def wrap(func):
        _registered.append(PoseRule(str(name), func, tuple(nodes),
                                    getattr(func, "__module__", ""),
                                    _doc(func)))
        return func
    return wrap


def load_rules(path) -> dict:
    """The rules a rule file defines, by name. Raises ValueError when the
    file is missing, fails to run, or names a rule twice or after a
    built-in one."""
    global _loads
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"the pose rule file {path} does not exist")
    with _load_lock:
        _loads += 1
        start = len(_registered)
        try:
            spec = importlib.util.spec_from_file_location(
                f"panopticon_pose_rules_{_loads}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception as e:
            raise ValueError(f"the pose rule file {path.name} did not load: "
                             f"{type(e).__name__}: {e}") from None
        finally:
            new = _registered[start:]
            del _registered[start:]
    out = {}
    for r in new:
        if r.name in BUILT_IN or r.name in out:
            raise ValueError(f"the pose rule file {path.name} names a rule "
                             f"{r.name!r} that is already taken")
        out[r.name] = PoseRule(r.name, r.func, r.nodes, str(path), r.doc)
    return out


def available(path=None) -> tuple:
    """(rules, error): the built-in rules and those of the rule file at
    `path` by name, and why that file could not be read, or None. The file
    is read again whenever it changes, so an edited rule takes effect the
    next time the rules are asked for."""
    rules = dict(BUILT_IN)
    if not path:
        return rules, None
    p = Path(path)
    try:
        st = p.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    hit = _cache.get(str(p))
    if hit is None or hit[0] != stamp or stamp is None:
        try:
            hit = (stamp, load_rules(p), None)
        except ValueError as e:
            hit = (stamp, {}, str(e))
        _cache[str(p)] = hit
    rules.update(hit[1])
    return rules, hit[2]


def missing_nodes(rule: PoseRule, nodes) -> list:
    """The nodes `rule` reads that a model giving `nodes` lacks."""
    have = set(nodes or ())
    return [n for n in rule.nodes if n not in have]


# --------------------------------------------------------------- recordings
def read_recording(recording_dir) -> tuple:
    """(zones, frames) of a closed-loop recording: its zones by name as
    closed_loop.json keeps them, and every tracked frame as
    ``(t_s, camera, animals)``. The animals are every detection the model
    returned, whatever its confidence, with the keypoints
    closed_loop_poses.npz kept, so filter on ``animal.confidence`` as
    min_confidence did. Try a rule on a recording with:

        zones, frames = read_recording(folder)
        zone = zones["A"]
        hits = [t for t, cam, animals in frames if cam == zone.camera
                and any(rule(a, zone) for a in animals
                        if a.confidence >= 0.3)]
    """
    from gui_app.closed_loop import CLOSED_LOOP_CSV, Shape, Zone
    from gui_app.stim_trace import CLOSED_LOOP_NAME
    folder = Path(recording_dir)
    record = json.loads((folder / CLOSED_LOOP_NAME).read_text(
        encoding="utf-8"))
    zones = {}
    for name, z in (record.get("zones") or {}).items():
        zones[name] = Zone(name, z["camera"],
                           [Shape.from_dict(s) for s in z.get("shapes", [])],
                           z.get("pose"))
    poses, nodes = {}, []
    npz = folder / CLOSED_LOOP_POSES
    if npz.exists():
        d = np.load(npz)
        nodes = [str(n) for n in d["nodes"]]
        for row, i, xy, conf in zip(d["row"], d["animal"], d["xy"],
                                    d["confidence"]):
            poses[(int(row), int(i))] = {
                n: (float(p[0]), float(p[1]), float(c))
                for n, p, c in zip(nodes, xy, conf) if np.isfinite(c)}
    frames = []
    with open(folder / CLOSED_LOOP_CSV, newline="") as f:
        for row, r in enumerate(csv.DictReader(f)):
            animals = []
            for i, det in enumerate(filter(None, r["detections"].split(";"))):
                x, y, c = (float(v) for v in det.split(":"))
                animals.append(Animal(x, y, c, poses.get((row, i), {})))
            frames.append((float(r["t_s"]), r["camera"], animals))
    return zones, frames
