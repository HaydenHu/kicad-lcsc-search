"""Language, region and version helpers for the LCSC / EasyEDA KiCad plugin.

The active UI language decides two things:

* all user-facing text (Simplified Chinese or English);
* the search region: Chinese uses the 立创商城 China site with CNY (¥)
  prices, every other language uses the English/overseas site with USD ($)
  prices.

The language is taken from ``settings.json`` (``"auto"``, ``"zh_CN"`` or
``"en"``).  ``"auto"`` follows the operating-system UI language.
"""

from __future__ import annotations

import json
import locale
import os
import sys

PLUGIN_VERSION = "1.7.2"

LANG_AUTO = "auto"
LANG_ZH = "zh_CN"
LANG_EN = "en"

_current = ""


def detect_system_language() -> str:
    """Return ``zh_CN`` when the OS/UI language is Chinese, else ``en``."""
    if sys.platform == "win32":
        try:
            import ctypes

            langid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            primary = langid & 0x3FF
            if primary == 0x04:  # LANG_CHINESE
                return LANG_ZH
            if primary:
                return LANG_EN
        except Exception:
            pass
    for name in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        value = os.environ.get(name, "")
        if value:
            low = value.lower()
            if low.startswith("zh"):
                return LANG_ZH
            if low[:2] in ("en", "de", "fr", "es", "it", "ja", "ko", "ru", "pt"):
                return LANG_EN
    try:
        loc = locale.getlocale()[0] or ""
    except Exception:
        loc = ""
    if not loc:
        try:
            loc = locale.getdefaultlocale()[0] or ""  # type: ignore[attr-defined]
        except Exception:
            loc = ""
    return LANG_ZH if loc.lower().startswith("zh") else LANG_EN


def resolve_language(setting: str | None) -> str:
    """Resolve a stored language setting (``auto`` follows the system)."""
    if setting:
        value = str(setting).strip().lower().replace("-", "_")
        if value.startswith("zh"):
            return LANG_ZH
        if value.startswith("en"):
            return LANG_EN
    return detect_system_language()


def set_language(setting: str | None) -> str:
    """Apply a language setting and return the resolved language code."""
    global _current
    _current = resolve_language(setting)
    return _current


def current_language() -> str:
    global _current
    if not _current:
        _current = detect_system_language()
    return _current


def is_chinese() -> bool:
    return current_language() == LANG_ZH


def language_setting_value(value: str | None) -> str:
    """Normalise a stored setting to ``auto`` / ``zh_CN`` / ``en``."""
    if not value:
        return LANG_AUTO
    low = str(value).strip().lower().replace("-", "_")
    if low.startswith("zh"):
        return LANG_ZH
    if low.startswith("en"):
        return LANG_EN
    return LANG_AUTO


def settings_candidates() -> list[str]:
    """Likely locations of the plugin's settings.json (most specific first)."""
    paths: list[str] = []
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        kicad_roots = [
            os.path.join(appdata, "kicad", "11.0"),
            os.path.join(appdata, "kicad", "11.0", "3rdparty"),
        ]
    elif sys.platform == "darwin":
        kicad_roots = [os.path.join(home, "Library", "Application Support", "kicad", "11.0")]
    else:
        kicad_roots = [
            os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "kicad", "11.0")
        ]
    for root in kicad_roots:
        paths.append(os.path.join(root, "plugins", "com.lcsc.kicad.search", "settings.json"))
        paths.append(os.path.join(root, "3rdparty", "plugins", "com.lcsc.kicad.search", "settings.json"))
    paths.append(os.path.join(home, "Documents", "KiCad", "11.0", "com.lcsc.kicad.search", "settings.json"))
    seen: list[str] = []
    for p in paths:
        if p not in seen:
            seen.append(p)
    return seen


def load_language_from_disk() -> str:
    """Best-effort early load of the saved language (used before IPC connects)."""
    for path in settings_candidates():
        try:
            if not os.path.isfile(path):
                continue
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get("language"):
                return set_language(data.get("language"))
        except Exception:
            continue
    return set_language(LANG_AUTO)


# ----------------------------------------------------------------------
# Translations (keyed by the Simplified Chinese source text)
# ----------------------------------------------------------------------

