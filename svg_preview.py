"""Minimal SVG preview renderer using pure wx.DC.

Used as a fallback when ``wx.html2.WebView`` is unavailable in the Python
environment that KiCad provides.  Supports the subset of SVG emitted by the
EasyEDA /svgs endpoint: rect, circle, ellipse, line, polyline, polygon, text
and common path commands (M/L/H/V/C/S/Q/T/Z), with ``layerid`` CSS colours.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

try:
    import wx
except ImportError:
    wx = None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _floats(text: str) -> list[float]:
    return [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", text or "")]


def _parse_css_colors(svg_text: str) -> dict[str, tuple[str, str]]:
    """Return ``{layerid: (stroke, fill)}`` parsed from the SVG <style> block."""
    result: dict[str, tuple[str, str]] = {}
    for block in re.findall(r"\[layerid\s*=\s*[\"']?(\w+)[\"']?\]\s*\{([^}]*)\}", svg_text):
        lid, css = block[0], block[1]
        stroke = ""
        fill = ""
        for prop, value in re.findall(r"([\w-]+)\s*:\s*([^;]+)", css):
            v = value.strip()
            if prop == "stroke":
                stroke = v
            elif prop == "fill":
                fill = v
        result[lid] = (stroke, fill)
    return result


def _style_value(style: str, key: str) -> str:
    for prop, value in re.findall(r"([\w-]+)\s*:\s*([^;]+)", style or ""):
        if prop.strip() == key:
            return value.strip()
    return ""


def _color(v: str, default: str = "") -> str:
    v = (v or "").strip()
    if v in ("none", "transparent", ""):
        return default
    return v


def _parse_path(d: str) -> list[list[tuple[float, float]]]:
    """Convert an SVG path into a list of polylines (curves flattened)."""
    tokens = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", d or "")
    polys: list[list[tuple[float, float]]] = []
    i = 0
    cmd = ""
    x = y = 0.0
    sx = sy = 0.0
    last_ctrl: tuple[float, float] | None = None
    pts: list[tuple[float, float]] = []

    def num() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    def cubic(p0, p1, p2, p3, out):
        for k in range(1, 9):
            t = k / 8.0
            u = 1 - t
            out.append((
                u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
            ))

    def quad(p0, p1, p2, out):
        for k in range(1, 7):
            t = k / 7.0
            u = 1 - t
            out.append((
                u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
                u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1],
            ))

    while i < len(tokens):
        if re.fullmatch(r"[A-Za-z]", tokens[i]):
            cmd = tokens[i]
            i += 1
            if cmd in ("Z", "z"):
                if pts:
                    polys.append(pts + [(sx, sy)])
                    pts = []
                x, y = sx, sy
                last_ctrl = None
                continue
        if not cmd:
            break
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            if pts:
                polys.append(pts)
            pts = [(x, y)]
            sx, sy = x, y
            cmd = "l" if rel else "L"
            last_ctrl = None
        elif c == "L":
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            pts.append((x, y))
            last_ctrl = None
        elif c == "H":
            nx = num()
            x = x + nx if rel else nx
            pts.append((x, y))
            last_ctrl = None
        elif c == "V":
            ny = num()
            y = y + ny if rel else ny
            pts.append((x, y))
            last_ctrl = None
        elif c == "C":
            vals = [num() for _ in range(6)]
            p0 = (x, y)
            if rel:
                p1, p2, p3 = (x + vals[0], y + vals[1]), (x + vals[2], y + vals[3]), (x + vals[4], y + vals[5])
            else:
                p1, p2, p3 = (vals[0], vals[1]), (vals[2], vals[3]), (vals[4], vals[5])
            cubic(p0, p1, p2, p3, pts)
            x, y = p3
            last_ctrl = p2
        elif c == "S":
            vals = [num() for _ in range(4)]
            p0 = (x, y)
            p1 = (2 * x - last_ctrl[0], 2 * y - last_ctrl[1]) if last_ctrl else p0
            if rel:
                p2, p3 = (x + vals[0], y + vals[1]), (x + vals[2], y + vals[3])
            else:
                p2, p3 = (vals[0], vals[1]), (vals[2], vals[3])
            cubic(p0, p1, p2, p3, pts)
            x, y = p3
            last_ctrl = p2
        elif c == "Q":
            vals = [num() for _ in range(4)]
            p0 = (x, y)
            if rel:
                p1, p2 = (x + vals[0], y + vals[1]), (x + vals[2], y + vals[3])
            else:
                p1, p2 = (vals[0], vals[1]), (vals[2], vals[3])
            quad(p0, p1, p2, pts)
            x, y = p2
            last_ctrl = p1
        elif c == "T":
            vals = [num() for _ in range(2)]
            p0 = (x, y)
            p1 = (2 * x - last_ctrl[0], 2 * y - last_ctrl[1]) if last_ctrl else p0
            p2 = (x + vals[0], y + vals[1]) if rel else (vals[0], vals[1])
            quad(p0, p1, p2, pts)
            x, y = p2
            last_ctrl = p1
        elif c == "A":
            # Elliptical arcs: approximate with a straight segment to the endpoint
            vals = [num() for _ in range(7)]
            x, y = (x + vals[5], y + vals[6]) if rel else (vals[5], vals[6])
            pts.append((x, y))
            last_ctrl = None
        else:
            i += 1
    if pts:
        polys.append(pts)
    return polys


class SvgPreviewPanel:
    """Mixin / panel that paints a simplified SVG into a wx window."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._svg_roots: list[ET.Element] = []
        self._svg_text = ""
        self._svg_colors: dict[str, tuple[str, str]] = {}
        self._zoom = 1.0
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.Bind(wx.EVT_PAINT, self._svg_paint)
        self.Bind(wx.EVT_SIZE, lambda _e: self.Refresh())
        self.Bind(wx.EVT_MOUSEWHEEL, self._svg_wheel)

    def set_svg(self, svg_text: str) -> None:
        self._svg_text = svg_text or ""
        self._svg_colors = _parse_css_colors(self._svg_text)
        roots: list[ET.Element] = []
        for chunk in re.findall(r"<svg\b[\s\S]*?</svg>", self._svg_text):
            try:
                roots.append(ET.fromstring(chunk))
            except ET.ParseError:
                continue
        self._svg_roots = roots
        self._zoom = 1.0
        self.Refresh()

    def _svg_wheel(self, event):
        self._zoom = max(0.3, min(6.0, self._zoom * (1.15 if event.GetWheelRotation() > 0 else 1 / 1.15)))
        self.Refresh()
        event.Skip()

    def _svg_paint(self, _event):
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBackground(wx.Brush(self.GetBackgroundColour()))
        dc.Clear()
        roots = self._svg_roots
        if not roots or w < 20 or h < 20:
            return
        band_h = h / len(roots)

        def resolve_color(elem, key, inherited):
            val = _style_value(elem.attrib.get("style", ""), key) or elem.attrib.get(key, "")
            if val:
                return _color(val, inherited)
            lid = elem.attrib.get("layerid") or elem.attrib.get("id", "")
            if lid in self._svg_colors:
                pair = self._svg_colors[lid]
                return _color(pair[0 if key == "stroke" else 1], inherited)
            return inherited

        def draw_elem(elem, stroke_def, fill_def, stroke_w):
            tag = _local(elem.tag)
            if tag in ("style", "title", "defs", "metadata"):
                return
            stroke = resolve_color(elem, "stroke", stroke_def)
            fill = resolve_color(elem, "fill", fill_def)
            sw = elem.attrib.get("stroke-width")
            try:
                sw = float(sw) if sw else stroke_w
            except ValueError:
                sw = stroke_w
            scale = self._scale
            tx, ty = self._tx, self._ty
            pen = wx.Pen(wx.Colour(stroke or "#202020"), max(1, int(round(sw * scale)))) if stroke != "none" else wx.TRANSPARENT_PEN
            brush = wx.Brush(wx.Colour(fill)) if fill != "none" else wx.TRANSPARENT_BRUSH
            dc.SetPen(pen)
            dc.SetBrush(brush)

            if tag == "g":
                for child in elem:
                    draw_elem(child, stroke, fill, sw)
            elif tag == "rect":
                v = _floats(elem.attrib.get("x")) + _floats(elem.attrib.get("y"))
                x, y = (v[0], v[1]) if len(v) >= 2 else (0.0, 0.0)
                rw = _floats(elem.attrib.get("width"))
                rh = _floats(elem.attrib.get("height"))
                if rw and rh:
                    dc.DrawRectangle(tx(x), ty(y), max(1, int(rw[0] * scale)), max(1, int(rh[0] * scale)))
            elif tag in ("circle", "ellipse"):
                cx = _floats(elem.attrib.get("cx"))
                cy = _floats(elem.attrib.get("cy"))
                rx = _floats(elem.attrib.get("r") if tag == "circle" else elem.attrib.get("rx"))
                ry = rx if tag == "circle" else _floats(elem.attrib.get("ry"))
                if cx and cy and rx and ry:
                    dc.DrawEllipse(tx(cx[0] - rx[0]), ty(cy[0] - ry[0]),
                                   max(1, int(rx[0] * 2 * scale)), max(1, int(ry[0] * 2 * scale)))
            elif tag == "line":
                v = _floats(elem.attrib.get("x1")) + _floats(elem.attrib.get("y1")) + \
                    _floats(elem.attrib.get("x2")) + _floats(elem.attrib.get("y2"))
                if len(v) >= 4:
                    dc.DrawLine(tx(v[0]), ty(v[1]), tx(v[2]), ty(v[3]))
            elif tag in ("polyline", "polygon"):
                pts = [(tx(x), ty(y)) for x, y in zip(*[iter(_floats(elem.attrib.get("points")))] * 2)]
                if len(pts) >= 2:
                    if tag == "polygon":
                        dc.DrawPolygon(pts)
                    else:
                        dc.DrawLines(pts)
            elif tag == "path":
                for poly in _parse_path(elem.attrib.get("d", "")):
                    pts = [(tx(x), ty(y)) for x, y in poly]
                    if len(pts) >= 2:
                        if fill != "none":
                            dc.DrawPolygon(pts)
                        if stroke != "none":
                            dc.DrawLines(pts)
            elif tag == "text":
                x = _floats(elem.attrib.get("x"))
                y = _floats(elem.attrib.get("y"))
                label = "".join(elem.itertext()).strip()
                if x and y and label:
                    dc.SetTextForeground(wx.Colour(stroke or fill or "#202020"))
                    dc.DrawText(label[:32], tx(x[0]), ty(y[0]) - 10)

        for idx, root in enumerate(roots):
            try:
                vb = [float(v) for v in (root.attrib.get("viewBox") or "").replace(",", " ").split()]
            except ValueError:
                vb = []
            if len(vb) != 4 or vb[2] <= 0 or vb[3] <= 0:
                try:
                    vb = [0.0, 0.0,
                          float(re.sub(r"[^\d.]", "", root.attrib.get("width") or "") or 100),
                          float(re.sub(r"[^\d.]", "", root.attrib.get("height") or "") or 100)]
                except ValueError:
                    vb = [0.0, 0.0, 100.0, 100.0]
            minx, miny, spanx, spany = vb
            scale = min(w / spanx, band_h / spany) * 0.90 * self._zoom
            ox = (w - spanx * scale) / 2.0 - minx * scale
            oy = idx * band_h + (band_h - spany * scale) / 2.0 - miny * scale
            self._scale = scale
            self._tx = lambda x, ox=ox, scale=scale: int(round(ox + x * scale))
            self._ty = lambda y, oy=oy, scale=scale: int(round(oy + y * scale))
            draw_elem(root, "#303030", "none", 0.5)


_PanelBase = wx.Panel if wx is not None else object  # type: ignore[attr-defined]


class FallbackSvgPanel(SvgPreviewPanel, _PanelBase):
    pass
