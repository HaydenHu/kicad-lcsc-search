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


def _ensure_kipy_path() -> None:
    """Make KiCad 11's bundled ``kipy`` importable from any Python environment.

    KiCad ships ``kipy`` in its own interpreter (``bin/kipy``).  Plugin venvs
    normally inherit it via ``include-system-site-packages``, but a PCM reinstall
    or hand-built venv can drop that flag, leaving ``from kipy import KiCad``
    failing with ``No module named 'kipy'``.  Locate kipy from ``sys.base_prefix``
    and prepend its parent to sys.path.  No-op when kipy already imports.
    """
    try:
        import kipy  # noqa: F401
        return
    except ImportError:
        pass
    base = getattr(sys, "base_prefix", None) or sys.prefix
    ver = "python%d.%d" % (sys.version_info.major, sys.version_info.minor)
    candidates = [
        base,
        os.path.join(base, "Lib", "site-packages"),
        os.path.join(base, "lib", ver, "site-packages"),
        os.path.join(base, "lib", ver, "dist-packages"),
        os.path.join(base, "lib", "site-packages"),
    ]
    parent = os.path.dirname(base)
    if parent and parent != base:
        candidates += [
            os.path.join(parent, "bin"),
            os.path.join(parent, "bin", "Lib", "site-packages"),
        ]
    for d in candidates:
        if d and d not in sys.path and os.path.isdir(os.path.join(d, "kipy")):
            sys.path.insert(0, d)
            return


def _kipy_available() -> bool:
    try:
        import kipy  # noqa: F401
        return True
    except ImportError:
        return False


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


def _missing_dependencies() -> list[str]:
    """Return third-party packages that KiCad failed to install on first run."""
    checks = (
        ("wx", "wxPython"),
        ("easyeda2kicad", "easyeda2kicad"),
        ("google.protobuf", "protobuf"),
        ("pynng", "pynng"),
        ("zstandard", "zstandard"),
    )
    missing: list[str] = []
    for module, package in checks:
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    return missing


def _dependency_help(missing: list[str]) -> str:
    pip = os.path.join(sys.prefix, "Scripts", "python.exe")
    if not os.path.isfile(pip):
        pip = "python"
    return (
        "缺少运行依赖：" + "、".join(missing) + "\n\n"
        "KiCad 首次启动插件时会自动安装依赖，但网络（PyPI 无法访问）可能导致失败。\n"
        "请手动安装一次，然后重新打开插件：\n\n"
        f"  1. 打开 KiCad 的 Python 命令提示符；\n"
        f"  2. 执行： \"{pip}\" -m pip install -i "
        "https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt\n\n"
        "requirements.txt 位于本插件目录。若已配置其他可用镜像，可去掉 -i 参数。"
    )


def main() -> int:
    # kipy must be importable before hot-reload imports lcsc_ipc, whose module
    # top level does `from kipy import KiCad`.
    _ensure_kipy_path()
    if not _kipy_available():
        style = wx.OK | wx.ICON_ERROR if "wx" in sys.modules else 0x00000010
        msg = (
            "找不到 KiCad 自带的 kipy 模块。\n\n"
            "本插件依赖 KiCad 11 自带的 kipy（请勿用 PyPI 的 kicad-python 替代）。\n"
            "请确认正在运行 KiCad 11，且安装目录下 bin\\kipy 存在，然后完全退出 KiCad 重启。\n\n"
            f"当前 Python：{sys.executable}\n"
            f"KiCad 目录：{getattr(sys, 'base_prefix', sys.prefix)}"
        )
        print(msg, file=sys.stderr)
        try:
            import wx as _wx
            if not _wx.GetApp():
                _wx.App(False)
            _wx.MessageBox(msg, "LCSC / EasyEDA 搜索", style)
        except Exception:
            pass
        return 1
    _reload_plugin_modules()
    missing = _missing_dependencies()
    if missing:
        msg = _dependency_help(missing)
        print(msg, file=sys.stderr)
        try:
            import wx

            if not wx.GetApp():
                wx.App(False)
            wx.MessageBox(msg, "LCSC / EasyEDA 搜索", wx.OK | wx.ICON_ERROR)
        except Exception:
            pass
        return 1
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
