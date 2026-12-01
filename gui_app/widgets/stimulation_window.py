"""Bonsai-style stimulus workflow editor for Panopticon."""
import json
import math
import time
import uuid
from pathlib import Path
from typing import Callable

from PyQt5.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QGraphicsView, QGraphicsScene, QGraphicsItem, QGraphicsEllipseItem,
    QGraphicsLineItem, QGraphicsRectItem, QPushButton, QLineEdit, QLabel,
    QFrame, QFileDialog, QMessageBox, QSizePolicy, QCheckBox,
)
from PyQt5.QtCore import Qt, QRectF, QPointF, pyqtSignal, QThread, pyqtSlot, QTimer
from PyQt5.QtGui import (
    QPainter, QPen, QBrush, QColor, QFont, QPainterPath, QPolygonF,
    QPainterPathStroker, QTransform,
)

from gui_app import settings, stim_compiler
from gui_app.serial_controller import TeensyController

# ── geometry constants ────────────────────────────────────────────────────────
BW, BH, HEADER_H = 160, 76, 22
PORT_R = 6
GRID = 20
SNAP_RADIUS = 26          # scene-unit snap distance
ARROW_LEN, ARROW_HALF = 11, 5
#: Scale bounds for the canvas view. The lower bound keeps blocks readable and
#: the upper bound keeps a few wheel notches from pushing the graph off-canvas.
MIN_ZOOM, MAX_ZOOM = 0.2, 4.0
#: Below this view scale the 20-unit grid is denser than the pixels and is
#: skipped, because drawing it costs one point per intersection of the scene.
GRID_MIN_ZOOM = 0.4

#: Pins held LOW from the instant the sketch boots, for an editor opened with
#: no rig profile behind it (the standalone entry point). RULE: the pin lives
#: here, with its only user, and never in the compiler. REASON: gui_app/ is
#: shared between the two rigs, so a pin baked into stim_compiler is right for
#: one and wrong for the other — on 3dface pin 53 would be driven LOW at boot
#: on a pin that rig may use for something else. Every caller inside the
#: application passes the profile's stim_safe_pins instead.
STANDALONE_SAFE_LOW_PINS = (53,)

#: The standing warning under Apply, and its tooltip.
FIBER_NOTE = ("⚠ Apply before you attach the fiber: flashing the board can "
              "switch the laser on for a second or two.")
FIBER_NOTE_DETAIL = (
    "Apply flashes the trigger board, and so does a Test that has to upload "
    "the canvas first.\nWhile the board resets its pins float, and a "
    "powered laser driver reads a floating pin as on.\nCalibrating after an "
    "Apply puts the stimulation-free sketch back, so the next Record "
    "flashes the paradigm again.")

#: The status after a successful Apply, with a paradigm and with none.
UPLOAD_OK = "Upload successful — press Record to run paradigm."
UPLOAD_OK_NONE = ("Upload successful — no paradigm: recordings run without "
                  "stimulation.")


def _pin_color(pin: int) -> QColor:
    hue = (int(pin) * 137) % 360
    return QColor.fromHsv(hue, 170, 210)


def block_mode(freq: float, pw: float) -> tuple[str, float]:
    """Classify how a (freq, pulse-width) pair drives its pin.

    Returns (kind, duty_percent) with kind one of ``low`` (nothing fires),
    ``train`` (a pulse train), ``constant`` (pulse width equals the period,
    so the pin is held HIGH) or ``impossible`` (pulse width exceeds the period,
    which the firmware also renders as constant ON).

    RULE: this is stim_compiler.drive_mode(), and the block label and the
    waveform preview both read it. REASON: drive_mode() decides on the integer
    microseconds the sketch compares, so the canvas, the provenance record
    and the board agree about where a train turns into a constant level; a
    disagreement there is how a laser ends up held ON while the canvas shows a
    train.
    """
    return stim_compiler.drive_mode(freq, pw)


# ── ConnectorPort ─────────────────────────────────────────────────────────────
class ConnectorPort(QGraphicsEllipseItem):
    TOP    = "top"
    BOTTOM = "bottom"
    LEFT   = "left"
    RIGHT  = "right"

    # Local (cx, cy) of each port in BlockItem coords
    _POS = {
        TOP:    (BW / 2,  0),
        BOTTOM: (BW / 2,  BH),
        LEFT:   (0,       BH / 2),
        RIGHT:  (BW,      BH / 2),
    }

    def __init__(self, side: str, parent_block):
        # Rect centered at local origin so transforms scale from the center.
        super().__init__(-PORT_R, -PORT_R, PORT_R * 2, PORT_R * 2, parent_block)
        self.side = side
        cx, cy = self._POS[side]
        self.setPos(cx, cy)
        self.setTransformOriginPoint(0, 0)
        self.setZValue(3)
        self._base_color = QColor("#5090d0")  # same neutral color for all ports
        self.setBrush(QBrush(self._base_color))
        self.setPen(QPen(QColor("#cce0f0"), 1))
        self.setAcceptHoverEvents(True)
        self.setAcceptedMouseButtons(Qt.NoButton)  # view handles all clicks

    def center_scene(self) -> QPointF:
        return self.mapToScene(QPointF(0, 0))  # local origin == center

    def set_snap_highlight(self, active: bool):
        if active:
            self.setScale(1.7)
            self.setBrush(QBrush(QColor("#ffffff")))
            self.setPen(QPen(QColor("#ffffff"), 2))
        else:
            self.setScale(1.0)
            self.setBrush(QBrush(self._base_color))
            self.setPen(QPen(QColor("#cce0f0"), 1))

    def hoverEnterEvent(self, event):
        if self.scale() < 1.5:
            self.setScale(1.35)
            self.setPen(QPen(QColor("#ffffff"), 1.5))
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        if self.scale() < 1.5:
            self.setScale(1.0)
            self.setPen(QPen(QColor("#cce0f0"), 1))
        super().hoverLeaveEvent(event)


#: The numeric fields every saved block carries.
_BLOCK_NUMBERS = ("pin", "freq", "pw", "dur", "x", "y")


def parse_workflow(blocks, edges) -> tuple[list[dict], list[dict]]:
    """Validate a saved graph into plain dicts, or raise ValueError.

    RULE: a file is parsed whole before anything on the canvas changes.
    REASON: a canvas cleared first and rebuilt block by block leaves, for a
    hand-edited file with one bad block, the blocks before it on a wiped
    canvas, one Apply away from the board.

    Checks the shape only: every block has an id no other block uses and
    numeric pin, freq, pw, dur, x and y (a whole-number pin); every edge has a
    src and a dst and names real ports. Whether the numbers make a paradigm
    the firmware can run is for Apply, Test and Record to judge, through the
    same checks they apply to a drawn graph. Ports default to right and left,
    as old save files carry none.
    """
    if not isinstance(blocks, list) or not isinstance(edges, list):
        raise ValueError("the file's 'blocks' and 'edges' must both be lists")
    parsed_blocks: list[dict] = []
    seen: set[str] = set()
    for n, d in enumerate(blocks, start=1):
        if not isinstance(d, dict) or "id" not in d:
            raise ValueError(f"block {n} has no 'id'")
        bid = str(d["id"])
        if bid in seen:
            raise ValueError(f"block id {bid!r} is used twice")
        seen.add(bid)
        rec: dict = {"id": bid}
        for key in _BLOCK_NUMBERS:
            if key not in d:
                raise ValueError(f"block {bid!r} has no {key!r}")
            try:
                value = float(d[key])
            except (TypeError, ValueError):
                raise ValueError(f"block {bid!r}: {key!r} is not a number "
                                 f"({d[key]!r})") from None
            if not math.isfinite(value):
                raise ValueError(f"block {bid!r}: {key!r} is {d[key]!r}")
            rec[key] = value
        if rec["pin"] != int(rec["pin"]):
            raise ValueError(f"block {bid!r}: pin {d['pin']!r} is not a whole "
                             f"number")
        rec["pin"] = int(rec["pin"])
        rec["start"] = bool(d.get("start", False))
        rec["end"] = bool(d.get("end", False))
        zone = d.get("zone")
        if zone and (len(str(zone)) != 1
                     or str(zone) not in stim_compiler.ZONE_NAMES):
            raise ValueError(f"block {bid!r}: zone {zone!r} is not one of the "
                             f"letters {stim_compiler.ZONE_NAMES[0]} to "
                             f"{stim_compiler.ZONE_NAMES[-1]}")
        rec["zone"] = str(zone) if zone else None
        parsed_blocks.append(rec)
    parsed_edges: list[dict] = []
    for n, e in enumerate(edges, start=1):
        if not isinstance(e, dict) or "src" not in e or "dst" not in e:
            raise ValueError(f"edge {n} needs a 'src' and a 'dst'")
        ports = {"src_port": e.get("src_port", ConnectorPort.RIGHT),
                 "dst_port": e.get("dst_port", ConnectorPort.LEFT)}
        for name, side in ports.items():
            if side not in ConnectorPort._POS:
                raise ValueError(
                    f"edge {n}: {name} {side!r} is not one of "
                    f"{', '.join(ConnectorPort._POS)}")
        parsed_edges.append({"src": str(e["src"]), "dst": str(e["dst"]),
                             **ports})
    return parsed_blocks, parsed_edges


