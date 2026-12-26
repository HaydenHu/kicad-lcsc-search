"""wxPython GUI for the KiCad 11 LCSC / EasyEDA component search plugin."""

from __future__ import annotations

import json
import os
import re
import threading
import traceback
from dataclasses import dataclass, field
from typing import Any

import wx

try:
    import wx.html2 as _html2

    HAVE_WEBVIEW = True
except Exception:
    _html2 = None
    HAVE_WEBVIEW = False

from lcsc_api import (
    SOURCE_EASYEDA,
    SOURCE_LCSC,
    LcscApi,
    LcscApiError,
    PartInfo,
)
from lcsc_converter import ConvertResult, LcscConverter
from lcsc_i18n import (
    LANG_AUTO,
    LANG_EN,
    LANG_ZH,
    PLUGIN_VERSION,
    T,
    caption,
    current_language,
    is_chinese,
    language_setting_value,
    set_language,
)
from lcsc_ipc import (
    CTX_FOOTPRINT,
    CTX_PCB,
    CTX_SCHEMATIC,
    CTX_SYMBOL,
    KiCad11Session,
)
from photo_preview import ProductPhotoPanel
from preview3d import Preview3DPanel
from svg_preview import FallbackSvgPanel

PLUGIN_IDENTIFIER = "com.lcsc.kicad.search"
DEFAULT_LIB_NICKNAME = "LCSC_KICAD"
SEARCH_HISTORY_LIMIT = 20
SEARCH_PAGE_SIZE = 20

# Column labels are Simplified Chinese source keys translated via lcsc_i18n.T
# at render time, so changing the language does not need module reloads.
COLUMNS = [
    ("实物图", 58),
    ("C 编号", 100),
    ("型号", 190),
    ("品牌", 110),
    ("封装", 150),
    ("库存", 70),
    ("价格", 70),
    ("类别", 90),
]


def column_title(index: int) -> str:
    return T(COLUMNS[index][0])


def format_price_number(value: Any) -> str:
    """Format a price number without ugly trailing zeros/scientific notation."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    text = f"{number:.8f}".rstrip("0").rstrip(".")
    return text or "0"


THUMB_SIZE = 56
# 自适应列宽：缩略图列保证容纳 56px 图片，其余列常规保底 44px；
# 极窄窗口下允许进一步压缩到 24px，避免出现水平滚动条。
COL_PHOTO_MIN = max(58, THUMB_SIZE + 2)
COL_TEXT_MIN = 44
COL_TIGHT_MIN = 24
COL_MIN_WIDTHS = [COL_PHOTO_MIN] + [COL_TEXT_MIN] * (len(COLUMNS) - 1)


def compute_column_widths(target: int) -> list[int]:
    """按基准列宽比例把 ``target`` 像素分配给表格各列。

    当 ``target == sum(基准列宽)`` 时结果恰好等于 COLUMNS 原始宽度；
    变宽/变窄时各列按“超出保底宽度的弹性部分”等比缩放，缩略图列始终完整。
    """
    base = [w for _, w in COLUMNS]
    n = len(base)
    target = max(COL_PHOTO_MIN + COL_TIGHT_MIN * (n - 1), int(target))

    if target >= sum(COL_MIN_WIDTHS):
        flex = [max(0, base[i] - COL_MIN_WIDTHS[i]) for i in range(n)]
        extra = target - sum(COL_MIN_WIDTHS)
        total_flex = sum(flex)
        if total_flex > 0:
            widths = [
                COL_MIN_WIDTHS[i] + int(round(extra * flex[i] / total_flex))
                for i in range(n)
            ]
        else:
            widths = list(COL_MIN_WIDTHS)
    else:
        # 极窄窗口：只保住缩略图列，其余列按基准比例压缩
        rest = target - COL_PHOTO_MIN
        weights = base[1:]
        total_w = sum(weights)
        widths = [COL_PHOTO_MIN] + [
            max(COL_TIGHT_MIN, int(round(rest * w / total_w))) for w in weights
        ]

    # 修正取整误差，从最宽的非缩略图列吸收差值，保证总宽精确贴合
    diff = target - sum(widths)
    if diff:
        idx = max(range(1, n), key=lambda i: widths[i])
        widths[idx] = max(COL_TIGHT_MIN, widths[idx] + diff)
    return widths

STOCK_COL = 5
PRICE_COL = 6
SORTABLE_COLS = (STOCK_COL, PRICE_COL)


def interactive_hint() -> str:
    return T("已吸附到鼠标指针：在 KiCad 中移动并单击放下（R 旋转，Esc 取消）")

# --- 界面配色（浅色主题 + 蓝色强调色）---
UI_BG = wx.Colour(244, 247, 251)
UI_CARD = wx.Colour(255, 255, 255)
UI_ACCENT = wx.Colour(33, 96, 178)
UI_ACCENT_DARK = wx.Colour(24, 72, 138)
UI_HEADER = wx.Colour(28, 52, 90)
UI_TEXT = wx.Colour(38, 50, 66)
UI_MUTED = wx.Colour(110, 124, 142)
UI_BORDER = wx.Colour(209, 218, 230)
UI_OK = wx.Colour(31, 132, 92)

SVG_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
html,body {{ margin:0; padding:0; width:100%; height:100%; overflow:hidden;
  background:{bg}; }}
#view {{ width:100%; height:100%; cursor:grab; display:flex; flex-direction:column;
  align-items:center; justify-content:center; transform-origin:center center; }}
#view svg {{ width:96%; height:92%; max-width:96%; max-height:92%; margin:3px 0; }}
</style></head><body><div id="view">{svg}</div>
<script>
var s=1, ox=0, oy=0, drag=false, sx=0, sy=0, el=document.getElementById('view');
function apply(){{ el.style.transform='translate('+ox+'px,'+oy+'px) scale('+s+')'; }}
el.addEventListener('wheel',function(e){{ e.preventDefault();
  s=Math.max(0.15,Math.min(12,s*(e.deltaY<0?1.15:1/1.15))); apply(); }},{{passive:false}});
el.addEventListener('mousedown',function(e){{ drag=true; sx=e.clientX-ox; sy=e.clientY-oy;
  el.style.cursor='grabbing'; }});
window.addEventListener('mousemove',function(e){{ if(drag){{ ox=e.clientX-sx; oy=e.clientY-sy; apply(); }} }});
window.addEventListener('mouseup',function(){{ drag=false; el.style.cursor='grab'; }});
</script></body></html>"""


@dataclass
class PreparedPart:
    """Library entries ready for instant IPC placement."""

    symbol_lib_id: str = ""
    footprint_lib_id: str = ""
    cad_data: dict[str, Any] | None = None
    messages: list[str] = field(default_factory=list)


