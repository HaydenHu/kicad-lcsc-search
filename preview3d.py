"""Lightweight 3D preview of EasyEDA component models, using wx.DC only.

EasyEDA's 3D endpoint returns an OBJ-like text where every three ``v`` lines
form one triangle, immediately followed by a ``newmtl`` block carrying the
triangle's diffuse colour (``Kd``).  Standard OBJ ``f`` / ``usemtl`` files are
also supported.  No OpenGL, numpy or matplotlib is needed: the panel projects
and shades the triangles itself (painter's algorithm), which works reliably
inside KiCad's embedded wxPython plugin environment.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

try:
    import numpy as np
except ImportError:  # numpy is optional; painter's algorithm is the fallback
    np = None

try:
    import wx
except ImportError:  # allows parsing/unit-testing without wxPython
    wx = None

from lcsc_i18n import T


@dataclass
class Triangle:
    verts: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]
    color: tuple[float, float, float]  # 0..1 RGB


@dataclass
class PadGeometry:
    """One footprint pad in mm, relative to the EasyEDA canvas origin."""

    cx: float
    cy: float
    width: float
    height: float
    rotation: float = 0.0
    shape: str = "RECT"
    hole_radius: float = 0.0
    hole_length: float = 0.0  # full slot length of an oval drill (mm); 0 for round
    hole_slot: tuple[float, float] = (0.0, 0.0)  # slot centreline vector (mm, pad XY)
    side: str = "top"  # "top" (F.Cu), "bottom" (B.Cu) or "both" (through-hole)

# Copper pad colour (slightly warm gold, like KiCad's 3D viewer).
PAD_COLOR = (0.86, 0.68, 0.28)
BOTTOM_PAD_COLOR = (0.74, 0.58, 0.24)
# Plated copper barrel inside a through-hole (connects top and bottom lands).
BARREL_COLOR = (0.93, 0.64, 0.26)
# Standard 1.6 mm PCB: separates top and bottom copper planes so a pad is not
# drawn on top of its opposite-side counterpart.
BOARD_THICKNESS = 1.6
HOLE_SEGMENTS = 24


def _fan_triangles(
    points: list[tuple[float, float]], z: float, color: tuple[float, float, float]
) -> list[Triangle]:
    """Triangulate a convex polygon lying in the XY plane at *z*."""
    out: list[Triangle] = []
    for i in range(1, len(points) - 1):
        out.append(Triangle(((points[0][0], points[0][1], z),
                             (points[i][0], points[i][1], z),
                             (points[i + 1][0], points[i + 1][1], z)), color))
    return out


def _pad_outer_points(pad: PadGeometry, segments: int) -> list[tuple[float, float]]:
    """Return points on the pad outline at evenly spaced angles around its centre."""
    w = max(0.05, float(pad.width))
    h = max(0.05, float(pad.height))
    shape = (pad.shape or "RECT").upper()
    rot = math.radians(-float(pad.rotation or 0.0))
    cr, sr = math.cos(rot), math.sin(rot)

    def xform(dx: float, dy: float) -> tuple[float, float]:
        return (pad.cx + dx * cr - dy * sr, pad.cy + dx * sr + dy * cr)

    pts: list[tuple[float, float]] = []
    for i in range(segments):
        ang = 2.0 * math.pi * i / segments
        ct, st = math.cos(ang), math.sin(ang)
        if shape in ("CIRCLE", "OVAL", "ELLIPSE"):
            # Exact ellipse radius in direction (ct, st).
            r = 1.0 / math.sqrt((ct / (w / 2.0)) ** 2 + (st / (h / 2.0)) ** 2)
        else:
            # Ray/rectangle intersection: clip against the four sides.
            rx = (w / 2.0) / abs(ct) if abs(ct) > 1e-9 else float("inf")
            ry = (h / 2.0) / abs(st) if abs(st) > 1e-9 else float("inf")
            r = min(rx, ry)
        px, py = xform(r * ct, r * st)
        pts.append((px, py))
    # Order by world angle so points pair cleanly with _hole_points() even
    # when the pad is rotated (otherwise annular quads twist across the hole).
    pts.sort(key=lambda p: math.atan2(p[1] - pad.cy, p[0] - pad.cx))
    return pts


def _capsule_radius(
    ct: float, st: float, r: float, hx: float, hy: float
) -> float:
    """Distance from the origin to a capsule boundary along ray (ct, st).

    The capsule is the Minkowski sum of the segment ``[-half_vector, +half_vector]``
    and a disk of radius *r*: a round hole when ``half_vector = (0, 0)``, and an
    oval / elongated slot otherwise.  Both ends are semicircles of radius *r*.
    """
    h = math.hypot(hx, hy)
    if h <= 1e-9:
        return r
    ax, ay = hx / h, hy / h
    cos_a = abs(ct * ax + st * ay)
    sin_a = abs(ct * (-ay) + st * ax)
    # r/sin_a = distance to the straight side; h*cos_a + sqrt(...) to a round end.
    # The two branches meet where h*sin_a == r*cos_a.
    if h * sin_a >= r * cos_a:
        return r / sin_a if sin_a > 1e-9 else h + r
    return h * cos_a + math.sqrt(max(0.0, r * r - (h * sin_a) ** 2))


def _hole_profile(pad: PadGeometry) -> tuple[float, tuple[float, float]]:
    """Return ``(radius, half_slot_vector)`` of the actual drill in *pad* XY.

    EasyEDA encodes an oval plated slot with ``hole_radius`` (half the drill
    width), ``hole_length`` (full tip-to-tip length) and ``slot_outline`` /
    ``points`` (the two semicircle centres in canvas coordinates, already
    rotated with the pad).  The half-slot vector is derived from that exact
    centreline when available, otherwise from the pad's long axis.
    """
    r = max(0.0, float(pad.hole_radius or 0.0))
    if r <= 0.02:
        return 0.0, (0.0, 0.0)

    sx, sy = float(pad.hole_slot[0] or 0.0), float(pad.hole_slot[1] or 0.0)
    slot_len = math.hypot(sx, sy)
    if slot_len > 1e-6:
        hx, hy = sx / 2.0, sy / 2.0
    elif float(pad.hole_length or 0.0) > 2.0 * r + 1e-6:
        span = float(pad.hole_length) - 2.0 * r
        ang = math.radians(-float(pad.rotation or 0.0))
        ax, ay = (
            (math.cos(ang), math.sin(ang))
            if pad.width >= pad.height
            else (-math.sin(ang), math.cos(ang))
        )
        hx, hy = ax * span / 2.0, ay * span / 2.0
    else:
        hx, hy = 0.0, 0.0

    # Safety net for malformed data: keep the drill inside the copper land so
    # the annular pad and the barrel wall never fold over themselves.
    n = HOLE_SEGMENTS
    outer = _pad_outer_points(pad, n)
    scale = 1.0
    for i in range(n):
        ang = 2.0 * math.pi * i / n
        ct, st = math.cos(ang), math.sin(ang)
        r_out = math.hypot(outer[i][0] - pad.cx, outer[i][1] - pad.cy)
        r_in = _capsule_radius(ct, st, r, hx, hy)
        if r_in > 0.96 * r_out:
            scale = min(scale, 0.96 * r_out / r_in)
    if scale < 1.0:
        r, hx, hy = r * scale, hx * scale, hy * scale
    return r, (hx, hy)


def _hole_radius(pad: PadGeometry) -> float:
    """Effective drill radius (compatibility helper)."""
    return _hole_profile(pad)[0]


def _hole_points(
    pad: PadGeometry, segments: int
) -> list[tuple[float, float]]:
    """Points on the drill outline, paired by angle with :func:`_pad_outer_points`."""
    r, (hx, hy) = _hole_profile(pad)
    pts: list[tuple[float, float]] = []
    for i in range(segments):
        ang = 2.0 * math.pi * i / segments
        ct, st = math.cos(ang), math.sin(ang)
        d = _capsule_radius(ct, st, r, hx, hy)
        pts.append((pad.cx + d * ct, pad.cy + d * st))
    return pts


def _pad_triangles(
    pad: PadGeometry,
    z: float,
    color: tuple[float, float, float] = PAD_COLOR,
) -> list[Triangle]:
    """Convert one pad into flat copper triangles at depth *z*.

    Through-hole pads (``hole_radius > 0``) are rendered as an annular land
    whose inner opening follows the real drill shape (round or oval slot), so
    the plated barrel wall built by :func:`_barrel_triangles` is visible from
    above and below.
    """
    w = max(0.05, float(pad.width))
    h = max(0.05, float(pad.height))
    shape = (pad.shape or "RECT").upper()
    hole = _hole_radius(pad)

    if hole > 0.0:
        n = HOLE_SEGMENTS
        outer = _pad_outer_points(pad, n)
        inner = _hole_points(pad, n)
        tris: list[Triangle] = []
        for i in range(n):
            j = (i + 1) % n
            o0, o1 = outer[i], outer[j]
            i0, i1 = inner[i], inner[j]
            tris.append(Triangle(
                ((o0[0], o0[1], z), (o1[0], o1[1], z), (i1[0], i1[1], z)), color
            ))
            tris.append(Triangle(
                ((o0[0], o0[1], z), (i1[0], i1[1], z), (i0[0], i0[1], z)), color
            ))
        return tris

    rot = math.radians(-float(pad.rotation or 0.0))
    cr, sr = math.cos(rot), math.sin(rot)

    def xform(dx: float, dy: float) -> tuple[float, float]:
        return (pad.cx + dx * cr - dy * sr, pad.cy + dx * sr + dy * cr)

    if shape in ("CIRCLE", "OVAL", "ELLIPSE"):
        sides = 16 if shape == "CIRCLE" else 12
        pts = [
            xform(w / 2.0 * math.cos(2 * math.pi * i / sides),
                  h / 2.0 * math.sin(2 * math.pi * i / sides))
            for i in range(sides)
        ]
    else:
        pts = [xform(-w / 2, -h / 2), xform(w / 2, -h / 2),
               xform(w / 2, h / 2), xform(-w / 2, h / 2)]
    return _fan_triangles(pts, z, color)


def _barrel_triangles(
    pad: PadGeometry,
    z_top: float,
    z_bottom: float,
    color: tuple[float, float, float] = BARREL_COLOR,
) -> list[Triangle]:
    """Build the plated copper wall lining a through-hole.

    The wall is extruded from the actual drill outline (round cylinder for a
    round hole, stadium-shaped tube for an oval slot) across the full board
    thickness, so it follows the real pad hole instead of a fixed circular
    cylinder.  Its rim matches the inner opening of the top/bottom annular
    lands produced by :func:`_pad_triangles`.
    """
    if _hole_radius(pad) <= 0.0:
        return []
    ring = _hole_points(pad, HOLE_SEGMENTS)
    n = len(ring)
    tris: list[Triangle] = []
    for i in range(n):
        j = (i + 1) % n
        (x0, y0), (x1, y1) = ring[i], ring[j]
        tris.append(Triangle(
            ((x0, y0, z_top), (x1, y1, z_top), (x1, y1, z_bottom)), color
        ))
        tris.append(Triangle(
            ((x0, y0, z_top), (x1, y1, z_bottom), (x0, y0, z_bottom)), color
        ))
    return tris


def _rotate_xyz(
    x: float, y: float, z: float, rx: float, ry: float, rz: float
) -> tuple[float, float, float]:
    """Rotate a point by EasyEDA's model Euler angles (degrees, X→Y→Z)."""
    if rx:
        a = math.radians(rx)
        c, s = math.cos(a), math.sin(a)
        y, z = y * c - z * s, y * s + z * c
    if ry:
        a = math.radians(ry)
        c, s = math.cos(a), math.sin(a)
        x, z = x * c + z * s, -x * s + z * c
    if rz:
        a = math.radians(rz)
        c, s = math.cos(a), math.sin(a)
        x, y = x * c - y * s, x * s + y * c
    return x, y, z