_EN: dict[str, str] = {
    # Window / header / search row
    "立创 / 立创EDA 元件搜索": "LCSC / EasyEDA Component Search",
    "立创元件搜索": "LCSC / EasyEDA Search",
    "  基于 KiCad 11 IPC API · 搜索 / 预览 / 放置 / 保存库": "  KiCad 11 IPC API · Search / Preview / Place / Save to library",
    "  KiCad 11 · v{version}  ": "  KiCad 11 · v{version}  ",
    "立创商城 (LCSC)": "LCSC (English site · USD)",
    "立创EDA 器件库": "EasyEDA Library",
    "输入 C 编号 / 型号 / 关键字，例如 C25804、STM32F103C8T6、10k 0603": "Enter LCSC # / part number / keyword, e.g. C25804, STM32F103C8T6, 10k 0603",
    "搜索": "Search",
    "选择页码": "Select page",
    "共 {total} 条": "{total} results",
    "最近搜索过的关键字": "Recent searches",
    "暂无搜索历史": "No search history",
    "清除搜索历史": "Clear search history",
    "搜索历史已清除": "Search history cleared",
    "上一页": "Prev",
    "下一页": "Next",
    "第 {page} 页": "Page {page}",
    "库设置": "Settings",
    # Panels / previews
    "  搜索结果（拖拽分隔条调整大小，列宽自适应）": "  Search Results (drag splitters to resize; columns auto-fit)",
    "元件信息": "Component Info",
    "就绪。选中元件后自动预览并预生成库；点击放置即吸附到鼠标指针。": "Ready. Select a part to preview and pre-build libraries; click Place to attach it to the cursor.",
    "实物照片": "Product Photo",
    "3D 预览": "3D Preview",
    "符号预览": "Symbol",
    "封装预览": "Footprint",
    "双击放大到整个预览区，再次双击还原": "Double-click to maximize; double-click again to restore",
    "暂无 3D 模型": "No 3D model",
    "价格阶梯": "Price tiers",
    "价格阶梯 - {name}": "Price tiers - {name}",
    "梯度": "Qty",
    "售价": "Unit price",
    "折合1圆盘": "Per reel",
    "暂无阶梯价格": "No price tiers available",
    "阶梯数量": "Tier quantity",
    "首档价": "First tier",
    "自定义阶梯数量...": "Custom quantity...",
    "自定义阶梯数量": "Custom tier quantity",
    "输入要显示的价格数量（按该数量匹配阶梯价）": "Enter the quantity to price at (matches the tier covering it)",
    "数量": "Quantity",
    "价格已按 {qty}+ 阶梯显示": "Price shown at {qty}+",
    "价格已按首档显示": "Price shown at the first tier",
    "查看所选元件阶梯价": "View selected part's price tiers",
    "正在加载 3D 模型 ...": "Loading 3D model ...",
    "3D 模型加载失败": "3D model failed to load",
    "该元件暂无实物照片": "No product photo available",
    # Buttons
    "放置到原理图": "Place in Schematic",
    "放置到 PCB": "Place in PCB",
    "保存符号库": "Save Symbol",
    "保存封装库": "Save Footprint",
    "保存符号+封装+3D": "Save Symbol+Footprint+3D",
    "打开立创页面": "Open LCSC Page",
    "数据手册": "Datasheet",
    # Column headers
    "实物图": "Photo",
    "C 编号": "LCSC #",
    "型号": "Part",
    "品牌": "Brand",
    "封装": "Package",
    "库存": "Stock",
    "价格": "Price",
    "类别": "Type",
    # Component info
    "立创商城": "LCSC",
    "立创EDA 库": "EasyEDA Library",
    "C 编号: {lcsc}    来源: {source}": "LCSC #: {lcsc}    Source: {source}",
    "型号: {model}    品牌: {brand}": "Part: {model}    Brand: {brand}",
    "封装: {package}    库存: {stock}    价格: {price}": "Package: {package}    Stock: {stock}    Price: {price}",
    "数据手册: {url}  （点击“数据手册”按钮打开）": "Datasheet: {url}  (click the Datasheet button to open)",
    # Tooltips / status
    "已吸附到鼠标指针：在 KiCad 中移动并单击放下（R 旋转，Esc 取消）": "Attached to the cursor: move in KiCad and click to drop (R rotates, Esc cancels)",
    "打开所选元件的数据手册（PDF）；无直链时从立创商城商品页查找": "Open the datasheet (PDF) of the selected part(s); falls back to the product page if no direct link",
    "通过 IPC 放置符号并吸附到鼠标，移动后在原理图单击放下（R 旋转，Esc 取消）": "Place the symbol via IPC and attach it to the cursor; move and click in the schematic to drop (R rotates, Esc cancels)",
    "请先在 KiCad 中打开原理图编辑器": "Open a schematic editor in KiCad first",
    "通过 IPC 放置封装并吸附到鼠标，移动后在 PCB 单击放下（R 旋转，Esc 取消）": "Place the footprint via IPC and attach it to the cursor; move and click in the PCB to drop (R rotates, Esc cancels)",
    "请先在 KiCad 中打开 PCB 编辑器": "Open a PCB editor in KiCad first",
    "库已就绪：点击「放置」后元件吸附到鼠标指针，在 KiCad 中单击放下。": "Library ready: click Place to attach the part to the cursor, then click in KiCad to drop it.",
    "请输入搜索关键字或立创 C 编号。": "Enter a search keyword or LCSC part number.",
    "提示": "Notice",
    "正在搜索 {kw} ...": "Searching for {kw} ...",
    "第 {page} 页 / 共 {total} 条": "Page {page} / {total} results",
    "搜索失败: {err}": "Search failed: {err}",
    "未找到匹配元件。可尝试立创 C 编号或切换搜索源。": "No matching parts found. Try an LCSC part number or switch the search source.",
    "找到 {total} 条结果。选中一行即可同时查看四项预览。": "Found {total} result(s). Select a row to view all four previews.",
    "{name}已按{order}排列。": "{name} sorted {order}.",
    "升序": "ascending",
    "降序": "descending",
    "正在加载预览与库条目 ...": "Loading previews and library entries ...",
    "预览加载提示: {err}": "Preview note: {err}",
    "未获取到官方 SVG 预览；可点击“保存”后由 KiCad 生成库文件。": "No official SVG preview available; click Save and let KiCad generate the library files.",
    "该元件暂无 3D 模型": "No 3D model available for this part",
    "3D 模型加载失败: {err}": "3D model failed to load: {err}",
    # Batch actions
    "{n} 个元件": "{n} parts",
    "正在处理 {label} ...": "Processing {label} ...",
    "已处理 {n} 个元件": "Processed {n} parts",
    "操作失败: {detail}": "Operation failed: {detail}",
    "操作失败": "Operation Failed",
    "请查看 KiCad 消息面板或确认 API 已启用。": "Check the KiCad message panel or make sure the API is enabled.",
    "正在准备 {n} 个元件并放置 ...": "Preparing and placing {n} parts ...",
    "正在准备 {key} 并吸附到鼠标 ...": "Preparing {key} and attaching it to the cursor ...",
    "元件库准备失败，请查看 KiCad 消息面板": "Failed to prepare component libraries; check the KiCad message panel",
    "符号转换失败": "Symbol conversion failed",
    "封装转换失败": "Footprint conversion failed",
    "符号 {lib_id}：{hint}": "Symbol {lib_id}: {hint}",
    "已放置到原理图: {lib_id} (位置 {x}, {y} mm)": "Placed in schematic: {lib_id} (position {x}, {y} mm)",
    "封装 {lib_id}：{hint}": "Footprint {lib_id}: {hint}",
    "已放置到 PCB: {lib_id}": "Placed in PCB: {lib_id}",
    "{key} 元件库准备失败": "{key}: failed to prepare component libraries",
    "{key} 符号转换失败": "{key}: symbol conversion failed",
    "{key} 封装转换失败": "{key}: footprint conversion failed",
    "已批量放置 {n} 个元件到{where}: {list}": "Placed {n} parts in {where}: {list}",
    "原理图": "schematic",
    "PCB": "PCB",
    "放置失败: {detail}": "Placement failed: {detail}",
    "放置失败": "Placement Failed",
    "请确认 KiCad API 已启用，且当前没有正在进行的交互放置（按 Esc 取消）。": "Make sure the KiCad API is enabled and no interactive placement is already in progress (press Esc to cancel).",
    "若提示找不到 LCSC_KICAD 库中的符号/封装，请完全退出并重启 KiCad 11：首次安装本插件或更新库表后，KiCad 需要重启才会加载新的全局库表。": "If KiCad reports that a symbol/footprint in the LCSC_KICAD library was not found, fully exit and restart KiCad 11: after installing this plugin or updating library tables, KiCad must restart to load the new global library tables.",
    "若在刚修改「KiCad 库根目录」或库昵称后出现此错误，元件需重新生成：在插件中对该元件点一次「保存」或重新放置，让其写入新库目录，再完全退出并重启 KiCad 11 加载新的全局库表。": "If this error appears right after changing the 'KiCad library root folder' or library nickname, the part must be regenerated: click Save once for that part in the plugin (or place it again) so it is written into the new library folder, then fully exit and restart KiCad 11 to load the new global library table.",
    "库目录已更新：旧元件需重新「保存」生成到新目录，并完全退出重启 KiCad 11 后加载新库表。": "Library folder updated: existing parts must be saved again to regenerate them in the new folder, and KiCad 11 must be fully restarted to load the new library table.",
    "已保存到 KiCad 库": "Saved to KiCad libraries",
    "所选元件没有可用的商城页面链接。": "No shop page link is available for the selected part(s).",
    "正在获取数据手册链接 ...": "Resolving datasheet links ...",
    "未找到直接数据手册链接，已打开立创商城商品页，请在页面内点击“数据手册”。": "No direct datasheet link found; opened the product page — click Datasheet there.",
    "所选元件没有可用的数据手册链接。": "No datasheet link is available for the selected part(s).",
    "已打开 {n} 个数据手册。": "Opened {n} datasheet(s).",
    "另有 {n} 个元件未找到直链。": " {n} part(s) had no direct link.",
    # Settings dialog
    "KiCad 库与放置设置": "KiCad Library & Placement Settings",
    "界面语言（搜索站点与价格币种随语言切换）": "Language (site & price currency follow it)",
    "语言": "Language",
    "跟随系统（自动）": "Follow system (auto)",
    "简体中文": "Simplified Chinese",
    "English": "English",
    "KiCad 库根目录": "KiCad library root folder",
    "库昵称 (LIB_ID 前缀)": "Library nickname (LIB_ID prefix)",
    "原理图初始位置 X (mm)": "Schematic start X (mm)",
    "原理图初始位置 Y (mm)": "Schematic start Y (mm)",
    "元件将保存为 <库昵称>.kicad_sym、<库昵称>.pretty/ 与 <库昵称>.3dshapes/，\n并自动加入 KiCad 全局符号/封装库表（通过 IPC API 通知当前会话）。": "Parts are saved as <nickname>.kicad_sym, <nickname>.pretty/ and <nickname>.3dshapes/,\nand registered in KiCad's global symbol/footprint library tables (via the IPC API).",
    "坐标必须是数字。": "Coordinates must be numbers.",
    "设置": "Settings",
    "LCSC / EasyEDA 元件搜索": "LCSC / EasyEDA Search",
    "界面语言已切换，正在重新打开插件窗口 ...": "Language changed; reopening the plugin window ...",
    # Entry point / startup dialogs
    "LCSC / EasyEDA 搜索": "LCSC / EasyEDA Search",
    "错误日志：{path}": "Error log: {path}",
    "缺少运行依赖：{missing}": "Missing runtime dependencies: {missing}",
    "KiCad 自动安装依赖时可能因网络问题失败。": "KiCad's automatic dependency installation may fail because of network problems.",
    "是否现在通过国内镜像（清华 / 阿里）自动安装？": "Install now automatically through Chinese mirrors (Tsinghua / Aliyun)?",
    "wxPython 体积较大，通常需要 1–3 分钟。": "wxPython is large and usually takes 1–3 minutes.",
    "用户取消自动安装": "Cancelled by user",
    "未找到 requirements.txt": "requirements.txt not found",
    "KiCad 首次启动插件时会自动安装依赖，但网络（PyPI 无法访问）可能导致失败。": "KiCad installs dependencies automatically on first launch, but network problems (PyPI unreachable) can make it fail.",
    "请手动安装一次，然后重新打开插件：": "Install once manually, then reopen the plugin:",
    "打开命令提示符，执行：": "Open a command prompt and run:",
    "requirements.txt 位于本插件目录。若已配置其他可用镜像，可去掉 -i 参数；也可按上面的提示在插件弹出窗口中点「是」自动安装。": "requirements.txt is in this plugin's folder. Remove -i if you have another working mirror configured; you can also click Yes in the plugin prompt to install automatically.",
    "找不到 KiCad 11 的 kipy 模块，插件内置的 kipy 兜底副本也不存在。": "The kipy module of KiCad 11 was not found, and the plugin's bundled kipy fallback copy is missing too.",
    "请确认安装包完整（kipy_bundled 目录应随插件一起安装），或修复 KiCad 11 安装后重启。": "Make sure the package is complete (the kipy_bundled folder must be installed with the plugin), or repair the KiCad 11 installation and restart.",
    "当前 Python": "Current Python",
    "KiCad 目录": "KiCad folder",
    "插件目录": "Plugin folder",
    "检测到 PyPI 的 kicad-python 0.9.3 坏版，请在插件 Python 环境执行 pip uninstall kicad-python 后重启 KiCad。\n\n": "A broken build of PyPI's kicad-python 0.9.3 was detected. Run `pip uninstall kicad-python` in the plugin's Python environment, then restart KiCad.\n\n",
    "通常是插件 venv 缺少 IPC 依赖（protobuf / pynng / zstandard）或版本不兼容。\n\n": "Usually the plugin venv is missing IPC dependencies (protobuf / pynng / zstandard) or has an incompatible version.\n\n",
    "已找到 KiCad 自带的 kipy，但导入失败：": "KiCad's bundled kipy was found, but importing it failed:",
    "自动安装未成功：": "Automatic installation did not succeed:",
    "kipy 环境检查失败：{exc}": "kipy environment check failed: {exc}",
    "无法连接 KiCad 11 IPC API。": "Cannot connect to the KiCad 11 IPC API.",
    "请确认：": "Please check:",
    "  1. KiCad 11 已打开原理图或 PCB 编辑器；": "  1. KiCad 11 has a schematic or PCB editor open;",
    "  2. 偏好设置 → 插件 → 已勾选“启用 KiCad API”；": "  2. Preferences → Plugins → \"Enable KiCad API\" is checked;",
    "  3. 如打开了多个 KiCad 实例，请只保留一个。": "  3. If multiple KiCad instances are open, keep only one.",
    "详细错误: {err}": "Details: {err}",
    "当前没有打开原理图或 PCB 编辑器。\n仍可搜索、预览并保存元件库，但放置按钮需要打开对应编辑器。": "No schematic or PCB editor is currently open.\nYou can still search, preview and save libraries, but placing requires the matching editor to be open.",
    "{title} 插件启动失败:\n\n{detail}": "{title} failed to start:\n\n{detail}",
    # API error messages
    "请求失败 ({host}): {err}": "Request failed ({host}): {err}",
    "立创商城中文站搜索页不可用": "The LCSC China search page is unavailable",
    "立创商城中文站搜索数据解析失败": "Failed to parse the LCSC China search data",
    "立创商城搜索失败（所有节点均不可用）: {err}": "LCSC search failed (all hosts unavailable): {err}",
    "立创 EDA 库搜索失败: {err}": "EasyEDA library search failed: {err}",
    "无法获取 {key} 的立创 EDA 元件数据: {err}": "Cannot fetch EasyEDA CAD data for {key}: {err}",
    "空响应": "empty response",
    # JLC / LCSC SMT production file export
    "导出生产文件": "Export Production Files",
    "找不到当前工程目录，无法确定默认导出位置。请先保存工程后再导出。": "Cannot find the project directory for the default export location. Please save the project before exporting.",
    "导出立创 SMT 生产文件（BOM + 坐标文件）": "Export JLC SMT production files (BOM + CPL)",
    "选择生产文件输出目录": "Choose output folder for production files",
    "当前 PCB 没有可导出的元件。": "No footprints found on the current PCB.",
    "导出失败: {err}": "Export failed: {err}",
    "Gerber 与钻孔文件（{n} 个）: {path}": "Gerber & drill files ({n}): {path}",
    "Gerber 导出失败: {err}": "Gerber export failed: {err}",
    "立创 SMT 生产文件": "JLC SMT Production Files",
    "已导出立创 SMT 生产文件:\n{files}\n\n元件: {n} 个（BOM {bom} 行，跳过 {skip} 个不贴装）": "Exported JLC SMT production files:\n{files}\n\nFootprints: {n} (BOM rows: {bom}, skipped: {skip})",
    "其中 {missing} 个元件缺少立创编号（嘉立创元件编号列留空，需在下单前补齐）。\n位号: {refs}": "{missing} footprint(s) have no LCSC number (the part-number column is blank; fill them in before ordering).\nReferences: {refs}",
    "BOM 与坐标文件已按嘉立创 SMT 规范生成，可直接上传下单；若 DFM 预览提示方向镜像，可在下单页面调整 X/Y 镜像。": "BOM and CPL follow the JLC SMT specification and can be uploaded directly; if the DFM preview shows mirrored placement, adjust the X/Y mirror in the order page.",
}


def T(text: str, **kwargs) -> str:
    """Translate *text* (Simplified Chinese source) to the active language."""
    if is_chinese():
        result = text
    else:
        result = _EN.get(text, text)
    if kwargs:
        try:
            result = result.format(**kwargs)
        except Exception:
            pass
    return result


def caption(key: str) -> str:
    """Dialog caption with the plugin version appended."""
    return f"{T(key)} — v{PLUGIN_VERSION}"