class SquareGridPanel(wx.Panel):
    """2x2 grid whose four cells are always equal-sized squares."""

    GAP = 8

    def __init__(self, parent):
        super().__init__(parent)
        self.SetBackgroundColour(UI_BG)
        self._cells: list[wx.Panel] = []
        self._cell_views: dict[int, wx.Panel] = {}
        self._maximized: int | None = None
        self.Bind(wx.EVT_SIZE, self._on_size)

    def add_cell(self, title: str, factory) -> wx.Window:
        cell_panel = wx.Panel(self)
        cell_panel.SetBackgroundColour(UI_BG)
        sbs = wx.StaticBoxSizer(wx.VERTICAL, cell_panel, title)
        sb = sbs.GetStaticBox()
        sb.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        sb.SetForegroundColour(UI_ACCENT_DARK)
        view = factory(sb)
        try:
            view.SetBackgroundColour(UI_CARD)
        except Exception:
            pass
        sbs.Add(view, 1, wx.EXPAND | wx.ALL, 3)
        cell_panel.SetSizer(sbs)
        self._cells.append(cell_panel)
        self._cell_views[view.GetId()] = cell_panel
        if len(self._cells) == 4:
            self._layout_cells()
        return view

    def toggle_maximize(self, view: wx.Window) -> None:
        """Expand one preview to the whole grid; double-click again to restore."""
        cell_panel = self._cell_views.get(view.GetId())
        if cell_panel is None:
            return
        index = next((i for i, cell in enumerate(self._cells) if cell is cell_panel), None)
        if index is None:
            return
        self._maximized = None if self._maximized == index else index
        self._layout_cells()

    def _on_size(self, event):
        self._layout_cells()
        event.Skip()

    def _layout_cells(self):
        if len(self._cells) < 4:
            return
        w, h = self.GetClientSize()
        if w < 40 or h < 40:
            return
        if self._maximized is not None:
            for i, cell_panel in enumerate(self._cells):
                visible = i == self._maximized
                if cell_panel.IsShown() != visible:
                    cell_panel.Show(visible)
            focused = self._cells[self._maximized]
            focused.SetSize(0, 0, w, h)
            focused.Layout()
            return
        for cell_panel in self._cells:
            if not cell_panel.IsShown():
                cell_panel.Show()
        cell = min((w - self.GAP) // 2, (h - self.GAP) // 2)
        cell = max(cell, 60)
        ox = (w - cell * 2 - self.GAP) // 2
        oy = (h - cell * 2 - self.GAP) // 2
        for i, cell_panel in enumerate(self._cells):
            row, col = divmod(i, 2)
            cell_panel.SetSize(ox + col * (cell + self.GAP), oy + row * (cell + self.GAP), cell, cell)
            cell_panel.Layout()


class PriceTierFrame(wx.Frame):
    """Non-modal window showing the complete price ladder of one part."""

    def __init__(self, parent, part: PartInfo):
        super().__init__(parent, title=T("价格阶梯"), size=(380, 300))
        self.SetBackgroundColour(UI_BG)
        self._panel = wx.Panel(self)
        self._panel.SetBackgroundColour(UI_BG)
        self.name_label = wx.StaticText(self._panel, label="")
        self.name_label.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        self.name_label.SetForegroundColour(UI_ACCENT_DARK)
        self.list = wx.ListCtrl(
            self._panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN
        )
        self.list.SetBackgroundColour(UI_CARD)
        self.list.InsertColumn(0, T("梯度"), width=110)
        self.list.InsertColumn(1, T("售价"), width=120)
        self.list.InsertColumn(2, T("折合1圆盘"), width=120)
        self.note = wx.StaticText(self._panel, label="")
        self.note.SetForegroundColour(UI_MUTED)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.name_label, 0, wx.ALL | wx.EXPAND, 8)
        sizer.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        sizer.Add(self.note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        self._panel.SetSizer(sizer)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.update(part)

    def _on_close(self, event) -> None:
        self.Hide()
        event.Veto()

    def update(self, part: PartInfo) -> None:
        self._part = part
        self.SetTitle(T("价格阶梯 - {name}").format(name=part.display_name))
        self.name_label.SetLabel(T("{lcsc} · {model} · {package}").format(
            lcsc=part.lcsc or "-",
            model=part.model or part.name or "-",
            package=part.package or "-",
        ))
        tiers = part.price_tiers or []
        self.list.DeleteAllItems()
        self.list.Show(bool(tiers))
        self.note.Show(not tiers)
        self.note.SetLabel("" if tiers else T("暂无阶梯价格"))
        symbol = "¥" if part.price_currency == "CNY" else "$"
        for tier in tiers:
            price = tier.get("price")
            if price is None:
                continue
            idx = self.list.InsertItem(self.list.GetItemCount(), f"{tier.get('start')}+")
            self.list.SetItem(idx, 1, f"{symbol}{format_price_number(price)}")
            if part.pack_qty:
                pack_price = float(price) * part.pack_qty
                self.list.SetItem(idx, 2, f"{symbol}{format_price_number(pack_price)}")
            else:
                self.list.SetItem(idx, 2, "-")
        self._panel.Layout()

class LcscSearchFrame(wx.Frame):
    def __init__(self, session: KiCad11Session, settings: dict[str, Any]):
        self.session = session
        self.settings = settings
        self.parts: list[PartInfo] = []
        self.selected: PartInfo | None = None
        self.svgs: dict[str, str] = {}
        self._busy = False
        self._placing = False
        self._page = 1
        self._total = 0
        self._search_token = 0
        self._preview_token = 0
        self._cad_cache: dict[str, dict[str, Any]] = {}
        self._prepared: dict[str, PreparedPart] = {}
        self._prepare_cond = threading.Condition()
        self._prepare_running: set[str] = set()
        # 价格列排序状态（None 表示未排序）
        self._sort_col: int | None = None
        self._sort_asc = True
        # 重建/排序列表期间抑制选择事件，避免预览被反复重载
        self._suppress_select = False
        # 上次自适应的表格目标宽度，避免重复 SetColumnWidth 造成闪烁
        self._last_col_total = 0
        # 程序化调整 sash 时抑制 sash 事件，避免覆盖用户保存的比例
        self._applying_sash = False
        # 阶梯价明细窗口（非模态，隐藏后复用）
        self._price_frame: PriceTierFrame | None = None

        base = session.plugin_settings_path or os.path.join(
            os.path.expanduser("~"), "Documents", "KiCad", "11.0", PLUGIN_IDENTIFIER
        )
        self.settings_path = os.path.join(base, "settings.json")
        self.cache_dir = os.path.join(base, "cache")
        os.makedirs(base, exist_ok=True)
        settings.setdefault("lib_root", os.path.join(base, "lcsc_kicad"))
        settings.setdefault("lib_nickname", DEFAULT_LIB_NICKNAME)
        settings.setdefault("symbol_position", [100.0, 100.0])
        settings.setdefault("source", SOURCE_LCSC)
        settings.setdefault("language", LANG_AUTO)
        history = settings.get("search_history", [])
        if not isinstance(history, list):
            history = []
        settings["search_history"] = [
            str(item).strip() for item in history if str(item).strip()
        ][:SEARCH_HISTORY_LIMIT]
        try:
            price_tier_qty = int(settings.get("price_tier_qty", 0))
        except (TypeError, ValueError):
            price_tier_qty = 0
        settings["price_tier_qty"] = max(0, price_tier_qty)
        settings.pop("price_display", None)
        settings.pop("price_tiers_shown", None)
        # The language decides both the UI text and the search region/currency
        # (Chinese -> China site/CNY, anything else -> English site/USD).
        set_language(settings.get("language"))
        self.api = LcscApi(self.cache_dir)
        try:
            self.kicad_cli = session.kicad.get_kicad_binary_path("kicad-cli")
        except Exception:
            self.kicad_cli = ""

        super().__init__(
            None,
            title=f"{T('立创 / 立创EDA 元件搜索')} v{PLUGIN_VERSION} — KiCad 11 IPC",
            size=(1420, 755),
        )
        self.SetMinSize((1120, 655))
        self.SetBackgroundColour(UI_BG)
        self._set_window_icon()
        self._build_ui()
        self._update_context()
        self.Centre()

    def _set_window_icon(self):
        """Set the frame icon for the title bar and Windows taskbar."""
        try:
            here = os.path.dirname(os.path.abspath(__file__))
            bundle = wx.IconBundle()
            primary = None
            for name in ("icon_light_48.png", "icon_light_24.png", "icon_dark_48.png", "icon_dark_24.png"):
                # PCM packages put icons in plugins/icons/; local installs keep
                # them next to the plugin entry point.
                path = os.path.join(here, "icons", name)
                if not os.path.isfile(path):
                    path = os.path.join(here, name)
                if not os.path.isfile(path):
                    continue
                icon = wx.Icon(path, wx.BITMAP_TYPE_PNG)
                if not icon.IsOk():
                    continue
                bundle.AddIcon(icon)
                if primary is None:
                    primary = icon
            if primary is not None:
                self.SetIcons(bundle)  # Windows 任务栏 + 标题栏
                self.SetIcon(primary)  # 兼容旧版 wx
        except Exception:
            pass

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        panel = wx.Panel(self)
        panel.SetBackgroundColour(UI_BG)
        root = wx.BoxSizer(wx.VERTICAL)

        # --- 顶部标题栏
        header = wx.Panel(panel)
        header.SetBackgroundColour(UI_HEADER)
        hs = wx.BoxSizer(wx.HORIZONTAL)
        title = wx.StaticText(header, label=T("立创元件搜索"))
        title.SetFont(wx.Font(16, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        title.SetForegroundColour(wx.Colour(255, 255, 255))
        sub = wx.StaticText(header, label=T("  基于 KiCad 11 IPC API · 搜索 / 预览 / 放置 / 保存库"))
        sub.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        sub.SetForegroundColour(wx.Colour(186, 205, 232))
        badge = wx.StaticText(header, label=T("  KiCad 11 · v{version}  ").format(version=PLUGIN_VERSION))
        badge.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        badge.SetForegroundColour(wx.Colour(255, 255, 255))
        badge.SetBackgroundColour(UI_ACCENT)
        hs.Add(title, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 8)
        hs.Add(sub, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 8)
        hs.Add(badge, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 8)
        header.SetSizer(hs)
        root.Add(header, 0, wx.EXPAND)
        root.AddSpacer(6)

        # --- 搜索行
        top = wx.BoxSizer(wx.HORIZONTAL)
        self.source_choice = wx.Choice(
            panel, choices=[T("立创商城 (LCSC)"), T("立创EDA 器件库")]
        )
        self.source_choice.SetSelection(
            0 if self.settings.get("source", SOURCE_LCSC) == SOURCE_LCSC else 1
        )
        self.keyword = wx.ComboBox(
            panel,
            value="",
            choices=self._search_history(),
            style=wx.CB_DROPDOWN | wx.TE_PROCESS_ENTER,
        )
        self.keyword.SetHint(T("输入 C 编号 / 型号 / 关键字，例如 C25804、STM32F103C8T6、10k 0603"))
        self.keyword.SetToolTip(T("最近搜索过的关键字"))
        self.keyword.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        self.search_btn = wx.Button(panel, label=T("搜索"), size=(92, -1))
        self.search_btn.SetBackgroundColour(UI_ACCENT)
        self.search_btn.SetForegroundColour(wx.Colour(255, 255, 255))
        self.search_btn.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        self.prev_btn = wx.Button(panel, label=T("上一页"), size=(72, -1))
        self.page_choice = wx.ComboBox(
            panel, value="1", choices=["1"],
            style=wx.CB_DROPDOWN | wx.CB_READONLY, size=(64, -1),
        )
        self.page_choice.SetToolTip(T("选择页码"))
        self.page_choice.Enable(False)
        self.next_btn = wx.Button(panel, label=T("下一页"), size=(72, -1))
        self.page_label = wx.StaticText(panel, label=T("共 {total} 条").format(total=0))
        self.page_label.SetForegroundColour(UI_MUTED)
        self.settings_btn = wx.Button(panel, label=T("库设置"), size=(72, -1))

        for ctrl in (
            self.source_choice, self.prev_btn, self.page_choice, self.next_btn,
            self.settings_btn,
        ):
            ctrl.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        top.Add(self.source_choice, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        top.Add(self.keyword, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        top.Add(self.search_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        top.Add(self.prev_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        top.Add(self.page_choice, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        top.Add(self.next_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        top.Add(self.page_label, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        top.Add(self.settings_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        root.Add(top, 0, wx.EXPAND)

        # --- 主体：左右可拖拽分割（左：搜索结果/信息；右：按钮/预览）
        body = self.body_split = wx.SplitterWindow(
            panel, style=wx.SP_LIVE_UPDATE | wx.SP_3D
        )
        body.SetBackgroundColour(UI_BG)
        body.SetMinimumPaneSize(340)
        # 不使用 sash gravity：首次布局前 gravity 会把尺寸增量直接加到初始 sash，
        # 造成比例错乱；尺寸变化统一由 _on_*_split_size 按保存比例重算。
        body.SetSashGravity(0.0)

        # --- 左栏：上下可拖拽分割（上：搜索结果；下：元件信息/状态）
        left_pane = wx.Panel(body)
        left_pane.SetBackgroundColour(UI_BG)
        v_split = self.results_split = wx.SplitterWindow(
            left_pane, style=wx.SP_LIVE_UPDATE | wx.SP_3D
        )
        v_split.SetBackgroundColour(UI_BG)
        v_split.SetMinimumPaneSize(140)
        v_split.SetSashGravity(0.0)
        for splitter in (body, v_split):
            if hasattr(splitter, "SetHoverSashColor"):
                splitter.SetHoverSashColor(UI_ACCENT)

        # 上窗格：搜索结果列表
        results_pane = wx.Panel(v_split)
        results_pane.SetBackgroundColour(UI_BG)
        self.image_list = wx.ImageList(THUMB_SIZE, THUMB_SIZE)
        self._thumb_indices: dict[str, int] = {}
        placeholder = self._make_placeholder_bitmap()
        self._thumb_placeholder_idx = self.image_list.Add(placeholder)  # index 0

        results_box = wx.StaticBoxSizer(
            wx.VERTICAL, results_pane, T("  搜索结果（拖拽分隔条调整大小，列宽自适应）")
        )
        sb = results_box.GetStaticBox()
        sb.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        sb.SetForegroundColour(UI_ACCENT_DARK)
        # 去掉 LC_SINGLE_SEL，并启用扩展选择（Ctrl/Shift 多选）
        list_style = wx.LC_REPORT | wx.BORDER_SUNKEN | getattr(wx, "LC_EXTENDED", 0)
        self.list = wx.ListCtrl(sb, style=list_style)
        self.list.SetBackgroundColour(UI_CARD)
        self.list.SetImageList(self.image_list, wx.IMAGE_LIST_SMALL)
        for i, (_, width) in enumerate(COLUMNS):
            self.list.InsertColumn(i, column_title(i), width=width)
        # 列标题默认引用 image index 0（占位相机图），需显式设为无图，
        # 否则每个列标题前都会出现相机图标并挤掉文字。
        for i in range(len(COLUMNS)):
            self._set_column_title(i, column_title(i))
        self.list.SetMinSize((-1, 120))
        self.list.Bind(wx.EVT_SIZE, self._on_list_size)
        results_box.Add(self.list, 1, wx.EXPAND | wx.ALL, 4)
        results_pane.SetSizer(results_box)

        # 下窗格：元件信息 + 状态栏
        bottom_pane = wx.Panel(v_split)
        bottom_pane.SetBackgroundColour(UI_BG)
        bottom = wx.BoxSizer(wx.VERTICAL)
        info_label = wx.StaticText(bottom_pane, label=T("元件信息"))
        info_label.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        info_label.SetForegroundColour(UI_ACCENT_DARK)
        bottom.Add(info_label, 0, wx.LEFT | wx.TOP, 6)
        self.info = wx.TextCtrl(
            bottom_pane, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_NO_VSCROLL, size=(-1, 78)
        )
        self.info.SetBackgroundColour(UI_CARD)
        self.info.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        bottom.Add(self.info, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        status_panel = wx.Panel(bottom_pane)
        status_panel.SetBackgroundColour(wx.Colour(229, 238, 250))
        self.status = wx.StaticText(
            status_panel,
            label=T("就绪。选中元件后自动预览并预生成库；点击放置即吸附到鼠标指针。"),
        )
        self.status.SetForegroundColour(UI_ACCENT_DARK)
        status_sizer = wx.BoxSizer(wx.HORIZONTAL)
        status_sizer.Add(self.status, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        status_panel.SetSizer(status_sizer)
        bottom.Add(status_panel, 0, wx.EXPAND | wx.ALL, 4)
        bottom_pane.SetSizer(bottom)
        v_split.SplitHorizontally(results_pane, bottom_pane, -1)
        left_sizer = wx.BoxSizer(wx.VERTICAL)
        left_sizer.Add(v_split, 1, wx.EXPAND)
        left_pane.SetSizer(left_sizer)

        # --- 右栏：操作按钮在上 + 2×2 等大正方形田字预览在下
        right_pane = wx.Panel(body)
        right_pane.SetBackgroundColour(UI_BG)
        right = wx.BoxSizer(wx.VERTICAL)
        BTN_H = 40
        primary = wx.BoxSizer(wx.HORIZONTAL)
        self.place_sch_btn = wx.Button(right_pane, label=T("放置到原理图"), size=(-1, BTN_H))
        self.place_pcb_btn = wx.Button(right_pane, label=T("放置到 PCB"), size=(-1, BTN_H))
        self.export_btn = wx.Button(right_pane, label=T("导出生产文件"), size=(-1, BTN_H))
        for btn in (self.place_sch_btn, self.place_pcb_btn, self.export_btn):
            btn.SetBackgroundColour(UI_ACCENT)
            btn.SetForegroundColour(wx.Colour(255, 255, 255))
            btn.SetFont(wx.Font(11, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
            primary.Add(btn, 1, wx.ALL, 3)

        secondary = wx.BoxSizer(wx.HORIZONTAL)
        self.save_sym_btn = wx.Button(right_pane, label=T("保存符号库"), size=(-1, BTN_H))
        self.save_fp_btn = wx.Button(right_pane, label=T("保存封装库"), size=(-1, BTN_H))
        self.save_all_btn = wx.Button(right_pane, label=T("保存符号+封装+3D"), size=(-1, BTN_H))
        self.open_url_btn = wx.Button(right_pane, label=T("打开立创页面"), size=(-1, BTN_H))
        self.datasheet_btn = wx.Button(right_pane, label=T("数据手册"), size=(-1, BTN_H))
        for btn in (
            self.save_sym_btn, self.save_fp_btn, self.save_all_btn,
            self.open_url_btn, self.datasheet_btn,
        ):
            btn.SetBackgroundColour(UI_CARD)
            btn.SetForegroundColour(UI_TEXT)
            btn.SetFont(wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
            secondary.Add(btn, 1, wx.ALL, 3)

        right.Add(primary, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 4)
        right.Add(secondary, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 4)

        grid = self.preview_grid = SquareGridPanel(right_pane)
        cells = (
            ("实物照片", lambda sb: ProductPhotoPanel(sb), "photo_view"),
            ("3D 预览", lambda sb: Preview3DPanel(sb), "model3d_view"),
            ("符号预览", lambda sb: self._make_svg_view(sb), "sym_view"),
            ("封装预览", lambda sb: self._make_svg_view(sb), "fp_view"),
        )
        for title, factory, attr in cells:
            setattr(self, attr, grid.add_cell(T(title), factory))
        self.photo_view.Bind(wx.EVT_LEFT_DCLICK, lambda e: self._toggle_preview_max("photo_view"))
        self.model3d_view.Bind(wx.EVT_LEFT_DCLICK, lambda e: self._toggle_preview_max("model3d_view"))
        self.photo_view.SetToolTip(T("双击放大到整个预览区，再次双击还原"))
        self.model3d_view.SetToolTip(T("双击放大到整个预览区，再次双击还原"))
        right.Add(grid, 1, wx.EXPAND | wx.ALL, 4)
        right_pane.SetSizer(right)
        body.SplitVertically(left_pane, right_pane, -1)

        root.Add(body, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP | wx.BOTTOM, 4)
        panel.SetSizer(root)
        self._set_status_font()
        self._bind_splitters()
        self._bind_events()
        wx.CallAfter(self._apply_sash_positions)
        wx.CallAfter(self._resize_columns)

    @staticmethod
    def _make_placeholder_bitmap() -> wx.Bitmap:
        bmp = wx.Bitmap(THUMB_SIZE, THUMB_SIZE)
        dc = wx.MemoryDC(bmp)
        dc.SetBackground(wx.Brush(wx.Colour(234, 239, 246)))
        dc.Clear()
        dc.SetPen(wx.Pen(UI_BORDER, 1))
        dc.SetBrush(wx.Brush(wx.Colour(246, 249, 253)))
        dc.DrawRoundedRectangle(2, 2, THUMB_SIZE - 4, THUMB_SIZE - 4, 5)
        # 简易相机图标
        dc.SetPen(wx.Pen(UI_MUTED, 1))
        dc.SetBrush(wx.TRANSPARENT_BRUSH)
        dc.DrawRoundedRectangle(11, 17, THUMB_SIZE - 22, 20, 3)
        dc.DrawCircle(THUMB_SIZE // 2, 27, 5)
        dc.DrawLine(17, 17, 21, 13)
        dc.SelectObject(wx.NullBitmap)
        return bmp

    def _make_svg_view(self, parent):
        if HAVE_WEBVIEW:
            view = _html2.WebView.New(parent)
            view.SetPage(SVG_HTML.format(bg="#ffffff", svg=""), "")
            return view
        return FallbackSvgPanel(parent)

    def _toggle_preview_max(self, attr: str) -> None:
        view = getattr(self, attr, None)
        if view is not None:
            self.preview_grid.toggle_maximize(view)

    def _set_status_font(self):
        self.status.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))

    SASH_H_DEFAULT = 0.455
    SASH_V_DEFAULT = 0.78

    def _bind_splitters(self):
        self.body_split.Bind(wx.EVT_SPLITTER_SASH_POS_CHANGED, self._on_body_sash)
        self.results_split.Bind(wx.EVT_SPLITTER_SASH_POS_CHANGED, self._on_results_sash)
        self.body_split.Bind(wx.EVT_SPLITTER_DOUBLECLICKED, self._on_sash_reset)
        self.results_split.Bind(wx.EVT_SPLITTER_DOUBLECLICKED, self._on_sash_reset)
        # 窗口整体拉伸时，按用户保存的比例同步调整两个分隔条
        self.body_split.Bind(wx.EVT_SIZE, self._on_body_split_size)
        self.results_split.Bind(wx.EVT_SIZE, self._on_results_split_size)

    def _ratio_bounds(self, split: wx.SplitterWindow, ratio: float) -> float:
        lo, hi = (0.20, 0.80) if split is self.body_split else (0.20, 0.90)
        return max(lo, min(hi, ratio))

    def _split_extent(self, split: wx.SplitterWindow) -> int:
        size = split.GetClientSize()
        return size.Width if split is self.body_split else size.Height

    def _sash_ready(self, split: wx.SplitterWindow) -> bool:
        """忽略窗口尚未布局完成时的伪 sash 事件（此时尺寸可能只有 20px）。"""
        return self._split_extent(split) >= max(200, split.GetMinimumPaneSize() * 2)

    def _set_sash_by_ratio(self, split: wx.SplitterWindow, ratio: float) -> None:
        """按当前分隔条尺寸与保存比例重设 sash 位置。"""
        if not self._sash_ready(split):
            return
        ratio = self._ratio_bounds(split, ratio)
        want = int(self._split_extent(split) * ratio)
        if abs(split.GetSashPosition() - want) <= 1:
            return
        self._applying_sash = True
        try:
            split.SetSashPosition(want)
        finally:
            self._applying_sash = False

    def _apply_sash_positions(self):
        """Restore the user's draggable splitter ratios (or defaults)."""
        try:
            h_ratio = float(self.settings.get("split_h_ratio", self.SASH_H_DEFAULT))
            v_ratio = float(self.settings.get("split_v_ratio", self.SASH_V_DEFAULT))
            self._set_sash_by_ratio(self.body_split, h_ratio)
            self._set_sash_by_ratio(self.results_split, v_ratio)
        except Exception:
            pass
        self._resize_columns()

    def _on_body_split_size(self, event):
        if not self._applying_sash:
            h_ratio = float(self.settings.get("split_h_ratio", self.SASH_H_DEFAULT))
            self._set_sash_by_ratio(self.body_split, h_ratio)
        event.Skip()

    def _on_results_split_size(self, event):
        if not self._applying_sash:
            v_ratio = float(self.settings.get("split_v_ratio", self.SASH_V_DEFAULT))
            self._set_sash_by_ratio(self.results_split, v_ratio)
        event.Skip()

    def _on_body_sash(self, event):
        if not self._applying_sash and self._sash_ready(self.body_split):
            w = self._split_extent(self.body_split)
            ratio = self._ratio_bounds(self.body_split, self.body_split.GetSashPosition() / w)
            self.settings["split_h_ratio"] = round(ratio, 4)
            self._save_settings()
        self._resize_columns()
        event.Skip()

    def _on_results_sash(self, event):
        if not self._applying_sash and self._sash_ready(self.results_split):
            h = self._split_extent(self.results_split)
            ratio = self._ratio_bounds(self.results_split, self.results_split.GetSashPosition() / h)
            self.settings["split_v_ratio"] = round(ratio, 4)
            self._save_settings()
        self._resize_columns()
        event.Skip()

    def _on_sash_reset(self, event):
        """Double-click a sash to restore the default split ratio (no folding)."""
        if event.GetEventObject() is self.body_split:
            self.settings["split_h_ratio"] = self.SASH_H_DEFAULT
        else:
            self.settings["split_v_ratio"] = self.SASH_V_DEFAULT
        self._save_settings()
        self._apply_sash_positions()
        self._resize_columns()
        event.Veto()

    def _on_list_size(self, event):
        self._resize_columns()
        event.Skip()

    def _resize_columns(self) -> None:
        """让表格列宽随分隔条/窗口宽度等比缩放，避免固定列宽出现横向滚动条。"""
        try:
            # 原生 ListCtrl 的 GetClientSize 已扣除竖直滚动条宽度，
            # 无需再减 SYS_VSCROLL_X；留 2px 余量避免触发水平滚动条。
            avail = self.list.GetClientSize().Width
            target = max(200, avail - 2)
            if target == self._last_col_total:
                return
            widths = compute_column_widths(target)
            for i, width in enumerate(widths):
                if self.list.GetColumnWidth(i) != width:
                    self.list.SetColumnWidth(i, width)
            self._last_col_total = target
        except Exception:
            pass

    def _bind_events(self):
        self.search_btn.Bind(wx.EVT_BUTTON, self._on_search)
        self.keyword.Bind(wx.EVT_TEXT_ENTER, self._on_search)
        self.keyword.Bind(wx.EVT_COMBOBOX, self._on_history_selected)
        self.keyword.Bind(wx.EVT_CONTEXT_MENU, self._on_history_menu)
        self.page_choice.Bind(wx.EVT_COMBOBOX, self._on_page_selected)
        self.prev_btn.Bind(wx.EVT_BUTTON, lambda e: self._goto_page(self._page - 1))
        self.next_btn.Bind(wx.EVT_BUTTON, lambda e: self._goto_page(self._page + 1))
        self.settings_btn.Bind(wx.EVT_BUTTON, self._on_settings)
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select)
        self.list.Bind(wx.EVT_LIST_ITEM_FOCUSED, self._on_focus)
        self.list.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._on_deselect)
        self.list.Bind(wx.EVT_LIST_COL_CLICK, self._on_col_click)
        self.list.Bind(wx.EVT_LIST_COL_RIGHT_CLICK, self._on_col_right_click)
        self.place_sch_btn.Bind(wx.EVT_BUTTON, lambda e: self._on_place(CTX_SCHEMATIC))
        self.place_pcb_btn.Bind(wx.EVT_BUTTON, lambda e: self._on_place(CTX_PCB))
        self.save_sym_btn.Bind(wx.EVT_BUTTON, lambda e: self._on_save("symbol"))
        self.save_fp_btn.Bind(wx.EVT_BUTTON, lambda e: self._on_save("footprint"))
        self.save_all_btn.Bind(wx.EVT_BUTTON, lambda e: self._on_save("all"))
        self.open_url_btn.Bind(wx.EVT_BUTTON, self._on_open_url)
        self.datasheet_btn.Bind(wx.EVT_BUTTON, self._on_open_datasheet)
        self.export_btn.Bind(wx.EVT_BUTTON, self._on_export_production)
        self.Bind(wx.EVT_CLOSE, self._on_close)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _price_value(text: str) -> float:
        """把价格字符串（如 ``¥1.029`` / ``¥0.5~¥0.8``）解析为数值。"""
        if not text:
            return float("inf")
        nums = re.findall(r"\d+(?:\.\d+)?", str(text).replace(",", ""))
        return float(nums[0]) if nums else float("inf")

    def _sort_value(self, col: int, part: PartInfo) -> float:
        """返回某可排序列对应的排序数值（价格列使用当前选定的阶梯价）。"""
        if col == PRICE_COL:
            return LcscSearchFrame._price_value(self._price_cell_text(part))
        if col == STOCK_COL:
            return float(part.stock or 0)
        return 0.0

    def _selected_parts(self) -> list[PartInfo]:
        """按列表顺序返回当前多选中的所有元件。"""
        parts: list[PartInfo] = []
        idx = self.list.GetFirstSelected()
        while idx != -1:
            if 0 <= idx < len(self.parts):
                parts.append(self.parts[idx])
            idx = self.list.GetNextSelected(idx)
        return parts

    def _refresh_list(self) -> None:
        """根据 self.parts 的当前顺序重建列表行（保留已下载的缩略图）。"""
        self._suppress_select = True
        try:
            self.list.DeleteAllItems()
            for p in self.parts:
                idx = self.list.InsertItem(self.list.GetItemCount(), "")
                img = self._thumb_indices.get(p.key, self._thumb_placeholder_idx)
                self.list.SetItemImage(idx, img)
                self.list.SetItem(idx, 1, p.lcsc or p.uuid)
                self.list.SetItem(idx, 2, p.display_name)
                self.list.SetItem(idx, 3, p.brand)
                self.list.SetItem(idx, 4, p.package)
                self.list.SetItem(idx, 5, str(p.stock) if p.stock else "")
                self.list.SetItem(idx, PRICE_COL, self._price_cell_text(p))
                self.list.SetItem(idx, 7, p.part_type or p.category)
        finally:
            self._suppress_select = False
        # 结果行数变化可能导致竖直滚动条出现/消失，需同步重算列宽
        wx.CallAfter(self._resize_columns)

    def _set_column_title(self, col: int, title: str) -> None:
        """Set a column header text with no image, tolerating wx API differences.

        wxPython 4.4 makes column headers reference image index 0 by default,
        which shows the placeholder camera icon and squeezes the header text.
        SetImage(-1) together with LIST_MASK_IMAGE is required to clear it.
        """
        try:
            column = self.list.GetColumn(col)  # wx.ListItem
            column.SetText(title)
            column.SetImage(-1)
            column.SetMask(wx.LIST_MASK_TEXT | wx.LIST_MASK_IMAGE)
            self.list.SetColumn(col, column)
            return
        except Exception:
            pass
        try:
            self.list.SetColumnText(col, title)  # type: ignore[attr-defined]
        except Exception:
            pass

    def _set_sort_headers(self) -> None:
        """清除所有列标题箭头，并在当前排序列显示升序/降序指示。"""
        for i, (_, _) in enumerate(COLUMNS):
            self._set_column_title(i, column_title(i))
        if self._sort_col in SORTABLE_COLS:
            base = column_title(self._sort_col)
            self._set_column_title(
                self._sort_col, f"{base} {'▲' if self._sort_asc else '▼'}"
            )

    def _status(self, text: str) -> None:
        if wx.IsMainThread():
            self.status.SetLabel(text)
            self.status.Wrap(max(400, self.status.GetSize().Width))
            self.Layout()
        else:
            wx.CallAfter(self._status, text)

    def _save_settings(self) -> None:
        try:
            with open(self.settings_path, "w", encoding="utf-8") as fh:
                json.dump(self.settings, fh, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _update_context(self) -> None:
        has_selection = bool(self._selected_parts())
        enabled = has_selection and not self._busy and not self._placing
        self.place_sch_btn.Enable(enabled and self.session.is_open(CTX_SCHEMATIC))
        self.place_pcb_btn.Enable(enabled and self.session.is_open(CTX_PCB))
        self.save_sym_btn.Enable(enabled)
        self.save_fp_btn.Enable(enabled)
        self.save_all_btn.Enable(enabled)
        self.open_url_btn.Enable(has_selection)
        self.datasheet_btn.Enable(has_selection)
        self.export_btn.Enable(not self._busy and self.session.is_open(CTX_PCB))
        self.export_btn.SetToolTip(
            T("导出立创 SMT 生产文件（BOM + 坐标文件）")
            if self.session.is_open(CTX_PCB) else T("请先在 KiCad 中打开 PCB 编辑器")
        )
        self.datasheet_btn.SetToolTip(
            T("打开所选元件的数据手册（PDF）；无直链时从立创商城商品页查找")
        )
        self.place_sch_btn.SetToolTip(
            T("通过 IPC 放置符号并吸附到鼠标，移动后在原理图单击放下（R 旋转，Esc 取消）")
            if self.session.is_open(CTX_SCHEMATIC) else T("请先在 KiCad 中打开原理图编辑器")
        )
        self.place_pcb_btn.SetToolTip(
            T("通过 IPC 放置封装并吸附到鼠标，移动后在 PCB 单击放下（R 旋转，Esc 取消）")
            if self.session.is_open(CTX_PCB) else T("请先在 KiCad 中打开 PCB 编辑器")
        )

    def _page_count(self) -> int:
        return max(
            1,
            (int(self._total or 0) + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE,
        )

    def _build_page_choice(self, total: int) -> None:
        pages = max(1, (int(total or 0) + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
        self._page = min(max(self._page, 1), pages)
        self.page_choice.SetItems([str(i) for i in range(1, pages + 1)])
        self.page_choice.SetSelection(self._page - 1)
        self.page_choice.Enable(pages > 1 and not self._busy)

    def _on_page_selected(self, event) -> None:
        value = event.GetString().strip()
        if value.isdigit():
            self._goto_page(int(value))
        event.Skip()

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self.search_btn.Enable(not busy)
        self.prev_btn.Enable(not busy and self._page > 1)
        self.page_choice.Enable(not busy and self._page_count() > 1)
        self.next_btn.Enable(not busy and self._page < self._page_count())
        if message:
            self._status(message)
        self._update_context()

    def _show_svg(self, view, svg: str) -> None:
        if not HAVE_WEBVIEW:
            view.set_svg(svg)
            return
        dark = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW).GetLuminance() < 100
        bg = "#1e1e1e" if dark else "#ffffff"
        try:
            view.SetPage(SVG_HTML.format(bg=bg, svg=svg or ""), "")
        except Exception:
            pass

    def _show_info(self, part: PartInfo, message: str = "") -> None:
        source = T("立创商城") if part.source == SOURCE_LCSC else T("立创EDA 库")
        price_text = self._price_cell_text(part)
        quantity = self._price_tier_qty()
        if quantity > 0 and price_text:
            price_text = f"{price_text} ({quantity}+)"
        lines = [
            T("C 编号: {lcsc}    来源: {source}").format(lcsc=part.lcsc or "-", source=source),
            T("型号: {model}    品牌: {brand}").format(
                model=part.display_name, brand=part.brand or "-"
            ),
            T("封装: {package}    库存: {stock}    价格: {price}").format(
                package=part.package or "-", stock=part.stock or "-", price=price_text or "-"
            ),
        ]
        if part.datasheet_url:
            lines.append(T("数据手册: {url}  （点击“数据手册”按钮打开）").format(
                url=part.datasheet_url
            ))
        if message:
            lines.append(message)
        self.info.SetValue("\n".join(lines))

    def _converter(self) -> LcscConverter:
        root = self.settings.get("lib_root") or os.path.join(self.settings_path, "lcsc_kicad")
        nick = self.settings.get("lib_nickname") or DEFAULT_LIB_NICKNAME
        return LcscConverter(self.api, root, nick, kicad_cli=self.kicad_cli)

    def _ensure_saved(
        self, part: PartInfo, symbol: bool, footprint: bool, model3d: bool
    ) -> ConvertResult:
        conv = self._converter()
        res = conv.convert(
            part,
            symbol=symbol,
            footprint=footprint,
            model3d=model3d,
            overwrite=True,
            cad_data=self._cad_cache.get(part.key),
        )
        if res.symbol_name or res.footprint_name:
            has_sym = res.symbol_name or os.path.isfile(conv.symbol_lib_path)
            has_fp = res.footprint_name or os.path.isdir(conv.footprint_lib_path)
            if has_sym:
                self.session.ensure_library(
                    conv.lib_nickname, conv.symbol_lib_path, True,
                    "LCSC / EasyEDA 符号库",
                )
            if has_fp:
                self.session.ensure_library(
                    conv.lib_nickname, conv.footprint_lib_path, False,
                    "LCSC / EasyEDA 封装库",
                )
        return res

    # ------------------------------------------------------------------
    # Background library preparation (the key to fast placement)
    # ------------------------------------------------------------------

    def _prepare_part(self, part: PartInfo) -> PreparedPart:
        """Convert symbol+footprint+STEP model and register the libraries."""
        conv = self._converter()
        cad = self.api.get_cad_data(part)
        self._cad_cache[part.key] = cad
        res = conv.convert(
            part,
            symbol=True,
            footprint=True,
            model3d=True,
            overwrite=True,
            cad_data=cad,
            skip_if_exists=True,
        )
        if res.symbol_name:
            self.session.ensure_library(
                conv.lib_nickname, conv.symbol_lib_path, True, "LCSC / EasyEDA 符号库"
            )
        if res.footprint_name:
            self.session.ensure_library(
                conv.lib_nickname, conv.footprint_lib_path, False, "LCSC / EasyEDA 封装库"
            )
        return PreparedPart(
            symbol_lib_id=res.symbol_lib_id,
            footprint_lib_id=res.footprint_lib_id,
            cad_data=cad,
            messages=res.messages,
        )

    def _ensure_prepared_bg(self, part: PartInfo) -> PreparedPart | None:
        """Single-flight background preparation; safe to call from any thread."""
        key = part.key
        if key in self._prepared:
            return self._prepared[key]
        with self._prepare_cond:
            if key in self._prepare_running:
                while key in self._prepare_running:
                    self._prepare_cond.wait()
                return self._prepared.get(key)
            self._prepare_running.add(key)
        try:
            prep = self._prepare_part(part)
            self._prepared[key] = prep
            return prep
        except Exception:
            return None
        finally:
            with self._prepare_cond:
                self._prepare_running.discard(key)
                self._prepare_cond.notify_all()

    def _start_prewarm(self, part: PartInfo):
        if part.key in self._prepared:
            return

        def work():
            prep = self._ensure_prepared_bg(part)
            if prep is not None:
                wx.CallAfter(self._prewarm_done, part, prep)

        threading.Thread(target=work, daemon=True).start()

    def _prewarm_done(self, part: PartInfo, prep: PreparedPart):
        if self.selected is part and not self._busy and not self._placing:
            self._status(T("库已就绪：点击「放置」后元件吸附到鼠标指针，在 KiCad 中单击放下。"))

    # ------------------------------------------------------------------
    # Search & preview
    # ------------------------------------------------------------------

    def _search_history(self) -> list[str]:
        history = self.settings.get("search_history")
        if not isinstance(history, list):
            return []
        return [str(item).strip() for item in history if str(item).strip()]

    def _record_search(self, keyword: str) -> None:
        keyword = keyword.strip()
        if not keyword:
            return
        history = [keyword] + [
            item for item in self._search_history() if item != keyword
        ]
        self.settings["search_history"] = history[:SEARCH_HISTORY_LIMIT]
        self._refresh_history_choices()

    def _refresh_history_choices(self) -> None:
        current = self.keyword.GetValue()
        self.keyword.SetItems(self._search_history())
        if current:
            self.keyword.SetValue(current)

    def _on_history_selected(self, event) -> None:
        keyword = event.GetString().strip()
        if keyword:
            self.keyword.SetValue(keyword)
            self._on_search()
        event.Skip()

    def _on_history_menu(self, _event=None) -> None:
        # Right-click the search box to clear the saved search history.
        menu = wx.Menu()
        if self._search_history():
            clear_item = menu.Append(wx.ID_ANY, T("清除搜索历史"))
            menu.Bind(
                wx.EVT_MENU, lambda _e: self._clear_search_history(), clear_item
            )
        else:
            item = menu.Append(wx.ID_ANY, T("暂无搜索历史"))
            item.Enable(False)
        self.keyword.PopupMenu(menu)
        menu.Destroy()

    def _clear_search_history(self) -> None:
        self.settings["search_history"] = []
        self._refresh_history_choices()
        self._save_settings()
        self._status(T("搜索历史已清除"))

    def _on_search(self, _event=None):
        kw = self.keyword.GetValue().strip()
        if not kw:
            wx.MessageBox(
                T("请输入搜索关键字或立创 C 编号。"), caption("提示"),
                wx.OK | wx.ICON_INFORMATION,
            )
            return
        self._record_search(kw)
        self._page = 1
        self._do_search(kw)

    def _goto_page(self, page: int):
        if page < 1:
            return
        kw = self.keyword.GetValue().strip()
        if kw:
            self._page = page
            self._do_search(kw)

    def _do_search(self, kw: str):
        source = SOURCE_LCSC if self.source_choice.GetSelection() == 0 else SOURCE_EASYEDA
        self.settings["source"] = source
        self._save_settings()
        token = self._search_token = self._search_token + 1
        self._set_busy(True, T("正在搜索 {kw} ...").format(kw=kw))

        def work():
            try:
                if source == SOURCE_LCSC:
                    # Region + currency follow the active language:
                    # Chinese -> China site/CNY, other languages -> English site/USD.
                    parts, total = self.api.search_lcsc(
                        kw, self._page, SEARCH_PAGE_SIZE, chinese=is_chinese()
                    )
                else:
                    parts, total = self.api.search_easyeda(
                        kw, self._page, SEARCH_PAGE_SIZE
                    )
                wx.CallAfter(self._search_done, token, parts, total, None)
            except Exception as exc:
                wx.CallAfter(self._search_done, token, [], 0, exc)

        threading.Thread(target=work, daemon=True).start()

    def _search_done(self, token: int, parts: list[PartInfo], total: int, err: Exception | None):
        if token != self._search_token:
            return
        self.parts = parts
        self._total = total
        self.selected = None
        self._sort_col = None  # 新搜索重置排序状态
        self._sort_asc = True
        self._set_busy(False)
        self._refresh_list()
        # 列标题只是装饰：任何 wx 版本差异导致的异常都不能阻断缩略图/预览加载。
        try:
            self._set_sort_headers()  # 清除上次排序残留的箭头
        except Exception:
            pass
        try:
            self._build_page_choice(total)
            self.page_label.SetLabel(T("共 {total} 条").format(total=total))
        except Exception:
            pass
        if err:
            self._status(T("搜索失败: {err}").format(err=err))
            self.info.SetValue(str(err))
        elif not parts:
            self._status(T("未找到匹配元件。可尝试立创 C 编号或切换搜索源。"))
            self.info.SetValue("")
            self._clear_previews()
        else:
            self._status(T("找到 {total} 条结果。选中一行即可同时查看四项预览。").format(total=total))
            self.list.Select(0)
            # 核心加载：缩略图与预览必须执行，各自独立防护，互不阻断。
            try:
                self._load_preview(self.parts[0])
            except Exception:
                pass
            try:
                self._load_thumbnails(token, parts)
            except Exception:
                pass
        try:
            self._update_context()
        except Exception:
            pass

    def _load_thumbnails(self, token: int, parts: list[PartInfo]) -> None:
        """Fill the first column with the same photos used by the preview pane."""
        from concurrent.futures import ThreadPoolExecutor

        def fetch(part: PartInfo):
            if token != self._search_token:
                return
            data = None
            # Reuse the shared cache the photo preview reads: if the preview
            # can show this part, the list can show it too.
            try:
                data = self.api.get_cached_image_bytes(part)
            except Exception:
                pass
            if not data:
                try:
                    data = self.api.get_part_image_bytes(part, thumbnail=True)
                except Exception:
                    pass
            if data:
                wx.CallAfter(self._thumb_done, token, part.key, data)

        # Signed image URLs expire, but a C number can recover a permanent
        # product-page link, so include every part that has one.
        candidates = [p for p in parts if p.image_url or p.thumb_url or p.lcsc]

        def work():
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(fetch, candidates))

        threading.Thread(target=work, daemon=True).start()

    def _thumb_done(self, token: int, key: str, data: bytes) -> None:
        if token != self._search_token or key in self._thumb_indices:
            return
        try:
            import io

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
            w, h = img.GetWidth(), img.GetHeight()
            side = min(w, h)
            if side <= 0:
                return
            if w != h:
                img = img.GetSubImage(wx.Rect((w - side) // 2, (h - side) // 2, side, side))
            img = img.Scale(THUMB_SIZE, THUMB_SIZE, wx.IMAGE_QUALITY_HIGH)
            img_idx = self.image_list.Add(img.ConvertToBitmap())
            self._thumb_indices[key] = img_idx
            for i, p in enumerate(self.parts):
                if p.key == key:
                    self.list.SetItemImage(i, img_idx)
                    break
        except Exception:
            pass

    def _on_select(self, event):
        if self._suppress_select:
            event.Skip()
            return
        # 多选时预览跟随最后点选的那一项
        idx = event.GetIndex()
        if 0 <= idx < len(self.parts):
            self._load_preview(self.parts[idx])
        self._update_context()
        event.Skip()

    def _on_focus(self, event):
        if self._suppress_select:
            event.Skip()
            return
        # 键盘上下移动焦点时同步预览，但避免与 _on_select 重复加载
        idx = event.GetIndex()
        part = self.parts[idx] if 0 <= idx < len(self.parts) else None
        if part is not None and part is not self.selected:
            self._load_preview(part)
        event.Skip()

    def _on_deselect(self, event):
        if self._suppress_select:
            event.Skip()
            return
        # 取消选择后若已无选中项，清空预览与当前元件
        if not self._selected_parts():
            self.selected = None
            self._clear_previews()
            self.info.SetValue("")
        self._update_context()
        event.Skip()

    def _on_col_click(self, event):
        # 点击库存/价格列：首次升序，再次降序，如此切换；切换列时重置为升序
        col = event.GetColumn()
        if col in SORTABLE_COLS:
            selected_keys = {p.key for p in self._selected_parts()}
            if self._sort_col == col and self._sort_asc:
                self._sort_asc = False
            else:
                self._sort_asc = True
            self._sort_col = col
            # Python 排序稳定：同值保持原有相对顺序
            self.parts.sort(key=lambda p: self._sort_value(col, p), reverse=not self._sort_asc)
            self._refresh_list()
            self._set_sort_headers()
            # 排序后按 key 恢复原选中项（抑制事件，避免逐个重载预览）
            self._suppress_select = True
            try:
                for i, p in enumerate(self.parts):
                    if p.key in selected_keys:
                        self.list.Select(i)
            finally:
                self._suppress_select = False
            name = column_title(col)
            order = T("升序") if self._sort_asc else T("降序")
            self._status(T("{name}已按{order}排列。").format(name=name, order=order))
        event.Skip()

    def _tier_price(self, part: PartInfo, quantity: int) -> float | None:
        """Unit price at *quantity* (the tier whose start is the largest <= it)."""
        tiers = part.price_tiers or []
        if quantity <= 0 or not tiers:
            return None
        chosen: float | None = None
        for tier in tiers:
            price = tier.get("price")
            if price is None:
                continue
            try:
                start = int(tier.get("start") or 0)
            except (TypeError, ValueError):
                start = 0
            if start <= quantity:
                try:
                    chosen = float(price)
                except (TypeError, ValueError):
                    continue
            else:
                break
        if chosen is None:
            try:
                first = tiers[0].get("price")
                chosen = float(first) if first is not None else None
            except (TypeError, ValueError):
                chosen = None
        return chosen

    def _price_tier_qty(self) -> int:
        try:
            return max(0, int(self.settings.get("price_tier_qty") or 0))
        except (TypeError, ValueError):
            return 0

    def _price_cell_text(self, part: PartInfo) -> str:
        """Text shown in the price column (one chosen tier, not a summary)."""
        quantity = self._price_tier_qty()
        if quantity > 0:
            price = self._tier_price(part, quantity)
            if price is not None:
                symbol = "¥" if part.price_currency == "CNY" else "$"
                return f"{symbol}{format_price_number(price)}"
        return part.price

    def _refresh_price_cells(self) -> None:
        for index, part in enumerate(self.parts):
            self.list.SetItem(index, PRICE_COL, self._price_cell_text(part))

    def _tier_quantities(self) -> list[int]:
        """Tier thresholds for the menu (selected part, else current results)."""
        part = self.selected
        parts = [part] if part is not None else self.parts
        quantities: set[int] = set()
        for item in parts:
            for tier in item.price_tiers or []:
                try:
                    start = int(tier.get("start") or 0)
                except (TypeError, ValueError):
                    continue
                if start > 0:
                    quantities.add(start)
        current = self._price_tier_qty()
        if current > 0:
            quantities.add(current)
        return sorted(quantities)

    def _resort_parts(self) -> None:
        if self._sort_col is None:
            return
        selected_keys = {p.key for p in self._selected_parts()}
        self.parts.sort(
            key=lambda p: self._sort_value(self._sort_col, p),
            reverse=not self._sort_asc,
        )
        self._refresh_list()
        self._set_sort_headers()
        self._suppress_select = True
        try:
            for i, p in enumerate(self.parts):
                if p.key in selected_keys:
                    self.list.Select(i)
        finally:
            self._suppress_select = False

    def _set_price_tier_qty(self, quantity: int) -> None:
        quantity = max(0, int(quantity))
        if self._price_tier_qty() == quantity:
            return
        self.settings["price_tier_qty"] = quantity
        self._save_settings()
        self._refresh_price_cells()
        if self.selected is not None:
            try:
                self._show_info(self.selected)
            except Exception:
                pass
        if self._sort_col == PRICE_COL:
            self._resort_parts()
        try:
            if quantity > 0:
                self._status(T("价格已按 {qty}+ 阶梯显示").format(qty=quantity))
            else:
                self._status(T("价格已按首档显示"))
        except Exception:
            pass

    def _ask_price_tier_qty(self, _event=None) -> None:
        current = self._price_tier_qty() or 1
        dlg = wx.NumberEntryDialog(
            self,
            T("输入要显示的价格数量（按该数量匹配阶梯价）"),
            T("数量"),
            T("自定义阶梯数量"),
            current,
            1,
            100000000,
        )
        if dlg.ShowModal() == wx.ID_OK:
            try:
                quantity = int(dlg.GetValue())
            except (TypeError, ValueError):
                quantity = 0
            if quantity > 0:
                self._set_price_tier_qty(quantity)
        dlg.Destroy()

    def _on_col_right_click(self, event) -> None:
        try:
            col = event.GetColumn()
        except Exception:
            col = -1
        if col == PRICE_COL:
            self._show_price_menu()
            return
        event.Skip()

    def _show_price_menu(self) -> None:
        menu = wx.Menu()
        quantities_menu = wx.Menu()
        current = self._price_tier_qty()
        item = quantities_menu.AppendRadioItem(wx.ID_ANY, T("首档价"))
        item.Check(current == 0)
        menu.Bind(wx.EVT_MENU, lambda _e: self._set_price_tier_qty(0), item)
        for quantity in self._tier_quantities():
            item = quantities_menu.AppendRadioItem(wx.ID_ANY, f"{quantity}+")
            item.Check(current == quantity)
            menu.Bind(
                wx.EVT_MENU,
                lambda _e, value=quantity: self._set_price_tier_qty(value),
                item,
            )
        menu.AppendSubMenu(quantities_menu, T("阶梯数量"))
        item = menu.Append(wx.ID_ANY, T("自定义阶梯数量..."))
        menu.Bind(wx.EVT_MENU, self._ask_price_tier_qty, item)
        menu.AppendSeparator()
        item = menu.Append(wx.ID_ANY, T("查看所选元件阶梯价"))
        item.Enable(self.selected is not None)
        menu.Bind(wx.EVT_MENU, lambda _e: self._show_price_tiers(), item)
        pos = self.list.ScreenToClient(wx.GetMousePosition())
        self.list.PopupMenu(menu, pos)
        menu.Destroy()

    def _show_price_tiers(self, _event=None) -> None:
        part = self.selected
        if part is None:
            return
        if self._price_frame is None:
            self._price_frame = PriceTierFrame(self, part)
        else:
            self._price_frame.update(part)
        self._price_frame.Show()
        self._price_frame.Raise()

    def _clear_previews(self):
        self.photo_view.clear()
        self._show_svg(self.sym_view, "")
        self._show_svg(self.fp_view, "")
        self.model3d_view.clear()

    def _load_preview(self, part: PartInfo):
        self.selected = part
        if self._price_frame is not None:
            try:
                self._price_frame.update(part)
            except Exception:
                pass
        self._show_info(part, T("正在加载预览与库条目 ..."))
        self._clear_previews()
        self._update_context()
        # Pre-generate KiCad libraries in the background so placing is instant.
        self._start_prewarm(part)
        token = self._preview_token = self._preview_token + 1

        # Paint a cached photo immediately (disk read only, no network), then
        # refresh the full-size image in its own thread so it is never blocked
        # by the (slower) CAD/SVG download below.
        cached = self.api.get_cached_image_bytes(part) or self.api.get_cached_image_bytes(part, thumbnail=True)
        if cached:
            self.photo_view.set_image_bytes(cached)
        self._load_photo(token, part)

        def work():
            svgs: dict[str, str] = {}
            err: Exception | None = None
            try:
                svgs = self.api.get_preview_svgs(part)
            except Exception as exc:
                err = exc
            wx.CallAfter(self._preview_done, token, part, svgs, err)

        threading.Thread(target=work, daemon=True).start()
        self._load_3d(part)

    def _load_photo(self, token: int, part: PartInfo) -> None:
        """Fetch the full-size product photo in parallel with SVG/3D previews."""
        def work():
            photo: bytes | None = None
            try:
                photo = self.api.get_part_image_bytes(part)
            except Exception:
                pass
            if photo:
                wx.CallAfter(self._photo_done, token, part, photo)

        threading.Thread(target=work, daemon=True).start()

    def _photo_done(self, token: int, part: PartInfo, photo: bytes) -> None:
        if token != self._preview_token or self.selected is not part:
            return
        self.photo_view.set_image_bytes(photo)

    def _preview_done(
        self, token: int, part: PartInfo, svgs: dict[str, str], err: Exception | None,
    ):
        if token != self._preview_token or self.selected is not part:
            return
        self.svgs = svgs
        self._show_svg(self.sym_view, svgs.get("symbol", ""))
        self._show_svg(self.fp_view, svgs.get("footprint", ""))
        note = "" if not err else T("预览加载提示: {err}").format(err=err)
        if not svgs.get("symbol") and not svgs.get("footprint"):
            note = T("未获取到官方 SVG 预览；可点击“保存”后由 KiCad 生成库文件。")
        self._show_info(part, note)

    def _load_3d(self, part: PartInfo):
        token = self._preview_token
        # The panel starts in a waiting state; once the CAD metadata is read it
        # either keeps waiting for the OBJ download or switches to "no model".
        self.model3d_view.set_loading()

        def work():
            obj = None
            pads = []
            offset = (0.0, 0.0, 0.0)
            rotation = (0.0, 0.0, 0.0)
            err: Exception | None = None
            try:
                if not self.api.has_3d_model(part):
                    wx.CallAfter(
                        self._3d_done, token, part, None, pads, offset, rotation, None
                    )
                    return
                obj = self.api.get_3d_model_obj(part)
            except Exception as exc:
                err = exc
            if obj:
                try:
                    pads, offset, rotation = self.api.get_pad_geometry(part)
                except Exception:
                    pass
            wx.CallAfter(
                self._3d_done, token, part, obj, pads, offset, rotation, err
            )

        threading.Thread(target=work, daemon=True).start()

    def _3d_done(
        self, token: int, part: PartInfo, obj: str | None,
        pads: list, offset: tuple[float, float, float],
        rotation: tuple[float, float, float], err: Exception | None,
    ):
        if token != self._preview_token or self.selected is not part:
            return
        if obj:
            self.model3d_view.set_model(obj, pads, offset, rotation)
            return
        if err is not None:
            self.model3d_view.set_error()
            note = T("3D 模型加载失败: {err}").format(err=err)
        else:
            self.model3d_view.set_no_model()
            note = T("该元件暂无 3D 模型")
        cur = self.info.GetValue()
        if note not in cur:
            self._show_info(part, note)

    # ------------------------------------------------------------------
    # Actions (all executed in background threads to keep the UI responsive)
    # ------------------------------------------------------------------

    def _run_action(self, fn):
        targets = self._selected_parts()
        if not targets or self._busy or self._placing:
            return
        label = targets[0].key if len(targets) == 1 else T("{n} 个元件").format(n=len(targets))
        self._set_busy(True, T("正在处理 {label} ...").format(label=label))

        def work():
            messages: list[str] = []
            err: Exception | None = None
            for part in targets:
                try:
                    msg = fn(part)
                    if msg:
                        messages.append(msg)
                except Exception as exc:
                    err = exc
                    break
            sep = "；" if is_chinese() else "; "
            summary = sep.join(messages) or T("已处理 {n} 个元件").format(n=len(targets))
            wx.CallAfter(self._action_done, targets[0], summary, err)

        threading.Thread(target=work, daemon=True).start()

    def _action_done(self, part: PartInfo, message: str, err: Exception | None):
        self._set_busy(False)
        if err is not None:
            detail = "".join(traceback.format_exception_only(type(err), err)).strip()
            self._status(T("操作失败: {detail}").format(detail=detail))
            self._show_info(part, T("操作失败: {detail}").format(detail=detail))
            wx.MessageBox(
                f"{detail}\n\n{T('请查看 KiCad 消息面板或确认 API 已启用。')}",
                caption("操作失败"), wx.OK | wx.ICON_ERROR,
            )
        else:
            self._status(message)
            self._show_info(part, message)

    def _on_place(self, target: str):
        targets = self._selected_parts()
        if not targets or self._busy or self._placing:
            return
        if not self.session.is_open(CTX_SCHEMATIC if target == CTX_SCHEMATIC else CTX_PCB):
            return
        primary = targets[0]
        batch = len(targets) > 1
        self._placing = True
        self._set_busy(True, (
            T("正在准备 {n} 个元件并放置 ...").format(n=len(targets)) if batch
            else T("正在准备 {key} 并吸附到鼠标 ...").format(key=primary.key)
        ))
        # Let the KiCad editor come to the front so the cursor-attached item is visible.
        self.Lower()

        def work():
            if not batch:
                part = primary
                prep = self._ensure_prepared_bg(part)
                if prep is None:
                    raise RuntimeError(T("元件库准备失败，请查看 KiCad 消息面板"))
                pos = tuple(self.settings.get("symbol_position", [100.0, 100.0]))
                pos_mm = (float(pos[0]), float(pos[1]))
                if target == CTX_SCHEMATIC:
                    if not prep.symbol_lib_id:
                        raise RuntimeError(T("符号转换失败"))
                    _item, attached = self.session.place_symbol_interactive(prep.symbol_lib_id, pos_mm)
                    msg = (
                        T("符号 {lib_id}：{hint}").format(lib_id=prep.symbol_lib_id, hint=interactive_hint())
                        if attached
                        else T("已放置到原理图: {lib_id} (位置 {x}, {y} mm)").format(
                            lib_id=prep.symbol_lib_id, x=f"{pos_mm[0]:g}", y=f"{pos_mm[1]:g}"
                        )
                    )
                else:
                    if not prep.footprint_lib_id:
                        raise RuntimeError(T("封装转换失败"))
                    _item, attached = self.session.place_footprint_interactive(prep.footprint_lib_id)
                    msg = (
                        T("封装 {lib_id}：{hint}").format(lib_id=prep.footprint_lib_id, hint=interactive_hint())
                        if attached
                        else T("已放置到 PCB: {lib_id}").format(lib_id=prep.footprint_lib_id)
                    )
                wx.CallAfter(self._place_done, part, msg, None, attached)
                return

            # 多选：一次只能吸附一个到鼠标，因此逐个放到错开的位置。
            base = tuple(self.settings.get("symbol_position", [100.0, 100.0]))
            bx, by = float(base[0]), float(base[1])
            step = 25.4  # 1 英寸栅格，避免重叠
            placed: list[str] = []
            for i, part in enumerate(targets):
                prep = self._ensure_prepared_bg(part)
                if prep is None:
                    raise RuntimeError(T("{key} 元件库准备失败").format(key=part.key))
                pos_mm = (bx + (i % 8) * step, by + (i // 8) * step)
                if target == CTX_SCHEMATIC:
                    if not prep.symbol_lib_id:
                        raise RuntimeError(T("{key} 符号转换失败").format(key=part.key))
                    self.session.place_symbol(prep.symbol_lib_id, pos_mm)
                    placed.append(prep.symbol_lib_id)
                else:
                    if not prep.footprint_lib_id:
                        raise RuntimeError(T("{key} 封装转换失败").format(key=part.key))
                    self.session.place_footprint(prep.footprint_lib_id, pos_mm)
                    placed.append(prep.footprint_lib_id)
            where = T("原理图") if target == CTX_SCHEMATIC else T("PCB")
            msg = T("已批量放置 {n} 个元件到{where}: {list}").format(
                n=len(placed), where=where, list=", ".join(placed)
            )
            wx.CallAfter(self._place_done, primary, msg, None, False)

        def runner():
            try:
                work()
            except Exception as exc:
                wx.CallAfter(self._place_done, primary, "", exc, False)

        threading.Thread(target=runner, daemon=True).start()

    def _place_done(
        self, part: PartInfo, message: str, err: Exception | None, attached: bool
    ):
        self._placing = False
        self._set_busy(False)
        if err is not None:
            self.Raise()
            detail = "".join(traceback.format_exception_only(type(err), err)).strip()
            self._status(T("放置失败: {detail}").format(detail=detail))
            self._show_info(part, T("放置失败: {detail}").format(detail=detail))
            hint = T("请确认 KiCad API 已启用，且当前没有正在进行的交互放置（按 Esc 取消）。")
            if "not found" in detail.lower():
                hint += "\n\n" + T(
                    "若提示找不到 LCSC_KICAD 库中的符号/封装，请完全退出并重启 KiCad 11："
                    "首次安装本插件或更新库表后，KiCad 需要重启才会加载新的全局库表。"
                )
                # A library-root / nickname change writes into a new folder while
                # the global table row still points at the old one.
                if "旧库路径" in detail:
                    hint += "\n\n" + T(
                        "若在刚修改「KiCad 库根目录」或库昵称后出现此错误，元件需重新生成："
                        "在插件中对该元件点一次「保存」或重新放置，让其写入新库目录，"
                        "再完全退出并重启 KiCad 11 加载新的全局库表。"
                    )
            wx.MessageBox(
                f"{detail}\n\n{hint}",
                caption("放置失败"), wx.OK | wx.ICON_ERROR,
            )
        else:
            self._status(message)
            self._show_info(part, message)

    def _on_save(self, mode: str):
        def action(part: PartInfo) -> str:
            res = self._ensure_saved(
                part,
                symbol=mode in ("symbol", "all"),
                footprint=mode in ("footprint", "all"),
                model3d=mode == "all",
            )
            lines = ["；".join(res.messages) or T("已保存到 KiCad 库")] if is_chinese() else [
            "; ".join(res.messages) or T("已保存到 KiCad 库")
        ]
        return lines[0]

        self._run_action(action)

    def _on_open_url(self, _event):
        parts = self._selected_parts()
        if not parts:
            return
        urls: list[str] = []
        for part in parts:
            # Chinese UI opens the 立创商城中文站; other languages open the
            # English site product page.
            url = part.shop_url()
            if url and url not in urls:
                urls.append(url)
        if urls:
            import webbrowser

            for url in urls:
                webbrowser.open(url)
        else:
            wx.MessageBox(
                T("所选元件没有可用的商城页面链接。"), caption("提示"),
                wx.OK | wx.ICON_INFORMATION,
            )

    def _on_open_datasheet(self, _event):
        """Open the datasheet PDF for every selected part (deduplicated)."""
        parts = self._selected_parts()
        if not parts or self._busy:
            return
        self._set_busy(True, T("正在获取数据手册链接 ..."))

        def work():
            urls: list[str] = []
            no_link: list[PartInfo] = []
            for part in parts:
                try:
                    url = self.api.get_datasheet_url(part)
                except Exception:
                    url = ""
                if url:
                    if url not in urls:
                        urls.append(url)
                else:
                    no_link.append(part)
            wx.CallAfter(self._datasheet_done, urls, no_link)

        threading.Thread(target=work, daemon=True).start()

    def _datasheet_done(self, urls: list[str], no_link: list[PartInfo]):
        self._set_busy(False)
        import webbrowser

        if not urls:
            # 没有直链时退回中文站商品页，用户可在页面内点击“数据手册”。
            pages: list[str] = []
            for part in no_link:
                page = part.shop_url()
                if page and page not in pages:
                    pages.append(page)
            if pages:
                for page in pages:
                    webbrowser.open(page)
                self._status(T("未找到直接数据手册链接，已打开立创商城商品页，请在页面内点击“数据手册”。"))
            else:
                wx.MessageBox(
                    T("所选元件没有可用的数据手册链接。"), caption("提示"),
                    wx.OK | wx.ICON_INFORMATION,
                )
            return

        for url in urls:
            webbrowser.open(url)
        note = T("已打开 {n} 个数据手册。").format(n=len(urls))
        if no_link:
            note += T("另有 {n} 个元件未找到直链。").format(n=len(no_link))
        self._status(note)
        if self.selected is not None:
            self._show_info(self.selected, note)

    def _on_export_production(self, _event):
        """Export JLC / LCSC SMT BOM + CPL for the currently open PCB."""
        if not self.session.is_open(CTX_PCB):
            wx.MessageBox(
                T("请先在 KiCad 中打开 PCB 编辑器"), caption("提示"),
                wx.OK | wx.ICON_INFORMATION,
            )
            return
        try:
            from lcsc_export import default_output_dir, export_jlc_smt
            target = default_output_dir(self.session)
        except Exception:
            target = ""
        if not target:
            wx.MessageBox(
                T("找不到当前工程目录，无法确定默认导出位置。请先保存工程后再导出。"), caption("提示"),
                wx.OK | wx.ICON_INFORMATION,
            )
            return
        try:
            result = export_jlc_smt(self.session, target)
        except Exception as exc:
            wx.MessageBox(
                T("导出失败: {err}").format(err=exc), caption("提示"),
                wx.OK | wx.ICON_ERROR,
            )
            return
        if not result.parts:
            wx.MessageBox(
                T("当前 PCB 没有可导出的元件。"), caption("提示"),
                wx.OK | wx.ICON_INFORMATION,
            )
            return
        msg = T("已导出立创 SMT 生产文件:\n{files}\n\n元件: {n} 个（BOM {bom} 行，跳过 {skip} 个不贴装）").format(
            files=f"{result.bom_path}\n{result.cpl_path}",
            n=len(result.parts),
            bom=result.bom_rows,
            skip=result.skipped,
        )
        if result.missing_lcsc:
            refs = ", ".join(result.missing_lcsc[:20])
            if len(result.missing_lcsc) > 20:
                refs += " ..."
            msg += "\n\n" + T(
                "其中 {missing} 个元件缺少立创编号（嘉立创元件编号列留空，需在下单前补齐）。\n位号: {refs}"
            ).format(missing=len(result.missing_lcsc), refs=refs)
        # PCB fabrication files: Gerber + Excellon drill, plus a zip for upload.
        try:
            from lcsc_export import export_gerbers
            gerber_prefix = os.path.splitext(os.path.basename(result.bom_path))[0]
            if gerber_prefix.endswith("_BOM"):
                gerber_prefix = gerber_prefix[:-4]
            gz, gdir, gfiles, gerr = export_gerbers(
                self.session, target, kicad_cli=getattr(self, "kicad_cli", ""),
                prefix=gerber_prefix,
            )
        except Exception as exc:
            gz, gdir, gfiles, gerr = "", "", [], str(exc)
        if gz:
            msg += "\n\n" + T("Gerber 与钻孔文件（{n} 个）: {path}").format(n=len(gfiles), path=gz)
        elif gerr:
            msg += "\n\n" + T("Gerber 导出失败: {err}").format(err=gerr)
        msg += "\n\n" + T(
            "BOM 与坐标文件已按嘉立创 SMT 规范生成，可直接上传下单；若 DFM 预览提示方向镜像，可在下单页面调整 X/Y 镜像。"
        )
        wx.MessageBox(msg, caption("提示"), wx.OK | wx.ICON_INFORMATION)
        self._status(T("已导出立创 SMT 生产文件（BOM + 坐标文件）"))

    def _reopen_for_language(self):
        """Rebuild the frame after a language change so every label refreshes."""
        # Invalidate pending search/preview callbacks from this frame so they
        # cannot touch controls after the window is destroyed.
        self._search_token += 1
        self._preview_token += 1
        self.selected = None
        try:
            frame = LcscSearchFrame(self.session, self.settings)
            frame.Show()
        except Exception:
            return
        self.Destroy()

    def _on_settings(self, _event):
        dlg = wx.Dialog(
            self,
            title=f"{T('KiCad 库与放置设置')} — v{PLUGIN_VERSION}",
            size=(620, 390),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        dlg.SetAffirmativeId(wx.ID_OK)
        dlg.SetEscapeId(wx.ID_CANCEL)
        panel = wx.Panel(dlg)
        sizer = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(5, 2, 8, 8)
        grid.AddGrowableCol(1)

        lib_root = wx.TextCtrl(panel, value=self.settings.get("lib_root", ""))
        nickname = wx.TextCtrl(panel, value=self.settings.get("lib_nickname", DEFAULT_LIB_NICKNAME))
        pos = self.settings.get("symbol_position", [100.0, 100.0])
        sx = wx.TextCtrl(panel, value=str(pos[0]))
        sy = wx.TextCtrl(panel, value=str(pos[1]))

        # Language choice: auto (system), Simplified Chinese, English.  The
        # selection also switches the LCSC site and price currency (CNY vs USD).
        lang_values = [LANG_AUTO, LANG_ZH, LANG_EN]
        lang_labels = [T("跟随系统（自动）"), T("简体中文"), "English"]
        lang_current = language_setting_value(self.settings.get("language"))
        lang_choice = wx.Choice(panel, choices=lang_labels)
        lang_choice.SetSelection(
            lang_values.index(lang_current) if lang_current in lang_values else 0
        )
        lang_row = wx.BoxSizer(wx.HORIZONTAL)
        lang_row.Add(lang_choice, 0, wx.ALIGN_CENTER_VERTICAL)
        lang_hint = wx.StaticText(
            panel, label=T("界面语言（搜索站点与价格币种随语言切换）")
        )
        lang_hint.SetForegroundColour(UI_MUTED)
        lang_hint.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        lang_row.Add(lang_hint, 0, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, 10)

        for label, ctrl in (
            (T("语言"), lang_row),
            (T("KiCad 库根目录"), lib_root),
            (T("库昵称 (LIB_ID 前缀)"), nickname),
            (T("原理图初始位置 X (mm)"), sx),
            (T("原理图初始位置 Y (mm)"), sy),
        ):
            grid.Add(wx.StaticText(panel, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            if isinstance(ctrl, wx.Sizer):
                grid.Add(ctrl, 1, wx.EXPAND)
            else:
                grid.Add(ctrl, 1, wx.EXPAND)
        sizer.Add(grid, 0, wx.EXPAND | wx.ALL, 12)
        tip = wx.StaticText(
            panel,
            label=T(
                "元件将保存为 <库昵称>.kicad_sym、<库昵称>.pretty/ 与 <库昵称>.3dshapes/，\n"
                "并自动加入 KiCad 全局符号/封装库表（通过 IPC API 通知当前会话）。"
            ),
        )
        sizer.Add(tip, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        version_label = wx.StaticText(
            panel, label=f"{T('LCSC / EasyEDA 元件搜索')}  v{PLUGIN_VERSION}"
        )
        version_label.SetForegroundColour(UI_MUTED)
        version_label.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        sizer.Add(version_label, 0, wx.ALL, 12)
        panel.SetSizer(sizer)

        # 标准按钮由 dlg 创建，必须挂到 dlg 自己的 sizer；
        # 挂进 panel 的 sizer 会触发 wx 4.4 的 CheckExpectedParentIs 断言，
        # 在插件的异常处理器下表现为点击「库设置」无响应/卡死。
        btns = dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        dlg_sizer = wx.BoxSizer(wx.VERTICAL)
        dlg_sizer.Add(panel, 1, wx.EXPAND)
        dlg_sizer.Add(btns, 0, wx.EXPAND | wx.ALL, 10)
        dlg.SetSizer(dlg_sizer)
        dlg.CentreOnParent()

        reopen = False
        try:
            if dlg.ShowModal() == wx.ID_OK:
                try:
                    self.settings["lib_root"] = lib_root.GetValue().strip() or self.settings["lib_root"]
                    self.settings["lib_nickname"] = nickname.GetValue().strip() or DEFAULT_LIB_NICKNAME
                    self.settings["symbol_position"] = [float(sx.GetValue()), float(sy.GetValue())]
                    sel = lang_choice.GetSelection()
                    new_lang_setting = lang_values[sel] if 0 <= sel < len(lang_values) else LANG_AUTO
                    self.settings["language"] = new_lang_setting
                    old_lang = current_language()
                    new_lang = set_language(new_lang_setting)
                    self._save_settings()
                    self._prepared.clear()
                    # The library table rows registered with KiCad point at the
                    # old paths; force re-registration under the new root.
                    try:
                        self.session.invalidate_libraries()
                    except Exception:
                        pass
                    self._status(T(
                        "库目录已更新：旧元件需重新「保存」生成到新目录，"
                        "并完全退出重启 KiCad 11 后加载新库表。"
                    ))
                    reopen = new_lang != old_lang
                except ValueError:
                    wx.MessageBox(
                        T("坐标必须是数字。"), caption("设置"), wx.OK | wx.ICON_WARNING
                    )
        finally:
            dlg.Destroy()
        if reopen:
            self._status(T("界面语言已切换，正在重新打开插件窗口 ..."))
            wx.CallAfter(self._reopen_for_language)

    def _on_close(self, event):
        self._save_settings()
        event.Skip()
