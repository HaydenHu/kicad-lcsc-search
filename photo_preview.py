"""wxPython panel showing the 立创商城 product photo (zoom / drag)."""

from __future__ import annotations

import io

import wx

from lcsc_i18n import T


class ProductPhotoPanel(wx.Panel):
    def __init__(self, parent):
        super().__init__(parent)
        self._bmp: wx.Bitmap | None = None
        self._zoom = 1.0
        self._ox = 0
        self._oy = 0
        self._drag = False
        self._sx = 0
        self._sy = 0
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, self._on_size)
        self.Bind(wx.EVT_MOUSEWHEEL, self._on_wheel)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_down)
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_LEFT_UP, self._on_up)
        self.Bind(wx.EVT_RIGHT_DOWN, self._on_reset)

    def clear(self):
        self._bmp = None
        self._zoom = 1.0
        self._ox = self._oy = 0
        self.Refresh()

    def set_image_bytes(self, data: bytes):
        img = None
        for loader in (wx.Image, getattr(wx, "ImageFromStream", wx.Image)):
            try:
                candidate = loader(io.BytesIO(data))
                if candidate.IsOk():
                    img = candidate
                    break
            except Exception:
                continue
        if img is None:
            return
        try:
            self._bmp = img.ConvertToBitmap()
            self._zoom = 1.0
            self._ox = self._oy = 0
            self.Refresh()
        except Exception:
            pass

    def _on_size(self, event):
        self.Refresh()
        event.Skip()

    def _on_reset(self, _event):
        self._zoom = 1.0
        self._ox = self._oy = 0
        self.Refresh()

    def _on_wheel(self, event):
        if self._bmp:
            factor = 1.15 if event.GetWheelRotation() > 0 else 1 / 1.15
            self._zoom = max(0.25, min(10.0, self._zoom * factor))
            self.Refresh()
        event.Skip(False)

    def _on_down(self, event):
        self._drag = True
        self._sx = event.GetX() - self._ox
        self._sy = event.GetY() - self._oy
        self.CaptureMouse()

    def _on_motion(self, event):
        if self._drag:
            self._ox = event.GetX() - self._sx
            self._oy = event.GetY() - self._sy
            self.Refresh()

    def _on_up(self, event):
        self._drag = False
        if self.HasCapture():
            self.ReleaseMouse()
        event.Skip()

    def _on_paint(self, _event):
        dc = wx.AutoBufferedPaintDC(self)
        bg = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW)
        dc.SetBackground(wx.Brush(bg))
        dc.Clear()
        w, h = self.GetClientSize()
        if not self._bmp:
            dc.SetTextForeground(wx.Colour(120, 134, 152))
            font = wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL)
            dc.SetFont(font)
            text = T("该元件暂无实物照片")
            tw, th = dc.GetTextExtent(text)
            dc.DrawText(text, (max(8, (w - tw) // 2), max(8, h // 2 - th // 2 + 18)))
            # 简易相机图标
            cx, cy = w // 2, h // 2 - 12
            dc.SetPen(wx.Pen(wx.Colour(150, 164, 182), 2))
            dc.SetBrush(wx.Brush(wx.Colour(238, 243, 249)))
            dc.DrawRoundedRectangle(cx - 22, cy - 12, 44, 28, 4)
            dc.DrawCircle(cx, cy + 2, 7)
            dc.DrawLine(cx - 10, cy - 12, cx - 5, cy - 17)
            dc.DrawRoundedRectangle(cx - 17, cy - 19, 14, 7, 2)
            return
        bw, bh = self._bmp.GetWidth(), self._bmp.GetHeight()
        if bw <= 0 or bh <= 0:
            return
        fit = min(w / bw, h / bh) * 0.94
        dw = max(1, int(bw * fit * self._zoom))
        dh = max(1, int(bh * fit * self._zoom))
        x = (w - dw) // 2 + self._ox
        y = (h - dh) // 2 + self._oy
        if dw == bw and dh == bh:
            img = self._bmp
        else:
            img = self._bmp.ConvertToImage().Scale(dw, dh, wx.IMAGE_QUALITY_HIGH).ConvertToBitmap()
        dc.DrawBitmap(img, x, y)