def parse_easyeda_obj(
    text: str,
    pads: list[PadGeometry] | None = None,
    model_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    model_rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> list[Triangle]:
    """Parse EasyEDA / OBJ 3D text into normalised coloured triangles.

    EasyEDA 导出的 OBJ 有两种写法，这里都支持：
      1. 标准索引 OBJ（常见）：先列出所有 ``v`` 顶点，随后 ``usemtl`` + ``f``
         面用 1-based 索引引用顶点；``newmtl``/``Kd``/``endmtl`` 定义材质颜色。
      2. 旧式三角流：每三条 ``v`` 直接构成一个三角形，紧随其后的材质块给它上色。

    旧实现把两种情况混在一起，会把材质定义块之间的普通顶点误当成三角形，
    导致模型出现大量横穿的“破面”。这里先按标准索引解析，只有完全没有 ``f``
    行时才回退到旧式三角流。

    坐标变换与 easyeda2kicad 的 WRL 导出保持一致：先按 ``c_rotation`` 旋转原始
    OBJ，再以旋转后的包围盒居中 XY / 底面归零，叠加 ``c_origin - canvas_origin``
    偏移；最后把 OBJ 的 Y-up 翻转成封装的 Y-down 坐标（与焊盘同一坐标系）。
    """
    if not text:
        return []
    vertices: list[tuple[float, float, float]] = []
    faces: list[tuple[list[int], str]] = []           # (三个顶点索引, usemtl 名称)
    materials: dict[str, tuple[float, float, float]] = {}
    current_mtl: tuple[float, float, float] = (0.78, 0.80, 0.84)
    mtl_name = ""
    use_name = ""
    # 旧式三角流用：每三个 v 构成一个三角形，紧随其后的材质块给它上色
    triple_buf: list[int] = []
    triple_faces: list[list[int]] = []
    triple_colors: list[tuple[float, float, float] | None] = []

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        tag = parts[0]
        if tag == "v" and len(parts) >= 4:
            try:
                vertices.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError:
                continue
            triple_buf.append(len(vertices))  # 1-based 索引
            if len(triple_buf) == 3:
                triple_faces.append(list(triple_buf))
                triple_colors.append(None)
                triple_buf = []
            continue
        if tag == "f" and len(parts) >= 4:
            try:
                idxs = [int(tok.split("/")[0]) for tok in parts[1:4]]
            except ValueError:
                continue
            faces.append((idxs, use_name))
            continue
        if tag == "newmtl":
            mtl_name = parts[1] if len(parts) > 1 else ""
            current_mtl = (0.78, 0.80, 0.84)
            continue
        if tag == "Kd" and len(parts) >= 4:
            try:
                current_mtl = (
                    max(0.0, min(1.0, float(parts[1]))),
                    max(0.0, min(1.0, float(parts[2]))),
                    max(0.0, min(1.0, float(parts[3]))),
                )
            except ValueError:
                pass
            continue
        if tag == "usemtl":
            use_name = parts[1] if len(parts) > 1 else ""
            continue
        if tag == "endmtl":
            if mtl_name:
                materials[mtl_name] = current_mtl
            # 旧式格式：材质块紧跟在三角形之后，给最近一个未上色的三角形赋色
            for ci in range(len(triple_colors) - 1, -1, -1):
                if triple_colors[ci] is None:
                    triple_colors[ci] = current_mtl
                    break
            continue

    if not vertices:
        return []

    # 有 f 行 -> 标准索引 OBJ；否则回退到每三条 v 一个三角形的旧格式
    indexed = bool(faces)
    source = faces if indexed else triple_faces
    if not source and not pads:
        return []

    # Apply EasyEDA's model rotation (c_rotation) to the raw OBJ before
    # measuring its bounding box; models such as many USB-C receptacles carry
    # z=90/180/270 and would otherwise sit rotated relative to the pads.
    rx, ry, rz = (float(model_rotation[i] or 0.0) for i in range(3))
    if rx or ry or rz:
        vertices = [_rotate_xyz(v[0], v[1], v[2], rx, ry, rz) for v in vertices]

    # Match easyeda2kicad's generate_wrl_model(): centre the raw OBJ in XY,
    # rest its bottom at z=0, then apply the EasyEDA placement offset.  The
    # OBJ frame is Y-up while the footprint canvas (and pads) are Y-down, so
    # Y is negated when transforming into the pad frame.
    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    zs = [v[2] for v in vertices]
    off_x = -(min(xs) + max(xs)) / 2.0 + model_offset[0]
    off_y = -(min(ys) + max(ys)) / 2.0 + model_offset[1]
    off_z = -min(zs) + model_offset[2]

    def world(idx: int) -> tuple[float, float, float] | None:
        i = idx - 1
        if i < 0 or i >= len(vertices):
            return None
        x, y, z = vertices[i]
        return (x + off_x, -(y + off_y), z + off_z)

    default = (0.78, 0.80, 0.84)
    world_tris: list[Triangle] = []
    if indexed:
        # source = [(idxs, usemtl_name), ...]
        for idxs, name in source:
            vs = [world(i) for i in idxs]
            if any(v is None for v in vs):
                continue
            if len({tuple(v) for v in vs}) < 3:  # 跳过退化面
                continue
            color = materials.get(name, default)
            world_tris.append(Triangle((vs[0], vs[1], vs[2]), color))  # type: ignore[arg-type]
    else:
        # source = [idxs, ...]，颜色来自紧随其后的材质块
        for idxs, color in zip(source, triple_colors):
            vs = [world(i) for i in idxs]
            if any(v is None for v in vs):
                continue
            if len({tuple(v) for v in vs}) < 3:
                continue
            world_tris.append(Triangle((vs[0], vs[1], vs[2]), color or default))  # type: ignore[arg-type]

    if pads:
        # Solder lands sit on the board surface (just below the component
        # body).  Top-side pads use the upper copper plane; bottom-side and
        # through-hole pads use the lower copper plane, BOARD_THICKNESS below.
        # Through-hole pads also get a plated barrel wall connecting both
        # planes, with open annular lands so the barrel is visible.
        top_z = min(0.0, off_z) - 0.03
        bottom_z = top_z - BOARD_THICKNESS
        for pad in pads:
            side = (pad.side or "top").lower()
            if side in ("top", "both"):
                world_tris.extend(_pad_triangles(pad, top_z, PAD_COLOR))
            if side in ("bottom", "both"):
                world_tris.extend(_pad_triangles(pad, bottom_z, BOTTOM_PAD_COLOR))
            if side in ("top", "bottom", "both") and _hole_radius(pad) > 0.0:
                # Even a single-sided pad with a drill gets a plated wall down
                # to the opposite plane (a plated slot/hole is conductive).
                world_tris.extend(_barrel_triangles(pad, top_z, bottom_z))

    if not world_tris:
        return []

    # Normalise model + pads together to preserve their relative placement.
    all_verts = [v for tri in world_tris for v in tri.verts]
    nx = [v[0] for v in all_verts]
    ny = [v[1] for v in all_verts]
    nz = [v[2] for v in all_verts]
    cx, cy, cz = (min(nx) + max(nx)) / 2, (min(ny) + max(ny)) / 2, (min(nz) + max(nz)) / 2
    span = max(max(nx) - min(nx), max(ny) - min(ny), max(nz) - min(nz), 1e-6)

    def norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
        return ((v[0] - cx) / span, (v[1] - cy) / span, (v[2] - cz) / span)

    return [Triangle(tuple(norm(v) for v in tri.verts), tri.color) for tri in world_tris]  # type: ignore[arg-type]


_PanelBase = wx.Panel if wx is not None else object  # type: ignore[attr-defined]


class Preview3DPanel(_PanelBase):
    """Interactive 3D preview canvas (drag to rotate, wheel to zoom, right-click reset)."""

    def __init__(self, parent):
        super().__init__(parent, style=wx.BORDER_SUNKEN)
        self.triangles: list[Triangle] = []
        # "none" (no model), "loading", "error" or "ready" (triangles painted).
        self._state = "none"
        self.yaw = 35.0
        self.pitch = -28.0
        self.zoom = 1.0
        self._dragging = False
        self._last = (0, 0)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetMinSize((280, 240))
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_down)
        self.Bind(wx.EVT_LEFT_UP, self._on_up)
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_MOUSEWHEEL, self._on_wheel)
        self.Bind(wx.EVT_RIGHT_DOWN, self._on_reset)
        self.Bind(wx.EVT_SIZE, lambda _e: self.Refresh())

    def set_model(
        self,
        obj_text: str,
        pads: list[PadGeometry] | None = None,
        model_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
        model_rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        self.triangles = parse_easyeda_obj(
            obj_text, pads, model_offset, model_rotation
        )
        self._state = "ready" if self.triangles else "error"
        self.zoom = 1.0
        self.Refresh()

    def set_loading(self) -> None:
        """Show a waiting placeholder while the 3D model is being fetched."""
        self.triangles = []
        self._state = "loading"
        self.Refresh()

    def set_no_model(self) -> None:
        """Show the no-model message when the part has no 3D model."""
        self.triangles = []
        self._state = "none"
        self.Refresh()

    def set_error(self) -> None:
        """Show that the part's 3D model exists but could not be loaded."""
        self.triangles = []
        self._state = "error"
        self.Refresh()

    def clear(self) -> None:
        self.triangles = []
        self._state = "none"
        self.Refresh()

    @property
    def has_model(self) -> bool:
        return bool(self.triangles)

    def reset_view(self) -> None:
        self.yaw, self.pitch, self.zoom = 35.0, -28.0, 1.0
        self.Refresh()

    def _on_down(self, event):
        self._dragging = True
        self._last = event.GetPosition()
        self.CaptureMouse()
        event.Skip()

    def _on_up(self, event):
        self._dragging = False
        if self.HasCapture():
            self.ReleaseMouse()
        event.Skip()

    def _on_motion(self, event):
        if self._dragging:
            x, y = event.GetPosition()
            dx, dy = x - self._last[0], y - self._last[1]
            self.yaw += dx * 0.7
            self.pitch = max(-89.0, min(89.0, self.pitch + dy * 0.7))
            self._last = (x, y)
            self.Refresh()
        event.Skip()

    def _on_wheel(self, event):
        factor = 1.15 if event.GetWheelRotation() > 0 else 1 / 1.15
        self.zoom = max(0.25, min(8.0, self.zoom * factor))
        self.Refresh()
        event.Skip()

    def _on_reset(self, event):
        self.reset_view()
        event.Skip()

    def _on_paint(self, _event):
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        bg = self.GetBackgroundColour()
        dc.SetBackground(wx.Brush(bg))
        dc.Clear()
        # 淡网格背景，让 3D 区域更有立体感
        grid = wx.Colour(
            min(255, bg.Red() + 12), min(255, bg.Green() + 12), min(255, bg.Blue() + 12)
        )
        dc.SetPen(wx.Pen(grid, 1))
        for gx in range(0, w, 36):
            dc.DrawLine(gx, 0, gx, h)
        for gy in range(0, h, 36):
            dc.DrawLine(0, gy, w, gy)
        if not self.triangles or w < 20 or h < 20:
            dc.SetTextForeground(wx.Colour(140, 152, 168))
            dc.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
            if self._state == "loading":
                text = T("正在加载 3D 模型 ...")
            elif self._state == "error":
                text = T("3D 模型加载失败")
            else:
                text = T("暂无 3D 模型")
            tw, th = dc.GetTextExtent(text)
            dc.DrawText(text, ((w - tw) // 2, (h - th) // 2))
            return

        if np is not None:
            self._render_zbuffer(dc, w, h)
        else:
            self._render_painter(dc, w, h)

    def _render_zbuffer(self, dc, w: int, h: int) -> None:
        """Rasterise with a per-pixel depth buffer (numpy).

        A depth buffer resolves occlusions correctly regardless of triangle
        winding order, so closed solids never show interior/back faces bleeding
        through — the "broken/transparent faces" artifact of a painter's-algo
        sort.  Sub-pixel triangles are dropped and the face count capped to keep
        drag-to-rotate interactive (a 97k-face model renders in well under a
        second).
        """
        np = globals()["np"]
        V = np.array([t.verts for t in self.triangles], dtype=np.float64)  # (n,3,3)
        C = np.array([t.color for t in self.triangles], dtype=np.float64)  # (n,3)

        yaw = math.radians(self.yaw)
        pitch = math.radians(self.pitch)
        cy, sy = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)
        x, y, z = V[:, :, 0], V[:, :, 1], V[:, :, 2]
        x1 = x * cy - y * sy
        y1 = x * sy + y * cy
        z1 = z
        y2 = y1 * cp - z1 * sp
        z2 = y1 * sp + z1 * cp

        scale = min(w, h) * 0.40 * self.zoom
        SX = w / 2.0 + x1 * scale
        SY = h / 2.0 - z2 * scale
        DEP = y2  # larger depth = closer to camera

        ax, ay = SX[:, 0], SY[:, 0]
        bx, by = SX[:, 1], SY[:, 1]
        cx2, cy2 = SX[:, 2], SY[:, 2]
        area2 = np.abs((bx - ax) * (cy2 - ay) - (by - ay) * (cx2 - ax))
        # Keep faces covering at least ~0.25 px; cap the count for speed.
        keep = area2 >= 0.5
        idx = np.nonzero(keep)[0]
        if idx.size > 30000:
            idx = idx[np.argsort(-area2[idx])[:30000]]
        if idx.size == 0:
            return

        u = V[:, 1] - V[:, 0]
        v = V[:, 2] - V[:, 0]
        nx = u[:, 1] * v[:, 2] - u[:, 2] * v[:, 1]
        ny = u[:, 2] * v[:, 0] - u[:, 0] * v[:, 2]
        nz = u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]
        nlen = np.sqrt(nx * nx + ny * ny + nz * nz)
        nlen[nlen == 0] = 1.0
        light = np.array([0.35, 0.45, 0.82])
        light /= np.linalg.norm(light)
        shade = np.abs((nx * light[0] + ny * light[1] + nz * light[2]) / nlen)
        shade = 0.48 + 0.52 * shade
        COL = np.clip(C * shade[:, None] * 255, 0, 255).astype(np.uint8)

        zbuf = np.full((h, w), -1e9)
        bg_rgb = self.GetBackgroundColour()
        img = np.empty((h, w, 3), dtype=np.uint8)
        img[:, :, 0] = bg_rgb.Red()
        img[:, :, 1] = bg_rgb.Green()
        img[:, :, 2] = bg_rgb.Blue()

        for i in idx:
            axf, ayf = SX[i, 0], SY[i, 0]
            bxf, byf = SX[i, 1], SY[i, 1]
            cxf, cyf = SX[i, 2], SY[i, 2]
            x0 = max(0, int(math.floor(min(axf, bxf, cxf))))
            x1i = min(w - 1, int(math.ceil(max(axf, bxf, cxf))))
            y0 = max(0, int(math.floor(min(ayf, byf, cyf))))
            y1i = min(h - 1, int(math.ceil(max(ayf, byf, cyf))))
            if x1i < x0 or y1i < y0:
                continue
            ar = (bxf - axf) * (cyf - ayf) - (byf - ayf) * (cxf - axf)
            if abs(ar) < 1e-9:
                continue
            yy, xx = np.mgrid[y0:y1i + 1, x0:x1i + 1]
            px = xx + 0.5
            py = yy + 0.5
            w0 = ((bxf - px) * (cyf - py) - (byf - py) * (cxf - px)) / ar
            w1 = ((cxf - px) * (ayf - py) - (cyf - py) * (axf - px)) / ar
            w2 = 1.0 - w0 - w1
            mask = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
            if not mask.any():
                continue
            dep = w0 * DEP[i, 0] + w1 * DEP[i, 1] + w2 * DEP[i, 2]
            sub_z = zbuf[y0:y1i + 1, x0:x1i + 1]
            sub_img = img[y0:y1i + 1, x0:x1i + 1]
            upd = mask & (dep > sub_z)
            if upd.any():
                sub_z[upd] = dep[upd]
                sub_img[upd] = COL[i]

        wximg = wx.Image(w, h)
        wximg.SetData(img.tobytes())
        dc.DrawBitmap(wximg.ConvertToBitmap(), 0, 0)

    def _render_painter(self, dc, w: int, h: int) -> None:
        """Fallback painter's-algorithm renderer (used only when numpy is absent)."""
        yaw = math.radians(self.yaw)
        pitch = math.radians(self.pitch)
        cy, sy = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)

        def rotate(v):
            x, y, z = v
            x1, y1, z1 = x * cy - y * sy, x * sy + y * cy, z
            y2, z2 = y1 * cp - z1 * sp, y1 * sp + z1 * cp
            return (x1, z2, y2)

        scale = min(w, h) * 0.40 * self.zoom
        cx, cy_s = w / 2.0, h / 2.0
        light = (0.35, 0.45, 0.82)
        llen = math.sqrt(sum(c * c for c in light))
        light = tuple(c / llen for c in light)

        projected = []
        for tri in self.triangles:
            r = [rotate(v) for v in tri.verts]
            a, b, c = r
            u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            nx, ny, nz = (
                u[1] * v[2] - u[2] * v[1],
                u[2] * v[0] - u[0] * v[2],
                u[0] * v[1] - u[1] * v[0],
            )
            nlen = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            shade = abs((nx * light[0] + ny * light[1] + nz * light[2]) / nlen)
            shade = 0.48 + 0.52 * shade
            col = tuple(int(max(0, min(255, ch * shade * 255))) for ch in tri.color)
            pts = [(int(cx + p[0] * scale), int(cy_s - p[1] * scale)) for p in r]
            depth = (a[2] + b[2] + c[2]) / 3.0
            projected.append((depth, pts, col))

        if not projected:
            return
        projected.sort(key=lambda item: item[0])
        for _depth, pts, col in projected:
            dc.SetBrush(wx.Brush(wx.Colour(*col)))
            dc.SetPen(wx.Pen(wx.Colour(*col), 1))
            dc.DrawPolygon(pts)
