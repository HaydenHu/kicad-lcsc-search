"""KiCad 11 IPC action plugin entry point: LCSC / EasyEDA component search."""

from __future__ import annotations

import importlib
import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from kipy_bootstrap import ensure as _ensure_kipy11

# KiCad keeps this process alive for a long time and caches imported modules.
# Without a reload, editing a plugin .py file has no effect until KiCad itself
# is restarted.  Re-import all already-loaded plugin modules on every open so
# re-opening the plugin always picks up the latest code.  Order matters:
# lowest-level modules first, so higher ones bind to the refreshed classes.
_PLUGIN_MODULES = (
    "lcsc_api", "preview3d", "photo_preview", "svg_preview",
    "cursor_attach", "lcsc_converter", "lcsc_ipc", "lcsc_gui",
)


def _reload_plugin_modules() -> None:
    for name in _PLUGIN_MODULES:
        if name not in sys.modules:
            continue  # not loaded yet; the later import will load fresh code
        try:
            importlib.reload(sys.modules[name])
        except Exception:
            # A failed reload must never block the plugin from opening.
            continue


def main() -> int:
    _reload_plugin_modules()
    try:
        import wx

        kipy_msg = _ensure_kipy11()
        if kipy_msg:
            wx.MessageBox(kipy_msg, "LCSC / EasyEDA 搜索", wx.OK | wx.ICON_WARNING)
            return 1

        if not wx.GetApp():
            app = wx.App(False)
        else:
            app = None

        from lcsc_ipc import KiCad11Session

        try:
            session = KiCad11Session()
        except Exception as exc:
            msg = (
                "无法连接 KiCad 11 IPC API。\n\n"
                "请确认：\n"
                "  1. KiCad 11 已打开原理图或 PCB 编辑器；\n"
                "  2. 偏好设置 → 插件 → 已勾选“启用 KiCad API”；\n"
                "  3. 如打开了多个 KiCad 实例，请只保留一个。\n\n"
                f"详细错误: {exc}"
            )
            print(msg, file=sys.stderr)
            if not wx.GetApp():
                wx.App(False)
            wx.MessageBox(msg, "LCSC / EasyEDA 搜索", wx.OK | wx.ICON_ERROR)
            return 1

        if not session.open_contexts:
            wx.MessageBox(
                "当前没有打开原理图或 PCB 编辑器。\n"
                "仍可搜索、预览并保存元件库，但放置按钮需要打开对应编辑器。",
                "LCSC / EasyEDA 搜索",
                wx.OK | wx.ICON_INFORMATION,
            )

        settings: dict = {}
        try:
            path = os.path.join(session.plugin_settings_path or HERE, "settings.json")
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    settings = loaded
        except Exception:
            settings = {}

        from lcsc_gui import LcscSearchFrame

        frame = LcscSearchFrame(session, settings)
        frame.Show()
        if app is not None:
            app.MainLoop()
        return 0
    except Exception:
        err = "LCSC / EasyEDA 插件启动失败:\n\n" + traceback.format_exc()
        print(err, file=sys.stderr)
        try:
            import wx

            if not wx.GetApp():
                wx.App(False)
            wx.MessageBox(err, "LCSC / EasyEDA 搜索", wx.OK | wx.ICON_ERROR)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