# ── BlockItem ─────────────────────────────────────────────────────────────────
class BlockItem(QGraphicsItem):
    def __init__(self, pin, freq, pw, dur, block_id=None):
        super().__init__()
        self.block_id = block_id or str(uuid.uuid4())
        self.pin  = int(pin)
        self.freq = float(freq)
        self.pw   = float(pw)
        self.dur  = float(dur)
        self.in_arrows: list = []
        self.out_arrow = None
        # User-pinned start. Needed for loops, where every block has an
        # incoming arrow and so nothing looks like a beginning.
        self.explicit_start = False
        # When this block finishes, the recording stops. At most one per canvas.
        self.explicit_end = False
        # The zone (a letter) this block follows: it pulses only while the
        # live tracker reports a mouse in that zone, and holds its pin LOW
        # otherwise (closed loop). None for a block that pulses regardless.
        self.zone: str | None = None
        # Resolved globally by StimCanvas.refresh_starts() -- never set directly.
        self._is_start = True
        self._needs_start = False

        self.setFlags(
            QGraphicsItem.ItemIsMovable |
            QGraphicsItem.ItemIsSelectable |
            QGraphicsItem.ItemSendsGeometryChanges
        )
        self.setZValue(1)

        # One port per cardinal direction — any can source or receive arrows.
        self._ports: dict[str, ConnectorPort] = {
            s: ConnectorPort(s, self)
            for s in (ConnectorPort.TOP, ConnectorPort.BOTTOM,
                      ConnectorPort.LEFT, ConnectorPort.RIGHT)
        }

    def all_ports(self):
        return self._ports.values()

    def port(self, side: str) -> ConnectorPort:
        return self._ports[side]

    def is_chain_start(self) -> bool:
        return self._is_start

    def mode_text(self) -> str:
        """How this block's freq/pulse-width actually drive the pin."""
        kind, duty = block_mode(self.freq, self.pw)
        if kind == "low":
            return "pin LOW"
        if kind in ("constant", "impossible"):
            return "constant ON"
        return stim_compiler.duty_text(duty)

    def boundingRect(self) -> QRectF:
        m = PORT_R + 2
        return QRectF(-m, -m, BW + 2 * m, BH + 2 * m)

    def paint(self, painter: QPainter, option, widget):
        painter.setRenderHint(QPainter.Antialiasing)
        col      = _pin_color(self.pin)
        selected = self.isSelected()
        body     = QRectF(0, 0, BW, BH)

        # Followers are greyed out so the block that actually begins the
        # sequence is the one that reads as live.
        if not (self._is_start or self._needs_start):
            painter.setOpacity(0.85 if selected else 0.5)

        # shadow
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(0, 0, 0, 60)))
        painter.drawRoundedRect(body.adjusted(3, 3, 3, 3), 8, 8)

        # body
        painter.setBrush(QBrush(QColor("#1c2840")))
        painter.setPen(QPen(col if selected else QColor("#3a4a6a"),
                            2 if selected else 1))
        painter.drawRoundedRect(body, 8, 8)

        # header stripe (clipped to body)
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(body, 8, 8)
        painter.setClipPath(clip)
        painter.setBrush(QBrush(col.darker(140)))
        painter.setPen(Qt.NoPen)
        painter.drawRect(QRectF(0, 0, BW, HEADER_H))
        painter.restore()

        # header text
        painter.setPen(QPen(Qt.white))
        painter.setFont(QFont("Segoe UI", 9, QFont.Bold))
        painter.drawText(QRectF(0, 0, BW, HEADER_H), Qt.AlignCenter,
                         f"Pin {self.pin}  ·  zone {self.zone}" if self.zone
                         else f"Pin {self.pin}")

        # body text — spell out the resulting waveform, since a pulse width at or
        # above the period is a 100% duty cycle, not a malformed train.
        painter.setFont(QFont("Segoe UI", 8))
        painter.setPen(QPen(QColor("#b8cce0")))
        painter.drawText(
            QRectF(10, HEADER_H + 4, BW - 20, BH - HEADER_H - 8),
            Qt.AlignLeft | Qt.AlignVCenter,
            f"{self.freq:g} Hz  |  {self.pw:g} ms\n{self.dur:g} s  ·  {self.mode_text()}",
        )

        # Start marker, upper-right. Filled red = this chain starts here (a white
        # ring means the user pinned it); hollow amber = a loop with no start,
        # so it will not run until "Starting" is ticked on one of its blocks.
        if self._is_start:
            painter.setPen(QPen(QColor("#ffffff"), 1.5)
                           if self.explicit_start else Qt.NoPen)
            painter.setBrush(QBrush(QColor("#ee3333")))
            painter.drawEllipse(QPointF(BW - 9, 9), 5, 5)
        elif self._needs_start:
            painter.setPen(QPen(QColor("#ffaa33"), 1.5, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPointF(BW - 9, 9), 5, 5)

        # Black end-marker sits beside the start dot; a lone block can be both.
        if self.explicit_end:
            painter.setPen(QPen(QColor("#dddddd"), 1.5))
            painter.setBrush(QBrush(QColor("#000000")))
            painter.drawEllipse(QPointF(BW - 24, 9), 5, 5)

    def mouseDoubleClickEvent(self, event):
        """A double click on a zone block opens its zone in the editor."""
        views = self.scene().views() if self.scene() else []
        if views and hasattr(views[0], "block_double_clicked"):
            views[0].block_double_clicked.emit(self)
        super().mouseDoubleClickEvent(event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            if self.out_arrow:
                self.out_arrow.update_path()
            for arr in self.in_arrows:
                arr.update_path()
        return super().itemChange(change, value)

    def to_dict(self) -> dict:
        p = self.pos()
        d = {"id": self.block_id, "x": p.x(), "y": p.y(),
             "pin": self.pin, "freq": self.freq,
             "pw": self.pw, "dur": self.dur,
             "start": self.explicit_start, "end": self.explicit_end}
        # Only a zone block carries the key, so a saved paradigm without one
        # reads as it did before zone blocks existed.
        if self.zone:
            d["zone"] = self.zone
        return d


# ── ArrowItem ─────────────────────────────────────────────────────────────────
class ArrowItem(QGraphicsItem):
    def __init__(self, src_block: BlockItem, src_port: ConnectorPort,
                 dst_block: BlockItem, dst_port: ConnectorPort):
        # One outgoing arrow per block, enforced here rather than trusted. The
        # compiler follows a single successor per block, so a second arrow
        # would be drawn but never run; a silent overwrite of out_arrow also
        # leaves the first arrow orphaned in dst.in_arrows.
        if src_block.out_arrow is not None:
            raise ValueError(
                f"block {src_block.block_id} already has an outgoing arrow")
        if src_block is dst_block:
            raise ValueError(f"block {src_block.block_id} cannot point at itself")
        super().__init__()
        self.src      = src_block
        self.src_port = src_port
        self.dst      = dst_block
        self.dst_port = dst_port
        self.setZValue(0)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self._line_path = QPainterPath()
        self._arrowhead = QPolygonF()
        src_block.out_arrow = self
        dst_block.in_arrows.append(self)
        # Refresh start-dot on destination (it may lose its dot now).
        dst_block.update()
        self.update_path()

    def update_path(self):
        sp = self.src_port.center_scene()
        dp = self.dst_port.center_scene()

        path = QPainterPath(sp)
        path.lineTo(dp)
        self._line_path = path

        dx, dy = dp.x() - sp.x(), dp.y() - sp.y()
        length = math.hypot(dx, dy) or 1
        ux, uy = dx / length, dy / length
        base = QPointF(dp.x() - ux * ARROW_LEN, dp.y() - uy * ARROW_LEN)
        self._arrowhead = QPolygonF([
            dp,
            QPointF(base.x() + uy * ARROW_HALF, base.y() - ux * ARROW_HALF),
            QPointF(base.x() - uy * ARROW_HALF, base.y() + ux * ARROW_HALF),
        ])
        self.prepareGeometryChange()

    def boundingRect(self) -> QRectF:
        return self._line_path.boundingRect().adjusted(
            -ARROW_LEN - 2, -ARROW_LEN - 2, ARROW_LEN + 2, ARROW_LEN + 2)

    def shape(self) -> QPainterPath:
        # Wider hit area so the line is easy to click.
        stroker = QPainterPathStroker()
        stroker.setWidth(12)
        return stroker.createStroke(self._line_path)

    def paint(self, painter: QPainter, option, widget):
        painter.setRenderHint(QPainter.Antialiasing)
        selected = self.isSelected()
        color    = QColor("#ffffff") if selected else QColor("#7aaad0")
        width    = 3 if selected else 2
        painter.setPen(QPen(color, width))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(self._line_path)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawPolygon(self._arrowhead)

    def detach(self):
        if self.src.out_arrow is self:
            self.src.out_arrow = None
        if self in self.dst.in_arrows:
            self.dst.in_arrows.remove(self)
        # Refresh start-dot on both ends.
        self.src.update()
        self.dst.update()


# ── StimCanvas ────────────────────────────────────────────────────────────────
class StimCanvas(QGraphicsView):
    block_selected = pyqtSignal(object)  # BlockItem or None
    block_double_clicked = pyqtSignal(object)  # BlockItem
    starts_changed = pyqtSignal(int)     # count of blocks stuck without a start
    #: Emitted on every structural change (block or arrow added or removed,
    #: flag toggled, load, clear) so the window can track unsaved work.
    modified = pyqtSignal()

    #: The scene's least extent, in canvas units. It grows to take in every
    #: block (_fit_scene_rect).
    SCENE_BASE = QRectF(-3000, -3000, 6000, 6000)
    #: Room kept beyond the outermost block, so it can be scrolled clear of
    #: the edge.
    SCENE_MARGIN = 400

    def __init__(self):
        scene = QGraphicsScene()
        scene.setSceneRect(self.SCENE_BASE)
        super().__init__(scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setStyleSheet(
            "QGraphicsView { background: #111820; border: none; }"
            "QScrollBar { background: #141c26; }"
            "QScrollBar:horizontal { height: 12px; }"
            "QScrollBar:vertical { width: 12px; }"
            "QScrollBar::handle { background: #3a4a60; border-radius: 4px; "
            "margin: 2px; min-width: 24px; min-height: 24px; }"
            "QScrollBar::handle:hover { background: #5078c8; }"
            "QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }"
            "QScrollBar::add-page, QScrollBar::sub-page { background: none; }")
        # RULE: the scroll bars show, and the scene grows to hold every
        # block. REASON: a view scrolls only within its scene rect, so a
        # block placed past a fixed rect (a loaded file can put one anywhere)
        # could be neither scrolled nor panned to, and with the bars hidden
        # nothing said there was more canvas.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scene.changed.connect(self._fit_scene_rect)

        self._arrow_src: ConnectorPort | None = None
        self._rubber:    QGraphicsLineItem | None = None
        self._snap_target: ConnectorPort | None = None
        self._sel_rubber: QGraphicsRectItem | None = None
        self._sel_start:  QPointF | None = None
        self._pan_last:   QPointF | None = None
        self._clipboard:  list[dict] = []
        self._mouse_scene: QPointF = QPointF(0, 0)

        scene.selectionChanged.connect(self._on_selection_changed)

    # ── background ────────────────────────────────────────────────────────────
    def drawBackground(self, painter: QPainter, rect: QRectF):
        painter.fillRect(rect, QColor("#111820"))
        # The grid is one point per 20-unit intersection of the exposed rect,
        # so it is drawn as a single drawPoints call and skipped once the view
        # is zoomed out far enough that the points would be denser than pixels.
        if self.zoom() < GRID_MIN_ZOOM:
            return
        painter.setPen(QPen(QColor("#1e2a38"), 1))
        x0 = int(rect.left() // GRID) * GRID
        y0 = int(rect.top() // GRID) * GRID
        pts = QPolygonF([
            QPointF(x, y)
            for x in range(x0, int(rect.right()) + 1, GRID)
            for y in range(y0, int(rect.bottom()) + 1, GRID)
        ])
        painter.drawPoints(pts)

    def _fit_scene_rect(self, *_args):
        """The base extent united with every block plus SCENE_MARGIN."""
        rect = QRectF(self.SCENE_BASE)
        blocks = self.blocks()
        if blocks:
            used = blocks[0].sceneBoundingRect()
            for b in blocks[1:]:
                used = used.united(b.sceneBoundingRect())
            m = self.SCENE_MARGIN
            rect = rect.united(used.adjusted(-m, -m, m, m))
        if rect != self.scene().sceneRect():
            self.scene().setSceneRect(rect)

    def zoom(self) -> float:
        """Current uniform view scale."""
        return self.transform().m11()

    def zoom_by(self, factor: float):
        """Scale the view by factor, clamped to [MIN_ZOOM, MAX_ZOOM]."""
        target = min(MAX_ZOOM, max(MIN_ZOOM, self.zoom() * factor))
        self.scale(target / self.zoom(), target / self.zoom())

    def fit_to_content(self):
        """Bring every block into view, or reset the view on an empty canvas."""
        blocks = self.blocks()
        if not blocks:
            self.resetTransform()
            self.centerOn(0, 0)
            return
        rect = blocks[0].sceneBoundingRect()
        for b in blocks[1:]:
            rect = rect.united(b.sceneBoundingRect())
        self.fitInView(rect.adjusted(-50, -50, 50, 50), Qt.KeepAspectRatio)
        if self.zoom() > MAX_ZOOM:
            self.zoom_by(MAX_ZOOM / self.zoom())

    # ── snap helper ───────────────────────────────────────────────────────────
    def _find_snap_port(self, sp: QPointF,
                        src_block: BlockItem) -> ConnectorPort | None:
        """Return nearest port on any block except src_block within SNAP_RADIUS."""
        best, best_d = None, SNAP_RADIUS
        for item in self.scene().items():
            if isinstance(item, BlockItem) and item is not src_block:
                for port in item.all_ports():
                    c = port.center_scene()
                    d = math.hypot(c.x() - sp.x(), c.y() - sp.y())
                    if d < best_d:
                        best_d = d
                        best = port
        return best

    # ── mouse press ───────────────────────────────────────────────────────────
    def mousePressEvent(self, event):
        sp = self.mapToScene(event.pos())
        self._mouse_scene = sp

        if event.button() == Qt.MiddleButton:
            self._pan_last = event.pos()
            self.setCursor(Qt.ClosedHandCursor)
            return

        if event.button() == Qt.LeftButton:
            item = self.scene().itemAt(sp, QTransform())

            # Port with no outgoing arrow on its block → start arrow drag.
            if (isinstance(item, ConnectorPort)
                    and item.parentItem().out_arrow is None):
                self._arrow_src = item
                src_pt = item.center_scene()
                self._rubber = self.scene().addLine(
                    src_pt.x(), src_pt.y(), src_pt.x(), src_pt.y(),
                    QPen(QColor("#7aaad0"), 2, Qt.DashLine),
                )
                self._rubber.setZValue(10)
                return

            # Empty space → rubber-band selection.
            if item is None:
                if not (event.modifiers() & Qt.ShiftModifier):
                    self.scene().clearSelection()
                self._sel_start  = sp
                self._sel_rubber = self.scene().addRect(
                    QRectF(sp, sp),
                    QPen(QColor("#5078c8"), 1, Qt.DashLine),
                    QBrush(QColor(80, 120, 200, 25)),
                )
                self._sel_rubber.setZValue(100)
                return

        # Block / arrow / port-on-connected-block → Qt handles selection + move.
        super().mousePressEvent(event)

    # ── mouse move ────────────────────────────────────────────────────────────
    def mouseMoveEvent(self, event):
        sp = self.mapToScene(event.pos())
        self._mouse_scene = sp

        if self._pan_last is not None:
            d = event.pos() - self._pan_last
            self._pan_last = event.pos()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - d.x())
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - d.y())
            return

        if self._rubber is not None:
            snap = self._find_snap_port(sp, self._arrow_src.parentItem())
            if snap is not self._snap_target:
                if self._snap_target:
                    self._snap_target.set_snap_highlight(False)
                self._snap_target = snap
                if snap:
                    snap.set_snap_highlight(True)
            src_pt  = self._arrow_src.center_scene()
            end_pt  = snap.center_scene() if snap else sp
            self._rubber.setLine(
                src_pt.x(), src_pt.y(), end_pt.x(), end_pt.y())
            return

        if self._sel_rubber is not None:
            self._sel_rubber.setRect(QRectF(self._sel_start, sp).normalized())
            return

        super().mouseMoveEvent(event)

    # ── mouse release ─────────────────────────────────────────────────────────
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MiddleButton:
            self._pan_last = None
            self.unsetCursor()
            return

        if event.button() == Qt.LeftButton and self._rubber is not None:
            if self._snap_target:
                self._snap_target.set_snap_highlight(False)

            dst_port = self._snap_target
            if dst_port is None:
                # Fall back to exact hit-test under cursor.
                sp   = self.mapToScene(event.pos())
                item = self.scene().itemAt(sp, QTransform())
                if isinstance(item, ConnectorPort):
                    dst_port = item

            if dst_port is not None:
                dst_block = dst_port.parentItem()
                src_block = self._arrow_src.parentItem()
                if dst_block is not src_block:
                    self.scene().addItem(
                        ArrowItem(src_block, self._arrow_src, dst_block, dst_port))
                    self.refresh_starts()

            self.scene().removeItem(self._rubber)
            self._rubber      = None
            self._arrow_src   = None
            self._snap_target = None
            return

        if event.button() == Qt.LeftButton and self._sel_rubber is not None:
            sp   = self.mapToScene(event.pos())
            rect = QRectF(self._sel_start, sp).normalized()
            self.scene().removeItem(self._sel_rubber)
            self._sel_rubber = None
            self._sel_start  = None
            for item in self.scene().items(rect, Qt.IntersectsItemBoundingRect):
                if isinstance(item, BlockItem):
                    item.setSelected(True)
            return

        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        self.zoom_by(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete:
            self._delete_selected()
            return
        # Escape clears the selection and stops here. Left to propagate it
        # reaches QDialog, whose default Escape handling hides the editor.
        if event.key() == Qt.Key_Escape:
            self.scene().clearSelection()
            return
        if event.modifiers() & Qt.ControlModifier:
            if event.key() == Qt.Key_C:
                self._copy_selected()
                return
            if event.key() == Qt.Key_V:
                self._paste()
                return
        if event.key() == Qt.Key_Home:
            self.fit_to_content()
            return
        super().keyPressEvent(event)

    # ── selection signal ──────────────────────────────────────────────────────
    def _on_selection_changed(self):
        sel = [i for i in self.scene().selectedItems() if isinstance(i, BlockItem)]
        self.block_selected.emit(sel[0] if len(sel) == 1 else None)

    # ── start resolution ──────────────────────────────────────────────────────
    def blocks(self) -> list[BlockItem]:
        return [i for i in self.scene().items() if isinstance(i, BlockItem)]

    def refresh_starts(self):
        """Re-resolve which blocks begin a chain and repaint the markers.

        Delegates to the compiler so the canvas can never disagree with what
        actually gets uploaded.
        """
        blocks, edges = self.get_workflow()
        starts, needs = stim_compiler.resolve_starts(blocks, edges)
        for blk in self.blocks():
            # Two pinned starts can end up in one group when an arrow merges
            # them; the loser gives up its flag so the UI stays truthful.
            if blk.explicit_start and blk.block_id not in starts:
                blk.explicit_start = False
            s = blk.block_id in starts
            n = blk.block_id in needs
            if (s, n) != (blk._is_start, blk._needs_start):
                blk._is_start, blk._needs_start = s, n
                blk.update()
        self.starts_changed.emit(len(needs))
        self.modified.emit()

    def _component(self, blk: BlockItem) -> set[BlockItem]:
        """All blocks reachable from blk ignoring arrow direction."""
        seen, stack = {blk}, [blk]
        while stack:
            cur = stack.pop()
            neighbours = [a.src for a in cur.in_arrows]
            if cur.out_arrow:
                neighbours.append(cur.out_arrow.dst)
            for n in neighbours:
                if n not in seen:
                    seen.add(n)
                    stack.append(n)
        return seen

    def set_explicit_start(self, blk: BlockItem, on: bool):
        """Pin (or unpin) blk as its group's start; only one per group."""
        if on:
            for other in self._component(blk):
                other.explicit_start = other is blk
                other.update()
        else:
            blk.explicit_start = False
            blk.update()
        self.refresh_starts()

    def set_explicit_end(self, blk: BlockItem, on: bool):
        """Mark blk as the block that ends the recording. One per canvas."""
        for other in self.blocks():
            was = other.explicit_end
            other.explicit_end = on and other is blk
            if other.explicit_end != was:
                other.update()
        self.refresh_starts()

    # ── block / arrow operations ──────────────────────────────────────────────
    def add_block(self, pin, freq, pw, dur) -> BlockItem:
        blk = BlockItem(pin, freq, pw, dur)
        blk.setPos(self._free_spot())
        self.scene().addItem(blk)
        self.ensureVisible(blk)
        self.refresh_starts()
        return blk

    def _free_spot(self) -> QPointF:
        """Grid-snapped position for a new block that overlaps nothing.

        Starts at the centre of what the operator is looking at and steps
        right until the slot is clear, so a new block never lands off-screen
        or on top of another block.
        """
        c = self.mapToScene(self.viewport().rect().center())
        x = round((c.x() - BW / 2) / GRID) * GRID
        y = round((c.y() - BH / 2) / GRID) * GRID
        occupied = [b.sceneBoundingRect() for b in self.blocks()]
        for _ in range(1000):
            if not any(QRectF(x, y, BW, BH).intersects(r) for r in occupied):
                break
            x += BW + 30
        return QPointF(x, y)

    def _delete_selected(self):
        """Delete selected blocks and/or arrows cleanly with no ghost graphics."""
        to_remove: set = set()

        for item in list(self.scene().selectedItems()):
            if isinstance(item, BlockItem):
                to_remove.add(item)
                if item.out_arrow:
                    to_remove.add(item.out_arrow)
                for arr in item.in_arrows:
                    to_remove.add(arr)
            elif isinstance(item, ArrowItem):
                to_remove.add(item)

        # Detach arrows first so block references are cleaned up before removal.
        for item in to_remove:
            if isinstance(item, ArrowItem):
                item.detach()

        for item in to_remove:
            self.scene().removeItem(item)

        self.refresh_starts()
        self.block_selected.emit(None)

    def _copy_selected(self):
        sel = [i for i in self.scene().selectedItems() if isinstance(i, BlockItem)]
        if not sel:
            return
        pivot = sel[0].pos()
        self._clipboard = [
            {**b.to_dict(),
             "rx": b.pos().x() - pivot.x(),
             "ry": b.pos().y() - pivot.y()}
            for b in sel
        ]

    def _paste(self):
        if not self._clipboard:
            return
        origin = self._mouse_scene
        new_blocks = []
        for d in self._clipboard:
            blk = BlockItem(d["pin"], d["freq"], d["pw"], d["dur"])
            blk.zone = d.get("zone") or None
            blk.setPos(origin.x() + d["rx"] + BW + 40, origin.y() + d["ry"])
            self.scene().addItem(blk)
            new_blocks.append(blk)
        self.scene().clearSelection()
        for b in new_blocks:
            b.setSelected(True)
        self.refresh_starts()

    # ── serialisation ─────────────────────────────────────────────────────────
    def get_workflow(self) -> tuple[list[dict], list[dict]]:
        blocks, edges = [], []
        for item in self.scene().items():
            if isinstance(item, BlockItem):
                blocks.append(item.to_dict())
            elif isinstance(item, ArrowItem):
                edges.append({
                    "src":      item.src.block_id,
                    "src_port": item.src_port.side,
                    "dst":      item.dst.block_id,
                    "dst_port": item.dst_port.side,
                })
        return blocks, edges

    def load_workflow(self, blocks: list[dict], edges: list[dict]) -> int:
        """Replace the canvas with a saved graph; returns the edges dropped.

        The whole graph is validated first (parse_workflow) and the canvas is
        cleared only once it has parsed, so a malformed file raises
        ValueError and leaves the canvas exactly as it was.

        An edge is dropped when either end is missing, when it points a block
        at itself, or when its source already has an outgoing arrow. The
        editor cannot draw those, but a hand-edited file can carry them, and
        the compiler follows only one successor per block, so keeping them
        would draw an arrow the firmware never runs.
        """
        blocks, edges = parse_workflow(blocks, edges)
        self.clear()
        by_id: dict[str, BlockItem] = {}
        for d in blocks:
            blk = BlockItem(d["pin"], d["freq"], d["pw"], d["dur"],
                            block_id=d["id"])
            blk.explicit_start = d["start"]
            blk.explicit_end = d["end"]
            blk.zone = d["zone"]
            blk.setPos(d["x"], d["y"])
            self.scene().addItem(blk)
            by_id[d["id"]] = blk
        dropped = 0
        for e in edges:
            src = by_id.get(e["src"])
            dst = by_id.get(e["dst"])
            if src is None or dst is None or src is dst \
                    or src.out_arrow is not None:
                dropped += 1
                continue
            self.scene().addItem(
                ArrowItem(src, src.port(e["src_port"]), dst,
                          dst.port(e["dst_port"])))
        self.refresh_starts()
        return dropped

    def clear(self):
        self.scene().clear()
        self.refresh_starts()


# ── WaveformPreview ───────────────────────────────────────────────────────────
class WaveformPreview(QWidget):
    """One second of the square wave the current freq / pulse-width would emit.

    Exists because a pulse width at or above the period is easy to type by
    accident (10 Hz + 100 ms looks like a 10 ms-per-cycle train but is 100% duty)
    and impossible to spot in the numbers alone.
    """
    WINDOW_MS = 1000.0
    MAX_CYCLES = 400          # drawing cap; a denser train just reads as a band

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(214, 108)
        self._freq = 0.0
        self._pw = 0.0

    def set_params(self, freq: float, pw: float):
        if (freq, pw) != (self._freq, self._pw):
            self._freq, self._pw = freq, pw
            self.update()

    def state(self) -> tuple[str, str]:
        """(kind, caption) — kind is low | train | constant | impossible."""
        f, pw = self._freq, self._pw
        kind, duty = block_mode(f, pw)
        if kind == "low":
            return kind, "pin held LOW"
        if kind == "impossible":
            return kind, f"pulse {pw:g} ms > period {1000.0 / f:g} ms"
        if kind == "constant":
            return kind, f"100% duty — constant ON, not {f:g} Hz"
        return kind, f"{f:g} Hz · {pw:g} ms · {stim_compiler.duty_text(duty)}"

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        kind, caption = self.state()
        bad = kind in ("constant", "impossible")

        m = 7
        area = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m - 15)

        if bad:  # glow rings in the margin around the plot
            for i, alpha in enumerate((80, 50, 26)):
                p.setPen(QPen(QColor(255, 60, 60, alpha), 2))
                p.setBrush(Qt.NoBrush)
                off = i * 2 + 1
                p.drawRoundedRect(area.adjusted(-off, -off, off, off), 5, 5)

        p.setBrush(QBrush(QColor("#0d131b")))
        p.setPen(QPen(QColor("#ff5555") if bad else QColor("#33445a"), 1))
        p.drawRoundedRect(area, 4, 4)

        x0, x1 = area.left() + 7, area.right() - 7
        y_hi, y_lo = area.top() + 11, area.bottom() - 13
        span = x1 - x0

        p.setPen(QPen(QColor("#26333f"), 1, Qt.DotLine))
        p.drawLine(int(x0), int(y_lo), int(x1), int(y_lo))

        path = QPainterPath(QPointF(x0, y_lo))
        if kind == "low":
            path.lineTo(x1, y_lo)
        elif bad:
            # Both cases drive the pin permanently HIGH -- draw what really happens.
            path.lineTo(x0, y_hi)
            path.lineTo(x1, y_hi)
        else:
            period_px = (1000.0 / self._freq) / self.WINDOW_MS * span
            pw_px = self._pw / self.WINDOW_MS * span
            t, n = x0, 0
            while t < x1 and n < self.MAX_CYCLES:
                hi_end = min(t + pw_px, x1)
                path.lineTo(t, y_hi)
                path.lineTo(hi_end, y_hi)
                path.lineTo(hi_end, y_lo)
                t += period_px
                n += 1
                path.lineTo(min(t, x1), y_lo)

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#ff6b6b") if bad else QColor("#5fd0e0"), 1.6))
        p.drawPath(path)

        p.setFont(QFont("Segoe UI", 7))
        p.setPen(QPen(QColor("#4a5a6a")))
        p.drawText(QRectF(x0, y_lo + 1, span, 11), Qt.AlignRight | Qt.AlignTop, "1 s")

        p.setFont(QFont("Segoe UI", 7, QFont.Bold if bad else QFont.Normal))
        p.setPen(QPen(QColor("#ff7777") if bad else QColor("#8fa4b8")))
        p.drawText(QRectF(0, area.bottom() + 2, self.width(), 14),
                   Qt.AlignCenter, caption)


# ── upload worker ─────────────────────────────────────────────────────────────
class _UploadWorker(QThread):
    done = pyqtSignal(bool, str)

    def __init__(self, ino: str, port: str, fqbn: str = stim_compiler.FQBN,
                 parent=None):
        # Parented to the window so the QThread is owned by Qt, not by the
        # single Python reference the done slot drops; a QThread destroyed
        # while its thread is still winding down aborts the process.
        super().__init__(parent)
        self.ino = ino          # kept so the window can record what got flashed
        self._port = port
        self._fqbn = fqbn

    def run(self):
        result = stim_compiler.upload(self.ino, self._port, fqbn=self._fqbn)
        # Read by the done slot, which runs after this assignment: a failure
        # that may have written the flash leaves the board's contents unknown.
        self.touched_board = getattr(result, "touched_board", True)
        self.done.emit(*result)


# ── StimulationWindow ─────────────────────────────────────────────────────────
_BTN = (
    "QPushButton {{ background: {bg}; color: {fg}; border: 1px solid {bd}; "
    "border-radius: 4px; padding: 5px 12px; font-size: 11px; }}"
    "QPushButton:hover {{ background: {hv}; }}"
    "QPushButton:disabled {{ color: #555; border-color: #333; }}"
)


def _btn(text, bg="#2a2a4a", fg="#88aadd", bd="#444", hv="#333366"):
    b = QPushButton(text)
    b.setStyleSheet(_BTN.format(bg=bg, fg=fg, bd=bd, hv=hv))
    return b


def _field(placeholder=""):
    f = QLineEdit()
    f.setPlaceholderText(placeholder)
    f.setFixedWidth(72)
    f.setStyleSheet(
        "QLineEdit { background: #1a1a2e; color: #dcdcdc; border: 1px solid #444; "
        "border-radius: 3px; padding: 3px 6px; font-size: 11px; }"
        "QLineEdit:focus { border-color: #5078c8; }"
    )
    return f


def _lbl(text, color="#aaa"):
    l = QLabel(text)
    l.setStyleSheet(f"color: {color}; font-size: 11px; border: none;")
    return l


class StimulationWindow(QDialog):
    #: True when an Apply starts flashing the board, False when it finishes
    #: either way. The main window listens so it can grey out Record and
    #: Calibrate for the flash, the same as for its own firmware operations.
    uploading_changed = pyqtSignal(bool)

    def __init__(self, get_port: Callable[[], str],
                 get_output_dir: Callable[[], str],
                 get_fps: Callable[[], int] = lambda: 100,
                 is_busy: Callable[[], bool] = lambda: False,
                 board_taken: Callable[[], bool] | None = None,
                 get_safe_pins: Callable[[], list] = lambda: list(
                     STANDALONE_SAFE_LOW_PINS),
                 get_trigger_pins: Callable[[], list] = lambda: [],
                 get_gate_pins: Callable[[], list] = lambda: [],
                 get_board_fqbn: Callable[[], str] = lambda: stim_compiler.FQBN,
                 get_max_pin: Callable[[], int] = lambda: (
                     stim_compiler.MEGA_MAX_DIGITAL_PIN),
                 get_serial: Callable[[], object] | None = None,
                 release_serial: Callable[[], None] = lambda: None,
                 on_applied: Callable[[str], None] = lambda ino: None,
                 on_upload_failed: Callable[[bool], None] = lambda touched: None,
                 zone_host=None,
                 parent=None):
        super().__init__(parent)
        # The main window's side of the closed loop: the cameras' frames and
        # size, the live tracking, and the zones it sends (main_window's
        # _ZoneHost). None for an editor opened on its own, which can save
        # and load zones but not draw them.
        self._zone_host = zone_host
        #: The paradigm's zones by name (closed_loop.Zone), saved and loaded
        #: with it. A block ticked In zone names one.
        self._zones: dict = {}
        #: Whether Create Block makes a zone block, while no block is
        #: selected; and the zone the last one followed.
        self._create_in_zone = False
        self._last_zone: str | None = None
        self._get_port       = get_port
        self._get_output_dir = get_output_dir
        self._get_fps        = get_fps
        self._is_busy        = is_busy
        # True while something other than this editor holds the trigger
        # board: an acquisition is RECORDING or CALIBRATING, or a firmware
        # flash is in flight. _end_test skips its stop write only on this and
        # never on the wider is_busy, because is_busy also covers camera work
        # (a profile switch) that leaves the board untouched, and a looping
        # Test that ends then has nothing else to stop the laser pin. Without
        # the callback _end_test falls back to is_busy: safe against cutting
        # a recording's triggers but over-broad, so main_window must supply
        # it from its acquisition state and firmware worker.
        self._board_taken    = board_taken
        self._get_safe_pins  = get_safe_pins
        # Needed to refuse a stim chain on a camera trigger line, which would
        # silently break cross-camera block-ID alignment. Defaults to empty so a
        # bare editor still works, but main_window MUST pass the profile's pins.
        self._get_trigger_pins = get_trigger_pins
        # The profile's gate_pins: every sketch the editor compiles carries the
        # gate, as the recording-only sketch does, and no block may drive a
        # gate pin. main_window MUST pass them, or an Applied paradigm drops
        # the gate and the board's ack refuses every gated recording.
        self._get_gate_pins = get_gate_pins
        # The profile's board_fqbn and board_max_pin: the board every Apply
        # compiles for and uploads to, and the ceiling of the pin check. The
        # defaults are the Mega 2560's, for an editor opened on its own.
        self._get_board_fqbn = get_board_fqbn
        self._get_max_pin    = get_max_pin
        # The main window's shared link, or None for an editor opened on its
        # own. A shared link that cannot be opened is reported, never replaced
        # by a private one: a second controller would reset the board for the
        # test and leave the main window's link closed for the next Record.
        self._serial_is_shared = get_serial is not None
        self._get_serial     = get_serial if get_serial is not None else (lambda: None)
        self._release_serial = release_serial
        # Called with the .ino source after a successful Apply. The main window
        # keeps it for the session so it can put this paradigm back on the board
        # after a calibration has reflashed it away.
        self._on_applied = on_applied
        # Called with touched_board after a failed Apply. When the flash may
        # have been written, the main window forgets its record of what the
        # board carries, so the next launch reflashes instead of trusting it.
        self._on_upload_failed = on_upload_failed
        self._test_owns_serial = False
        self._selected_block: BlockItem | None   = None
        self._upload_worker:  _UploadWorker | None = None
        # The .ino this editor last successfully uploaded, so Test can tell when
        # the canvas has drifted away from it. NOT the same as "what the board
        # is running": main_window swaps the board between the recording-only
        # and recording+stim sketches per acquisition, so after a calibration
        # the board holds the stim-free sketch while this still holds the
        # paradigm. invalidate_upload() clears it when a reflash fails.
        self._uploaded_ino:   str | None = None
        #: True once an Apply has FAILED and no later Apply has succeeded, i.e.
        #: we positively know the board does not carry this canvas. Distinct
        #: from `_uploaded_ino is None`, which only means "nothing was uploaded
        #: this session" -- a paradigm Applied in an earlier session is still on
        #: the board, so that case must stay recordable.
        self._apply_failed:   bool = False
        self._test_after_upload = False
        self._test_serial: TeensyController | None = None
        self._test_timer:  QTimer | None = None
        self._test_end_at: float | None = None
        #: True once the canvas has changed since it was last saved or loaded.
        #: Load asks before replacing a dirty canvas; closing the dialog only
        #: hides it, so the canvas survives and close does not ask.
        self._dirty = False
        #: Kind of the status line currently shown; see _set_status.
        self._status_kind = "info"

        self.setWindowTitle("Stimulation Editor")
        self.setMinimumSize(860, 560)
        self.setStyleSheet("background: #141428; color: #dcdcdc;")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Vertical)
        splitter.setStyleSheet(
            "QSplitter::handle { background: #333; height: 3px; }")

        self._canvas = StimCanvas()
        self._canvas.block_selected.connect(self._on_block_selected)
        self._canvas.block_double_clicked.connect(self._on_block_double_clicked)
        self._canvas.starts_changed.connect(self._on_starts_changed)
        self._canvas.modified.connect(self._on_canvas_modified)
        splitter.addWidget(self._canvas)

        # ── bottom panel ──────────────────────────────────────────────────────
        bottom = QWidget()
        bottom.setStyleSheet("background: #1a1a2e;")
        bottom.setMinimumHeight(152)
        bottom.setMaximumHeight(188)
        outer = QHBoxLayout(bottom)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(14)

        self._wave = WaveformPreview()
        outer.addWidget(self._wave, alignment=Qt.AlignTop)

        bl = QVBoxLayout()
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        outer.addLayout(bl, stretch=1)

        self._f_pin  = _field("pin")
        self._f_freq = _field("Hz")
        self._f_pw   = _field("ms")
        self._f_dur  = _field("s")
        # What the operator last typed into each field comes back at the next
        # launch. Only typing is stored (textEdited, never a selected block's
        # values), and nothing here reaches the board: a block is made only
        # by Create, and the sketch changes only at Apply.
        for key, f in (("pin", self._f_pin), ("freq", self._f_freq),
                       ("pw", self._f_pw), ("dur", self._f_dur)):
            f.setText(settings.get_text(settings.KEY_STIM_FIELD_PREFIX + key, ""))
            f.textEdited.connect(
                lambda text, k=key: settings.set_value(
                    settings.KEY_STIM_FIELD_PREFIX + k, text))

        self._start_cb = QCheckBox("Starting")
        self._start_cb.setToolTip(
            "Pin the selected block as the start of its sequence.\n"
            "Required for loops, where every block has an incoming arrow.")
        self._start_cb.setEnabled(False)
        self._start_cb.setStyleSheet(
            "QCheckBox { color: #dd8888; font-size: 11px; border: none; }"
            "QCheckBox:disabled { color: #555; }"
            "QCheckBox::indicator { width: 12px; height: 12px; border-radius: 6px; "
            "border: 1px solid #666; background: #1a1a2e; }"
            "QCheckBox::indicator:checked { background: #ee3333; border-color: #ff8888; }"
        )
        self._start_cb.toggled.connect(self._on_start_toggled)

        self._end_cb = QCheckBox("Ending")
        self._end_cb.setToolTip(
            "When this block finishes, stop the recording.\n"
            "One per workflow; a looping chain keeps running until then.")
        self._end_cb.setEnabled(False)
        self._end_cb.setStyleSheet(
            "QCheckBox { color: #bbbbbb; font-size: 11px; border: none; }"
            "QCheckBox:disabled { color: #555; }"
            "QCheckBox::indicator { width: 12px; height: 12px; border-radius: 6px; "
            "border: 1px solid #666; background: #1a1a2e; }"
            "QCheckBox::indicator:checked { background: #000000; border-color: #dddddd; }"
        )
        self._end_cb.toggled.connect(self._on_end_toggled)

        self._zone_cb = QCheckBox("In zone")
        self._zone_cb.setToolTip(
            "Closed loop: the block pulses only while the live tracker\n"
            "finds a mouse in its zone, and holds its pin LOW otherwise.\n"
            "Ticked with no block selected, Create Block opens the zones\n"
            "to pick or draw the block's zone. Double-click a zone block to\n"
            "change its zone. Needs the profile's closed_loop block.")
        self._zone_cb.setEnabled(self._zone_host is not None)
        self._zone_cb.setStyleSheet(
            "QCheckBox { color: #e0c060; font-size: 11px; border: none; }"
            "QCheckBox:disabled { color: #555; }"
            "QCheckBox::indicator { width: 12px; height: 12px; border-radius: 3px; "
            "border: 1px solid #666; background: #1a1a2e; }"
            "QCheckBox::indicator:checked { background: #c8a030; border-color: #f0d080; }"
        )
        self._zone_cb.toggled.connect(self._on_zone_toggled)

        param_row = QHBoxLayout()
        param_row.setSpacing(8)
        for w in [_lbl("Pin"), self._f_pin,
                  _lbl("Freq"), self._f_freq, _lbl("Hz"),
                  _lbl("PW"),   self._f_pw,   _lbl("ms"),
                  _lbl("Dur"), self._f_dur,  _lbl("s")]:
            param_row.addWidget(w)
        param_row.addSpacing(10)
        param_row.addWidget(self._start_cb)
        param_row.addWidget(self._end_cb)
        param_row.addWidget(self._zone_cb)
        create_btn = _btn("Create Block", bg="#1e3a1e", fg="#88dd88",
                          bd="#3a6a3a", hv="#254a25")
        create_btn.clicked.connect(self._on_create)
        # Never narrower than its label: at about 960 px wide, In zone took
        # the room and the layout clipped the button to "sate Blc".
        create_btn.setMinimumWidth(create_btn.sizeHint().width())
        self._create_btn = create_btn
        param_row.addSpacing(12)
        param_row.addWidget(create_btn)
        param_row.addStretch()
        bl.addLayout(param_row)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color: #333; max-height: 1px;")
        bl.addWidget(sep)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        load_btn  = _btn("Load");  load_btn.clicked.connect(self._on_load)
        clear_btn = _btn("Clear"); clear_btn.clicked.connect(self._on_clear)
        self._fit_btn = _btn("Fit")
        self._fit_btn.setToolTip("Show every block (Home)")
        self._fit_btn.clicked.connect(self._canvas.fit_to_content)
        self._zones_btn = _btn("Zones")
        self._zones_btn.setToolTip(
            "Name zones and draw them on the cameras, for blocks ticked "
            "In zone")
        self._zones_btn.clicked.connect(self._on_zones)
        self._zones_btn.setEnabled(self._zone_host is not None)
        self._status_lbl = _lbl("", color="#888")
        self._status_lbl.setSizePolicy(QSizePolicy.Expanding,
                                       QSizePolicy.Preferred)
        save_btn = _btn("Save"); save_btn.clicked.connect(self._on_save)
        self._test_btn = _btn("Test", bg="#1e2e3a", fg="#77bbdd",
                              bd="#3a5a6a", hv="#254050")
        self._test_btn.setToolTip(
            "Run the paradigm on the Arduino with no cameras triggered.")
        self._test_btn.clicked.connect(self._on_test)
        self._apply_btn = _btn("Apply to Arduino",
                               bg="#3a1e1e", fg="#dd8888",
                               bd="#6a3a3a", hv="#4a2525")
        self._apply_btn.clicked.connect(self._on_apply)
        for w in [load_btn, clear_btn, self._fit_btn, self._zones_btn,
                  self._status_lbl,
                  save_btn, self._test_btn, self._apply_btn]:
            btn_row.addWidget(w)
        bl.addLayout(btn_row)

        # RULE: the warning stands under Apply for as long as the editor is
        # open, never as a dialog. REASON: a flash resets the board, its pins
        # float through the bootloader's wait, and a powered laser driver
        # reads a floating pin as ON; a dialog is dismissed once and then not
        # read again.
        self._fiber_note = _lbl(FIBER_NOTE, color="#e0a040")
        self._fiber_note.setToolTip(FIBER_NOTE_DETAIL)
        note_row = QHBoxLayout()
        note_row.addStretch()
        note_row.addWidget(self._fiber_note)
        bl.addLayout(note_row)
        bl.addStretch()

        splitter.addWidget(bottom)
        splitter.setSizes([400, 140])
        root.addWidget(splitter)
        # Never narrower than the parameter row: the splitter lets its panes
        # shrink below their minimum, and the row then squeezes its fields
        # together and pushes Create Block off the window's edge.
        self.setMinimumWidth(max(self.minimumWidth(),
                                 bottom.minimumSizeHint().width()))

        for f in (self._f_pin, self._f_freq, self._f_pw, self._f_dur):
            f.returnPressed.connect(self._on_field_enter)
        for f in (self._f_freq, self._f_pw):
            f.textChanged.connect(self._update_preview)
        self._update_preview()

        # In a QDialog every QPushButton is autoDefault, so Enter in a field was
        # also firing "Create Block" and spawning a duplicate of the block the
        # user was editing.
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)

    # ── block selection ───────────────────────────────────────────────────────
    @pyqtSlot(object)
    def _on_block_selected(self, block):
        self._selected_block = block
        # Reflect the block's flags without re-triggering the setters.
        for cb, flag in ((self._start_cb, "explicit_start"),
                         (self._end_cb, "explicit_end")):
            cb.setEnabled(block is not None)
            cb.blockSignals(True)
            cb.setChecked(bool(block is not None and getattr(block, flag)))
            cb.blockSignals(False)
        # In zone stays usable with nothing selected: then it says whether
        # Create Block makes a zone block.
        self._zone_cb.blockSignals(True)
        self._zone_cb.setChecked(bool(block.zone) if block is not None
                                 else self._create_in_zone)
        self._zone_cb.blockSignals(False)
        if block is not None:
            self._f_pin.setText(str(block.pin))
            self._f_freq.setText(str(block.freq))
            self._f_pw.setText(str(block.pw))
            self._f_dur.setText(str(block.dur))

    def _on_start_toggled(self, checked: bool):
        if self._selected_block is not None:
            self._canvas.set_explicit_start(self._selected_block, checked)

    def _on_end_toggled(self, checked: bool):
        if self._selected_block is not None:
            self._canvas.set_explicit_end(self._selected_block, checked)

    def _on_zone_toggled(self, checked: bool):
        blk = self._selected_block
        if blk is None:
            self._create_in_zone = checked
            return
        if checked and not blk.zone:
            name = self._choose_zone(self._last_zone)
            if name is None:
                self._zone_cb.blockSignals(True)
                self._zone_cb.setChecked(False)
                self._zone_cb.blockSignals(False)
                return
            self._set_block_zone(blk, name)
        elif not checked and blk.zone:
            self._set_block_zone(blk, None)

    def _set_block_zone(self, blk: "BlockItem", name: str | None):
        blk.zone = name
        if name:
            self._last_zone = name
        blk.update()
        # The same signal a start or end change sends, so the status line,
        # the unsaved-changes flag and the Record check see the edit.
        self._canvas.refresh_starts()
        self._canvas.modified.emit()

    def _on_block_double_clicked(self, blk: "BlockItem"):
        if not blk.zone:
            return
        name = self._choose_zone(blk.zone)
        if name is not None and name != blk.zone:
            self._set_block_zone(blk, name)

    # ── zones ────────────────────────────────────────────────────────────────
    def zones(self) -> dict:
        """The paradigm's zones by name (closed_loop.Zone)."""
        return dict(self._zones)

    def _set_zones(self, zones: dict):
        self._zones = dict(zones)
        self._dirty = True
        if self._zone_host is not None:
            self._zone_host.zones_changed(self.zones())
        self._canvas.viewport().update()

    def _zone_editor(self, current: str | None, choose: bool):
        """The zone editor on the main window's cameras, or None with the
        reason shown when zones cannot be drawn here."""
        from gui_app.widgets.zone_editor import ZoneEditor
        host = self._zone_host
        why = ("Zones are drawn on the rig's cameras, which this editor "
               "cannot see when it is opened on its own." if host is None
               else host.unavailable())
        if why:
            QMessageBox.information(self, "Zones are not available", why)
            return None
        w, h = host.frame_size()
        return ZoneEditor(self._zones, w, h, host.n_cameras(), host.frames,
                          get_tracking=host.tracking, watch=host.watch,
                          current=current, choose=choose,
                          locked=host.locked(),
                          get_rules=getattr(host, "rules", None), parent=self)

    def _choose_zone(self, current: str | None) -> str | None:
        """Open the zone editor to pick (or draw) a block's zone. Returns its
        name, or None when the operator cancels."""
        ed = self._zone_editor(current, choose=True)
        if ed is None or ed.exec_() != QDialog.Accepted:
            return None
        self._set_zones(ed.result_zones())
        return ed.chosen()

    def _on_zones(self):
        """The Zones button: edit every zone, without picking one."""
        ed = self._zone_editor(self._last_zone, choose=False)
        if ed is not None and ed.exec_() == QDialog.Accepted:
            self._set_zones(ed.result_zones())

    def _num(self, field) -> float:
        try:
            return float(field.text())
        except ValueError:
            return 0.0

    def _update_preview(self):
        self._wave.set_params(self._num(self._f_freq), self._num(self._f_pw))

    @pyqtSlot(int)
    def _on_starts_changed(self, n_stuck: int):
        """Recompute the canvas diagnostic shown in the status line.

        The wording comes from _blocking_problem, the same text Apply, Test
        and Record refuse with, so the status can never describe a problem
        differently from the dialog that later blocks on it. Priority: a
        canvas error beats everything; a notice about the board (from
        invalidate_upload or a failed upload) survives canvas edits; the
        end-time line and a stale diagnostic are replaced freely.
        """
        problem = self._blocking_problem()
        if problem:
            first = problem.split("\n\n")[0]
            self._set_status(first, error=True, kind="diagnostic")
            self._status_lbl.setToolTip(problem)
            return
        self._status_lbl.setToolTip("")
        blocks, edges = self._canvas.get_workflow()
        end_t = stim_compiler.end_time_s(blocks, edges)
        if any(b.get("end") for b in blocks) and end_t is None:
            self._set_status(
                "The 'Ending' block is not reachable from any start — the "
                "recording will not stop on its own.", error=True,
                kind="diagnostic")
            return
        if self._status_kind == "notice":
            return
        if end_t:
            self._set_status(f"Recording will stop {end_t:g} s after start.",
                             kind="diagnostic")
        elif self._status_kind == "diagnostic":
            self._set_status("", kind="diagnostic")

    def _on_canvas_modified(self):
        self._dirty = True

    def has_unsaved_changes(self) -> bool:
        """True when the canvas changed since it was last saved or loaded."""
        return self._dirty and bool(self._canvas.blocks())

    def end_time_s(self) -> float | None:
        """Seconds after record start at which the paradigm's end block finishes."""
        blocks, edges = self._canvas.get_workflow()
        return stim_compiler.end_time_s(blocks, edges)

    def _compile(self) -> str:
        blocks, edges = self._canvas.get_workflow()
        return stim_compiler.compile_ino(blocks, edges, self._get_safe_pins(),
                                         self._get_trigger_pins(),
                                         self._get_max_pin(),
                                         gate_pins=self._get_gate_pins())

    def _blocking_problem(self) -> str | None:
        """Reason this workflow must not be uploaded or run, or None."""
        blocks, edges = self._canvas.get_workflow()
        _, needs = stim_compiler.resolve_starts(blocks, edges)
        if needs:
            return (f"{len(needs)} block(s) form a loop with no starting block, "
                    f"so they would never run.\n\nSelect one and tick 'Starting'.")
        # Refuse before compile_ino raises, so the user gets an explanation
        # rather than a traceback. This is the only known way to silently break
        # the rig's core assumption that block ID N is the same instant on every
        # camera, so it blocks Apply, Test and Record.
        bad = stim_compiler.forbidden_pin_uses(blocks, self._get_trigger_pins(),
                                               self._get_max_pin(),
                                               self._get_gate_pins())
        if bad:
            return "\n\n".join(
                [f"Pin {p} cannot carry a stim waveform: {why}." for p, why in bad]
                + ["Move the block to a free pin."])
        # Numbers the firmware cannot execute as written, and graph shapes it
        # cannot turn into chains. Asked here, between the pin check and the
        # conflict check, because compile_ino refuses both with a ValueError:
        # without this the refusal reaches the operator as the launcher's
        # generic error box with a traceback in it, and every one of these is
        # otherwise SILENT on the board — the sketch runs, the trace says the
        # pin was driven, and the pin did something else.
        params = stim_compiler.parameter_problems(blocks)
        if params:
            return "\n\n".join(
                [f"Block {bid}: {why}." for bid, why in params]
                + ["Correct the numbers, or delete the block."])
        shape = stim_compiler.structural_problems(blocks, edges)
        if shape:
            return "\n\n".join(s[:1].upper() + s[1:] + "." for s in shape)
        clash = stim_compiler.pin_conflicts(blocks, edges)
        if clash:
            pins = ", ".join(str(p) for p in clash)
            # One message, because a real merge never reaches here: a block two
            # chains reach is named by structural_problems() above (as a fan-in,
            # or as a block no chain reaches when the second source feeds a
            # flagged start), and that check returns first. Counting incoming
            # ARROWS here instead would misread the one shape that does get
            # this far — a chain looping back onto its own lead-in, which has
            # two incoming arrows and exactly one chain — and blame a merge for
            # a conflict that is really with some other chain on the same pin.
            return (f"Pin {pins} is driven by more than one chain.\n\nChains run "
                    f"at the same time, so they would fight over the output and "
                    f"the waveform would be neither one. Give each chain its own "
                    f"pin, or put them in sequence as a single chain.\n\nChains "
                    f"can share a pin when every block that drives it follows a "
                    f"zone, each zone on it in one chain only. The pin then "
                    f"follows the zone the animal entered last.")
        followed = sorted({stim_compiler.zone_of(b) for b in blocks
                           if stim_compiler.is_zone_block(b)})
        if followed:
            why = (self._zone_host.unavailable()
                   if self._zone_host is not None else None)
            if why:
                return why
            bare = [z for z in followed
                    if z not in self._zones or self._zones[z].empty]
            if bare:
                return (f"Zone {', '.join(bare)} has no shapes, so the blocks "
                        f"that follow it would never pulse.\n\nDouble-click "
                        f"such a block to draw its zone, or untick In zone.")
        return None

    def invalidate_upload(self, reason: str = ""):
        """Forget that this canvas is on the board, because it no longer is.

        Called when something outside the editor reflashes the board or fails
        to. Test compares the canvas with `_uploaded_ino` to decide whether an
        upload is needed, so a stale value lets Test drive a board whose
        sketch has no chains and report nothing. `None` is the honest state.

        The status names what each button does next rather than demanding a
        re-Apply: the main window swaps sketches per acquisition on its own,
        so Record needs no Apply unless the paradigm changed, while Test
        always asks to upload once nothing is known to be on the board.
        """
        self._uploaded_ino = None
        self._set_status(
            f"The board no longer holds this editor's last upload"
            f"{' — ' + reason if reason else ''}. Record flashes the right "
            f"sketch on its own; Test will ask to upload first.",
            error=True, kind="notice")

    def is_uploading(self) -> bool:
        """True while arduino-cli is compiling/flashing the board.

        An Apply runs with the main window at IDLE and not busy, so nothing else
        knows it is happening. Quitting during the ~30 s flash would destroy a
        running QThread and can kill avrdude mid-write, leaving the Mega with no
        `allStimLow()` boot guard — a laser pin floating on the next power-up.
        """
        return (self._upload_worker is not None
                and self._upload_worker.isRunning())

    def is_testing(self) -> bool:
        """True while a bench Test is driving the board.

        A Test borrows the main window's serial link and arms a timer whose
        expiry sends the board a stop. An acquisition started meanwhile would
        have its triggers cut by that stop, so the main window refuses Record
        and Calibrate while this is True.
        """
        return self._test_timer is not None

    def record_blocker(self) -> str | None:
        """Reason an acquisition must not start with this workflow, or None.

        Record does not compile anything; it runs whatever the main window put
        on the board. The canvas is nevertheless what `stim_paradigm.json` and
        `stim_trace.csv` describe, so the canvas is checked here for anything
        that would make that description wrong or the recording unsafe:

        - An upload in flight: arduino-cli holds the serial port, so opening
          it for the acquisition fails or stalls the UI, and a second flash
          on the same port leaves the board in an unknown state.
        - A failed Apply: the board does not carry this canvas, so the trace
          would label frames as stimulated when nothing fired. Only a known
          failure blocks; `_uploaded_ino is None` does not, because the main
          window clears it after every calibration while still holding the
          applied paradigm it will flash back for the recording. Whether the
          canvas matches that held paradigm is the main window's check, made
          against `firmware_source()`.
        - A forbidden or contested pin: a stim waveform on a camera trigger
          line breaks the block-ID identity every downstream consumer assumes.
        """
        if self.is_uploading():
            return ("A firmware upload is in progress (~30 s). Wait for it to "
                    "finish.\n\narduino-cli holds the board's serial port until "
                    "the flash completes; starting an acquisition now cannot "
                    "open the port and a second flash on the same port would "
                    "leave the board in an unknown state.")
        if self._apply_failed:
            return ("The last Apply FAILED, so the board does not carry this "
                    "paradigm.\n\nRecording now would produce a session "
                    "labelled as stimulated in which nothing was actually "
                    "driven. Press Apply again and let it succeed first.\n\n"
                    "If arduino-cli reported a port error, close anything else "
                    "using the board's serial port and retry.")
        return self._blocking_problem()

    def provenance(self, flashed_source: str | None = None) -> dict:
        """Everything needed to reconstruct what the animal actually received.

        `flashed_source` is the exact sketch text the main window put on the
        board for this acquisition. `matches_uploaded_firmware` is then the
        canvas compared with that sketch, which is the only comparison that
        answers "did the animal receive what this file describes". Without
        it the editor falls back to its own last successful upload, and to
        None when it has none, because the editor cannot see what the main
        window swapped onto the board.
        """
        blocks, edges = self._canvas.get_workflow()
        # Must pass trigger_pins and the pin ceiling, same as _compile().
        # Otherwise the two compile calls disagree: this one succeeds on a
        # forbidden-pin graph while firmware_source() raises, so
        # stim_paradigm.json gets written and the .ino beside it does not — a
        # half-described session.
        ino = stim_compiler.compile_ino(blocks, edges, self._get_safe_pins(),
                                        self._get_trigger_pins(),
                                        self._get_max_pin(),
                                        gate_pins=self._get_gate_pins())
        reference = flashed_source if flashed_source is not None \
            else self._uploaded_ino
        matches = None if reference is None else (ino == reference)
        out = {
            "saved_by": "Panopticon Stimulation Editor",
            "safe_low_pins": list(self._get_safe_pins()),
            "end_time_s": stim_compiler.end_time_s(blocks, edges),
            "matches_uploaded_firmware": matches,
            "firmware_sha256": stim_compiler.sketch_sha(ino),
            "chains": stim_compiler.describe(blocks, edges),
            "blocks": blocks,
            "edges": edges,
        }
        # The zones the In zone blocks follow, as drawn on their cameras.
        # Only a paradigm with zones carries the key, so every other record
        # reads as it did before zones existed.
        if self._zones:
            out["zones"] = self._zones_dict()
        return out

    def _zones_dict(self) -> dict:
        from gui_app.closed_loop import zones_to_dict
        w, h = (self._zone_host.frame_size() if self._zone_host is not None
                else self._zone_frame_size)
        return zones_to_dict(self._zones, w, h)

    #: The frame size a standalone editor keeps loaded zones at.
    _zone_frame_size = (0, 0)

    def _parse_zones(self, raw) -> dict:
        """A paradigm file's zones, checked against this rig's cameras."""
        from gui_app.closed_loop import zones_from_dict
        if not raw:
            return {}
        host = self._zone_host
        if host is None:
            size = raw.get("frame_size") or [0, 0]
            self._zone_frame_size = tuple(size)
            return zones_from_dict(raw, *size)
        w, h = host.frame_size()
        return zones_from_dict(raw, w, h, host.n_cameras())

    def firmware_source(self) -> str:
        return self._compile()

    def _read_params(self, defaults: bool) -> tuple[int, float, float, float] | None:
        """Parse the four parameter fields, or report why they are invalid.

        With `defaults` a blank freq/pw reads as 0 and a blank duration as 1 s,
        which is how Create fills in what the operator left out; an edit of
        an existing block takes the fields as typed. The pin has no default
        either way: coercing a blank pin to 0 puts a block on the Mega's UART
        RX0 and garbles the link to the board. A duration must be positive,
        because a zero-length step compiles to a chain that never advances;
        a negative frequency or pulse width has no waveform. Each refusal
        is a ``diagnostic`` status, so the next canvas refresh clears it
        instead of leaving a stale error standing over a later accepted edit.
        """
        if not self._f_pin.text().strip():
            self._set_status("Enter a pin number.", error=True,
                             kind="diagnostic")
            return None
        try:
            pin  = int(self._f_pin.text())
            freq = float(self._f_freq.text() or ("0" if defaults else ""))
            pw   = float(self._f_pw.text()   or ("0" if defaults else ""))
            dur  = float(self._f_dur.text()  or ("1" if defaults else ""))
        except ValueError:
            self._set_status("Invalid parameters.", error=True,
                             kind="diagnostic")
            return None
        if dur <= 0:
            self._set_status("Invalid parameters: duration must be > 0 s.",
                             error=True, kind="diagnostic")
            return None
        if freq < 0 or pw < 0:
            self._set_status("Invalid parameters: frequency and pulse width "
                             "cannot be negative.", error=True,
                             kind="diagnostic")
            return None
        return pin, freq, pw, dur

    def _on_field_enter(self):
        """Enter edits the selected block, or creates one when nothing is selected."""
        if self._selected_block is None:
            self._on_create()
            return
        params = self._read_params(defaults=False)
        if params is None:
            return
        blk = self._selected_block
        blk.pin, blk.freq, blk.pw, blk.dur = params
        blk.update()
        # The edit can create or remove a pin conflict and moves the end time,
        # so the diagnostics are recomputed the same as for any other edit.
        # refresh_starts alone decides the status line: clearing it here
        # first would downgrade a board notice to info and wipe it.
        self._canvas.refresh_starts()

    # ── create ────────────────────────────────────────────────────────────────
    def _on_create(self):
        params = self._read_params(defaults=True)
        if params is None:
            return
        zone = None
        if self._zone_cb.isChecked() and self._selected_block is None:
            zone = self._choose_zone(self._last_zone)
            if zone is None:
                self._set_status("No zone was chosen, so no block was created.",
                                 kind="notice")
                return
        blk = self._canvas.add_block(*params)
        if zone:
            self._set_block_zone(blk, zone)

    def _on_clear(self):
        if QMessageBox.question(
            self, "Clear", "Remove all blocks and connections?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes:
            self._canvas.clear()
            self._dirty = False

    # ── save ─────────────────────────────────────────────────────────────────
    def _on_save(self):
        default = str(Path(self._get_output_dir()) / "stim_config.json")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Stimulus Config", default, "JSON (*.json)")
        if not path:
            return
        # The file dialog already confirms an overwrite, so no second prompt.
        # Written as UTF-8 to match the firmware beside it and the loader, and
        # a write failure is reported by path rather than as a traceback.
        p = Path(path)
        blocks, edges = self._canvas.get_workflow()
        data = {"blocks": blocks, "edges": edges}
        if self._zones:
            data["zones"] = self._zones_dict()
        try:
            p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError as e:
            self._set_status(f"Could not save {p.name}.", error=True)
            QMessageBox.critical(
                self, "Save failed", f"Could not write {p}:\n\n{e}")
            return
        self._dirty = False
        self._set_status(f"Saved to {p.name}")

    # ── load ─────────────────────────────────────────────────────────────────
    def _on_load(self):
        # Load replaces the whole canvas, so unsaved work is asked about first,
        # before the file dialog, the same as Clear asks.
        if self.has_unsaved_changes():
            if QMessageBox.question(
                self, "Discard changes?",
                "The canvas has changes that were not saved. Loading a file "
                "replaces it.\n\nDiscard the unsaved changes?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Stimulus Config",
            str(self._get_output_dir()), "JSON (*.json)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("the file holds no 'blocks' and 'edges'")
            # The zones first: a file whose zones belong to another rig's
            # cameras is refused before the canvas changes.
            zones = self._parse_zones(data.get("zones"))
            dropped = self._canvas.load_workflow(
                data.get("blocks", []), data.get("edges", []))
            self._set_zones(zones)
        except Exception as e:
            QMessageBox.critical(
                self, "Load failed",
                f"{Path(path).name} could not be loaded: {e}\n\nThe canvas "
                f"has been left as it was.")
            return
        self._dirty = False
        # A saved file can lay its blocks out far past the window, so show
        # all of them.
        self._canvas.fit_to_content()
        if dropped:
            self._set_status(
                f"Loaded {Path(path).name} — dropped {dropped} invalid edge(s) "
                f"(a block can have one outgoing arrow).", error=True,
                kind="notice")
        else:
            self._set_status(f"Loaded {Path(path).name}")

    # ── apply (upload) ────────────────────────────────────────────────────────
    def _on_apply(self):
        problem = self._blocking_problem()
        if problem:
            QMessageBox.warning(self, "Cannot upload", problem)
            return
        self._start_upload(self._compile())

    def _start_upload(self, ino: str):
        if self._is_busy():
            QMessageBox.information(
                self, "Busy",
                "Something else is using the serial port — either a running "
                "acquisition or a firmware flash.\n\nWait for it to finish, or "
                "stop the acquisition, then upload again. Two uploads to the "
                "same port at once leave the board in an unknown state.")
            self._test_after_upload = False
            return
        self._apply_btn.setEnabled(False)
        self._test_btn.setEnabled(False)
        self._set_status("Compiling + uploading… (~30 s)")
        # arduino-cli needs the serial port to itself. NOT reopened lazily —
        # _on_upload_done retakes it immediately; see the comment there.
        self._release_serial()
        self._upload_worker = _UploadWorker(ino, self._get_port(),
                                            self._get_board_fqbn(), parent=self)
        self._upload_worker.done.connect(self._on_upload_done)
        self._upload_worker.start()
        self.uploading_changed.emit(True)

    @pyqtSlot(bool, str)
    def _on_upload_done(self, ok: bool, msg: str):
        self._apply_btn.setEnabled(True)
        self._test_btn.setEnabled(True)
        worker, self._upload_worker = self._upload_worker, None
        ino = getattr(worker, "ino", None)
        # A worker that cannot say is treated as having written the flash:
        # an unknown board must be reflashed, never trusted.
        touched = bool(getattr(worker, "touched_board", True))
        if worker is not None:
            # done is emitted from inside run(), so the thread is still
            # winding down when this slot runs; wait for it before the object
            # can be collected, because destroying a running QThread aborts.
            worker.wait()
            worker.deleteLater()
        self.uploading_changed.emit(False)
        if not ok:
            self._test_after_upload = False
            self._apply_failed = True
            if touched:
                # The flash may be half-written, so nothing this editor
                # uploaded before is known to be on the board any more.
                self._uploaded_ino = None
            try:
                self._on_upload_failed(touched)
            except Exception as e:
                print(f"[stim] could not report the failed upload: {e}",
                      flush=True)
            # RULE: whoever released the port reclaims it on every path out.
            # REASON: left released, the next Record reopens it, and the
            # open resets the board and floats the laser pin inside the
            # experiment.
            reclaimed = self._get_serial() is not None
            self._set_status("Upload failed — see details." + (
                "" if reclaimed or not self._serial_is_shared else
                " The serial port could not be reopened."), error=True,
                kind="notice")
            QMessageBox.critical(self, "Upload failed", msg)
            return
        self._apply_failed = False
        self._uploaded_ino = ino
        # Hand the applied paradigm to the main window. It records what the
        # board now holds and keeps the source for the session, so a later
        # calibration can reflash it away and a later recording can put it back
        # without the user pressing Apply again.
        try:
            self._on_applied(ino)
        except Exception as e:
            print(f"[stim] could not register the applied paradigm: {e}",
                  flush=True)
        # Retake the port straight away. Reopening resets the board, so letting
        # the next Record do it would put that flash back into the experiment;
        # here it lands during Apply, alongside the reset avrdude already did.
        reclaimed = self._get_serial() is not None
        if self._test_after_upload:
            self._test_after_upload = False
            self._begin_test()
        elif not reclaimed and self._serial_is_shared:
            self._set_status(
                "Upload successful, but the serial port could not be "
                "reopened. Record reopens it, which resets the board: "
                "switch off what the stimulation pins drive first.", error=True, kind="notice")
        elif ino == stim_compiler.recording_only_sketch(
                self._get_safe_pins(), self._get_trigger_pins(),
                self._get_gate_pins(), self._get_max_pin()):
            # An empty canvas compiles to the recording-only sketch, so this
            # Apply turned stimulation off; "run paradigm" would say otherwise.
            self._set_status(UPLOAD_OK_NONE)
        else:
            self._set_status(UPLOAD_OK)

    # ── test run (no cameras) ────────────────────────────────────────────────
    def _on_test(self):
        if self._test_timer is not None:
            self._end_test("Test stopped.")
            return
        if self._is_busy():
            QMessageBox.information(
                self, "Busy",
                "Stop the current acquisition before running a stimulation test.")
            return
        if self._apply_failed:
            # The same refusal record_blocker() gives Record and Calibrate: a
            # Test drives the laser pin with whatever the board now carries.
            QMessageBox.warning(
                self, "Apply first",
                "The last Apply failed, so what the trigger board carries is "
                "unknown.\n\nPress Apply and let it succeed before testing.")
            return
        blocks, edges = self._canvas.get_workflow()
        if not blocks:
            QMessageBox.information(self, "Nothing to test",
                                    "Create at least one block first.")
            return
        problem = self._blocking_problem()
        if problem:
            QMessageBox.warning(self, "Cannot test", problem)
            return
        ino = self._compile()
        if ino != self._uploaded_ino:
            # The sequence lives in the sketch, so an un-uploaded edit would
            # silently test the previous paradigm. The wording says which case
            # applies: nothing known on the board, or a canvas that drifted.
            if self._uploaded_ino is None:
                text = ("Nothing has been uploaded from this editor since the "
                        "board was last flashed, so it may hold a different "
                        "paradigm or none at all.\n\nUpload and then test? "
                        "(~30 s)")
            else:
                text = ("The workflow has changed since the last upload, so the "
                        "board is still running the previous paradigm.\n\n"
                        "Upload and then test? (~30 s)")
            if QMessageBox.question(
                self, "Upload first?", text,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            ) != QMessageBox.Yes:
                return
            self._test_after_upload = True
            self._start_upload(ino)
            return
        self._begin_test()

    def _begin_test(self):
        port = self._get_port()
        # Prefer the main window's shared link so we don't reset the board (and
        # flash the laser) just to run a test; fall back to our own connection
        # when the editor is used standalone.
        shared = self._get_serial()
        if shared is not None:
            self._test_serial, self._test_owns_serial = shared, False
        elif self._serial_is_shared:
            self._set_status(f"Could not open {port}.", error=True)
            QMessageBox.critical(
                self, "Serial port",
                f"The trigger board's serial port {port} could not be opened, "
                f"so the test did not start.\n\nClose the Arduino Serial "
                f"Monitor or any other app holding it, check the cable, then "
                f"test again.")
            return
        else:
            self._test_serial = TeensyController(port=port)
            self._test_owns_serial = True
            # One attempt: this runs on the UI thread, and each failed open
            # waits a second.
            if not self._test_serial.open(retries=1):
                self._test_serial = None
                self._set_status(f"Could not open {port}.", error=True)
                QMessageBox.critical(
                    self, "Serial port",
                    f"Could not open {port}.\nClose the Arduino Serial Monitor or "
                    f"any other app holding it.")
                return
        # Zero camera pins: the sketch's cam loops iterate over nothing, so the
        # paradigm runs on its own with no TTLs going out to the cameras.
        if not self._test_serial.start_triggers([], int(self._get_fps())):
            self._end_test("Board did not acknowledge the test command.")
            QMessageBox.critical(
                self, "No response",
                "The trigger board did not acknowledge the start command, so the "
                "paradigm would not run.\n\nCheck the Arduino is connected and "
                "running the Panopticon sketch.")
            return
        dur = stim_compiler.test_duration_s(*self._canvas.get_workflow())
        # Absolute deadline rather than a per-tick subtraction, so a slow UI
        # thread can't stretch the run.
        self._test_end_at = (time.monotonic() + dur) if dur else None
        self._test_btn.setText("Stop Test")
        self._apply_btn.setEnabled(False)
        self._test_timer = QTimer(self)
        self._test_timer.timeout.connect(self._tick_test)
        self._test_timer.start(250)
        self._tick_test()

    def _tick_test(self):
        if self._test_end_at is None:
            self._set_status("Testing — looping, press Stop Test to end.")
            return
        left = self._test_end_at - time.monotonic()
        if left <= 0:
            self._end_test("Test complete.")
            return
        self._set_status(f"Testing — {left:.0f} s remaining.")

    def _board_is_taken(self) -> bool:
        """True when the shared link a test borrowed is no longer this editor's to write to.

        A closed link means a flash released it; the board_taken callback
        means an acquisition or flash holds the board. Without the callback
        the wider is_busy stands in. The link is inspected directly rather
        than through get_serial, because the main window's get_serial opens
        the port as a side effect and would fight arduino-cli mid-flash.
        """
        if not self._test_serial.is_open:
            return True
        if self._board_taken is not None:
            return self._board_taken()
        return self._is_busy()

    def _end_test(self, message: str) -> bool:
        """Stop a running test; returns False when the board did not confirm.

        No stop is written when something else holds the board: a closed
        shared link means a flash released it, so the write could only fail
        and raise a false alarm; board_taken() means an acquisition's own
        start replaced the test's configuration, and a stop now would cut
        the recording's camera triggers. The main window being busy with a
        camera operation is not a reason to skip: the board is untouched and
        this write is the only thing that stops a looping chain.
        """
        if self._test_timer is not None:
            self._test_timer.stop()
            self._test_timer = None
        stopped = True
        superseded = False
        if self._test_serial is not None:
            if not self._test_owns_serial and self._board_is_taken():
                superseded = True
            else:
                # The most laser-exposed stop in the application: a bench Test
                # drives the stim pin with no cameras and no recording, and a
                # looping chain has no end time, so this single write is the
                # ONLY thing that stops it. Reporting "Test stopped." when the
                # write failed is worse than not reporting at all.
                stopped = self._test_serial.stop_triggers([])
            if self._test_owns_serial:      # never close the main window's link
                self._test_serial.close()
            self._test_serial = None
            self._test_owns_serial = False
        self._test_end_at = None
        self._test_btn.setText("Test")
        self._apply_btn.setEnabled(True)
        if superseded:
            self._set_status("Test superseded — an acquisition or flash took "
                             "the board, so no stop was sent.", error=True)
        elif not stopped:
            self._set_status("STOP NOT CONFIRMED — stim may still be running.",
                             error=True, kind="notice")
            QMessageBox.critical(
                self, "Stim may still be running",
                "The trigger board did not accept the stop command.\n\n"
                "Any stim chain — including a looping one, which never ends on "
                "its own — may still be driving its pin.\n\n"
                "Power-cycle the trigger board and switch off what the stimulation pins drive before "
                "continuing.")
        else:
            self._set_status(message)
        return stopped

    def closeEvent(self, event):
        if not self._can_dismiss():
            event.ignore()
            return
        # QDialog.closeEvent re-enters reject() and ignores the close while
        # the dialog is still visible afterwards; with reject() routed to
        # close() that nested call is a no-op and the dialog would never
        # hide. done() is what reject() ends in: it hides and emits finished.
        self.done(QDialog.Rejected)
        event.accept()

    def _set_status(self, text: str, error: bool = False, kind: str = "info"):
        """Show text in the status line.

        `kind` decides what may replace the text later: ``diagnostic`` is a
        statement about the canvas and is recomputed on every edit; ``notice``
        is a statement about the board (a reflash, a failed upload, a stop
        that was not confirmed) and survives canvas edits until another
        status is set explicitly; ``info`` is transient and yields to either.
        """
        color = "#dd6666" if error else "#88aabb"
        self._status_kind = kind
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(
            f"color: {color}; font-size: 11px; border: none;")

    def get_workflow(self) -> tuple[list[dict], list[dict]]:
        return self._canvas.get_workflow()

    # ── dialog lifecycle ──────────────────────────────────────────────────────
    def keyPressEvent(self, event):
        # Escape never hides the editor. QDialog's default binds it to
        # reject(), and a hidden editor with a test running has its only Stop
        # control out of sight; here it only clears the canvas selection.
        if event.key() == Qt.Key_Escape:
            self._canvas.scene().clearSelection()
            event.accept()
            return
        super().keyPressEvent(event)

    def reject(self):
        # Every way of dismissing the dialog goes through closeEvent, because
        # QDialog.reject() hides without one and closeEvent is where a running
        # test is stopped.
        self.close()

    def _can_dismiss(self) -> bool:
        """Stop a running test and ask about unsaved work; False keeps the dialog.

        Closing hides the dialog, so it acts as Stop Test; the dialog stays
        up when the board did not confirm the stop, because the operator
        must see the warning that stim may still be running. The dialog
        outlives a close unless it is set to delete on close, in which case
        the canvas goes with it and unsaved work is asked about.
        """
        if self.is_testing() and not self._end_test("Test stopped."):
            return False
        if self.testAttribute(Qt.WA_DeleteOnClose) and self.has_unsaved_changes():
            if QMessageBox.question(
                self, "Discard changes?",
                "The canvas has changes that were not saved.\n\nClose and "
                "discard them?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return False
        return True
