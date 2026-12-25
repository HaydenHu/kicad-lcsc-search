"""KiCad 11 IPC action plugin entry point: LCSC / EasyEDA component search."""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lcsc_i18n import (  # noqa: E402
    PLUGIN_VERSION,
    T,
    current_language,
    is_chinese,
    load_language_from_disk,
)

MB_OK_ERROR = 0x00000010          # MB_OK | MB_ICONERROR
MB_YESNO_QUESTION = 0x00000024    # MB_YESNO | MB_ICONQUESTION
IDYES = 6
TITLE = "LCSC / EasyEDA 搜索"       # translated + versioned via _title()


def _title() -> str:
    """Dialog caption / error-log title including the plugin version."""
    return f"{T('LCSC / EasyEDA 搜索')} v{PLUGIN_VERSION}"


# ----------------------------------------------------------------------
# Error reporting that works even when wxPython itself failed to install
# ----------------------------------------------------------------------

def _error_log_path() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "kicad", "11.0", "plugins", "com.lcsc.kicad.search", "error.log")


def _write_error_log(message: str) -> str:
    path = _error_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {_title()}\n{message}\n\n")
    except Exception:
        pass
    return path


def _native_message_box(message: str, flags: int = MB_OK_ERROR) -> int:
    """Last-resort Win32 dialog, usable without wxPython."""
    try:
        if sys.platform == "win32":
            import ctypes
            fn = ctypes.windll.user32.MessageBoxW
            fn.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
            fn.restype = ctypes.c_int
            return int(fn(None, message, _title(), flags))
    except Exception:
        pass
    return 0


# There must be EXACTLY ONE wx.App instance for the lifetime of the plugin
# process.  Creating a temporary wx.App without keeping a reference (or
# creating a second one) causes Windows 0xC000041D
# (STATUS_FATAL_USER_CALLBACK_EXCEPTION) crashes in wxPython 4.x.
_APP = None
_IN_ERROR_HANDLER = False


def _ensure_wx_app():
    global _APP
    if _APP is not None:
        return _APP
    import wx

    existing = wx.GetApp()
    if existing is not None:
        _APP = existing
        return _APP

    class SafeApp(wx.App):
        def OnUnhandledException(self, exc_type, exc_value, exc_traceback):
            global _IN_ERROR_HANDLER
            if _IN_ERROR_HANDLER:
                return True
            _IN_ERROR_HANDLER = True
            try:
                err = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
                _write_error_log(f"wx 回调中发生未处理异常:\n{err}")
                print(err, file=sys.stderr)
            finally:
                _IN_ERROR_HANDLER = False
            return True

    _APP = SafeApp(False)
    return _APP


def _excepthook(exc_type, exc_value, exc_traceback) -> None:
    err = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    _write_error_log(f"未处理异常:\n{err}")
    print(err, file=sys.stderr)


def _thread_excepthook(args) -> None:
    _excepthook(args.exc_type, args.exc_value, args.exc_traceback)


def _install_excepthooks() -> None:
    sys.excepthook = _excepthook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_excepthook


def _show_error(message: str) -> None:
    """Always show the real error to the user and persist it to error.log."""
    log = _write_error_log(message)
    full = f"{message}\n\n" + T("错误日志：{path}").format(path=log)
    print(full, file=sys.stderr)
    try:
        _ensure_wx_app()
        import wx
        wx.MessageBox(full, _title(), wx.OK | wx.ICON_ERROR)
        return
    except Exception:
        pass
    _native_message_box(full)


def _ask_yes_no(message: str) -> bool:
    try:
        _ensure_wx_app()
        import wx
        return wx.MessageBox(message, _title(), wx.YES_NO | wx.ICON_QUESTION) == wx.YES
    except Exception:
        return _native_message_box(message, MB_YESNO_QUESTION) == IDYES


# ----------------------------------------------------------------------
# kipy path & dependency checks
# ----------------------------------------------------------------------

def _kipy_candidates() -> list[str]:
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
            os.path.join(parent, "lib", ver, "site-packages"),
            os.path.join(parent, "Lib", "site-packages"),
        ]
    return candidates


def _kipy_bundled_dir() -> str:
    """Fallback kipy copy shipped with the plugin for KiCad installs without kipy."""
    return os.path.join(HERE, "kipy_bundled")


def _find_kicad_kipy_dirs() -> list[str]:
    """Locate KiCad-installed kipy packages, in priority order."""
    found: list[str] = []

    def add(d: str) -> None:
        if d and d not in found and os.path.isfile(os.path.join(d, "kipy", "__init__.py")):
            found.append(d)

    for d in _kipy_candidates():
        add(d)
    if found:
        return found

    # Some KiCad builds place kipy in a different subfolder.  Bound the walk
    # to the KiCad tree and skip the large data directories.
    skip = {
        "__pycache__", "share", "demos", "footprints", "symbols",
        "3dmodels", "locale", "resources", "plugins",
    }
    base = getattr(sys, "base_prefix", None) or sys.prefix
    for root in (os.path.dirname(base), base):
        if not root or not os.path.isdir(root):
            continue
        try:
            for dirpath, dirnames, _files in os.walk(root):
                if dirpath[len(root):].count(os.sep) >= 5:
                    dirnames[:] = []
                    continue
                dirnames[:] = [d for d in dirnames if d.lower() not in skip]
                add(dirpath)
        except OSError:
            continue
    return found


def _ensure_kipy_path() -> bool:
    """Make a complete KiCad 11 ``kipy`` importable; return True if found on disk.

    Priority:
      1. KiCad's own ``kipy`` (from ``sys.base_prefix`` / KiCad tree);
      2. the plugin's bundled ``kipy_bundled/kipy`` copy when the KiCad
         installation is missing kipy entirely (e.g. a custom/minimal install).

    A successful ``import kipy`` alone is NOT enough to conclude kipy is
    present: the import can fail because of a missing third-party dependency
    such as ``google.protobuf``.
    """
    try:
        import kipy  # noqa: F401
        return True
    except Exception:
        pass
    kicad_dirs = _find_kicad_kipy_dirs()
    if kicad_dirs:
        for d in reversed(kicad_dirs):
            if d not in sys.path:
                sys.path.insert(0, d)
        return True
    bundled = _kipy_bundled_dir()
    if os.path.isfile(os.path.join(bundled, "kipy", "__init__.py")):
        if bundled not in sys.path:
            sys.path.insert(0, bundled)
        return True
    return False


def _kipy_source() -> str:
    """Return where the loaded kipy came from: 'kicad', 'bundled' or ''."""
    try:
        import kipy
    except Exception:
        return ""
    path = os.path.abspath(getattr(kipy, "__file__", "") or "")
    bundled = os.path.abspath(_kipy_bundled_dir())
    if path.lower().startswith(bundled.lower() + os.sep):
        return "bundled"
    return "kicad" if path else ""


def _kipy_import_error() -> Exception | None:
    """Return the real exception raised by ``import kipy``, or None."""
    try:
        import kipy  # noqa: F401
        return None
    except Exception as exc:
        return exc


def _kipy_available() -> bool:
    return _kipy_import_error() is None


def _deps_from_kipy_error(exc: Exception) -> list[str]:
    """Infer missing pip packages from a ``import kipy`` failure."""
    name = getattr(exc, "name", "") or ""
    if not name:
        m = re.search(r"No module named '([^']+)'", str(exc))
        name = m.group(1) if m else ""
    pkgs: list[str] = []
    if name.startswith("google.protobuf") or name == "google":
        pkgs.append("protobuf")
    elif name.startswith("pynng"):
        pkgs.append("pynng")
    elif name.startswith("zstandard") or name == "zstd":
        pkgs.append("zstandard")
    return pkgs


# KiCad keeps this process alive for a long time and caches imported modules.
# Without a reload, editing a plugin .py file has no effect until KiCad itself
# is restarted.  Re-import all already-loaded plugin modules on every open so
# re-opening the plugin always picks up the latest code.  Order matters:
# lowest-level modules first, so higher ones bind to the refreshed classes.
_PLUGIN_MODULES = (
    "lcsc_i18n", "lcsc_api", "preview3d", "photo_preview", "svg_preview",
    "cursor_attach", "lcsc_converter", "lcsc_ipc", "lcsc_export", "lcsc_gui",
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
        except Exception:
            missing.append(package)
    return missing


def _sentence_join(items: list[str]) -> str:
    return ("、" if is_chinese() else ", ").join(items)


def _dependency_help(missing: list[str]) -> str:
    pip = os.path.join(sys.prefix, "Scripts", "python.exe")
    if not os.path.isfile(pip):
        pip = sys.executable
    if is_chinese():
        return (
            "缺少运行依赖：" + "、".join(missing) + "\n\n"
            "KiCad 首次启动插件时会自动安装依赖，但网络（PyPI 无法访问）可能导致失败。\n"
            "请手动安装一次，然后重新打开插件：\n\n"
            f"  1. 打开命令提示符，执行：\n"
            f"  \"{pip}\" -m pip install -i "
            "https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt\n\n"
            "requirements.txt 位于本插件目录。若已配置其他可用镜像，可去掉 -i 参数；"
            "也可按上面的提示在插件弹出窗口中点「是」自动安装。"
        )
    return (
        T("缺少运行依赖：{missing}").format(missing=", ".join(missing)) + "\n\n"
        + T("KiCad 首次启动插件时会自动安装依赖，但网络（PyPI 无法访问）可能导致失败。") + "\n"
        + T("请手动安装一次，然后重新打开插件：") + "\n\n"
        + "  1. " + T("打开命令提示符，执行：") + "\n"
        + f"  \"{pip}\" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt\n\n"
        + T("requirements.txt 位于本插件目录。若已配置其他可用镜像，可去掉 -i 参数；"
            "也可按上面的提示在插件弹出窗口中点「是」自动安装。")
    )


def _auto_install_dependencies(missing: list[str]) -> tuple[bool, str]:
    """Retry pip install with the mirrors pinned in requirements.txt."""
    req = os.path.join(HERE, "requirements.txt")
    if not os.path.isfile(req):
        return False, T("未找到 requirements.txt")
    prompt = (
        T("缺少运行依赖：{missing}").format(missing=_sentence_join(missing)) + "\n\n"
        + T("KiCad 自动安装依赖时可能因网络问题失败。") + "\n"
        + T("是否现在通过国内镜像（清华 / 阿里）自动安装？") + "\n"
        + T("wxPython 体积较大，通常需要 1–3 分钟。")
    )
    if not _ask_yes_no(prompt):
        return False, T("用户取消自动安装")
    cmd = [sys.executable, "-m", "pip", "install", "-r", req, "--disable-pip-version-check"]
    try:
        kwargs: dict = {"capture_output": True, "text": True, "timeout": 600}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(cmd, **kwargs)
        output = ((proc.stdout or "") + "\n" + (proc.stderr or ""))[-4000:]
        if proc.returncode == 0 and not _missing_dependencies():
            return True, ""
        return False, output
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _main() -> int:
    load_language_from_disk()
    _install_excepthooks()
    # kipy must be importable before hot-reload imports lcsc_ipc, whose module
    # top level does `from kipy import KiCad`.
    found_kipy = _ensure_kipy_path()
    missing = _missing_dependencies()
    kipy_err = _kipy_import_error()
    if kipy_err is not None:
        # A missing protobuf/pynng/zstandard in the plugin venv makes
        # `import kipy` fail even though KiCad's own kipy is right there.
        for pkg in _deps_from_kipy_error(kipy_err):
            if pkg not in missing:
                missing.append(pkg)
        installed, detail = _auto_install_dependencies(missing)
        if installed:
            found_kipy = _ensure_kipy_path()
            kipy_err = _kipy_import_error()
            missing = _missing_dependencies()
        if kipy_err is not None:
            if not found_kipy:
                msg = (
                    T("找不到 KiCad 11 的 kipy 模块，插件内置的 kipy 兜底副本也不存在。") + "\n\n"
                    + T("请确认安装包完整（kipy_bundled 目录应随插件一起安装），或修复 KiCad 11 安装后重启。")
                    + "\n\n"
                    + f"{T('当前 Python')}: {sys.executable}\n"
                    f"{T('KiCad 目录')}: {getattr(sys, 'base_prefix', sys.prefix)}\n"
                    f"{T('插件目录')}: {HERE}"
                )
            else:
                hint = (
                    T("检测到 PyPI 的 kicad-python 0.9.3 坏版，请在插件 Python 环境执行 pip uninstall kicad-python 后重启 KiCad。\n\n")
                    if "PageSettings" in str(kipy_err) else
                    T("通常是插件 venv 缺少 IPC 依赖（protobuf / pynng / zstandard）或版本不兼容。\n\n")
                )
                msg = (
                    T("已找到 KiCad 自带的 kipy，但导入失败：") + "\n\n"
                    f"{type(kipy_err).__name__}: {kipy_err}\n\n"
                    + hint
                    + _dependency_help(missing)
                    + f"\n\n{T('自动安装未成功：')}\n{detail}"
                )
            _show_error(msg)
            return 1

    _reload_plugin_modules()
    # Reloading lcsc_i18n resets the language; restore the saved preference.
    load_language_from_disk()
    if missing:
        installed, detail = _auto_install_dependencies(missing)
        if not installed:
            _show_error(_dependency_help(missing) + f"\n\n{T('自动安装未成功：')}\n{detail}")
            return 1

    import wx

    try:
        from kipy_bootstrap import ensure as _ensure_kipy11
        kipy_msg = _ensure_kipy11()
    except Exception as exc:
        kipy_msg = T("kipy 环境检查失败：{exc}").format(exc=exc)
    if kipy_msg:
        _show_error(kipy_msg)
        return 1

    app = _ensure_wx_app()

    from lcsc_ipc import KiCad11Session

    try:
        session = KiCad11Session()
    except Exception as exc:
        _show_error(
            T("无法连接 KiCad 11 IPC API。") + "\n\n"
            + T("请确认：") + "\n"
            + T("  1. KiCad 11 已打开原理图或 PCB 编辑器；") + "\n"
            + T("  2. 偏好设置 → 插件 → 已勾选“启用 KiCad API”；") + "\n"
            + T("  3. 如打开了多个 KiCad 实例，请只保留一个。")
            + "\n\n"
            + T("详细错误: {err}").format(err=exc)
        )
        return 1

    if not session.open_contexts:
        wx.MessageBox(
            T("当前没有打开原理图或 PCB 编辑器。\n"
              "仍可搜索、预览并保存元件库，但放置按钮需要打开对应编辑器。"),
            _title(),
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
    if app is not None and not app.IsMainLoopRunning():
        app.MainLoop()
    return 0


def main() -> int:
    try:
        return _main()
    except Exception:
        _show_error(
            T("{title} 插件启动失败:\n\n{detail}").format(title=_title(), detail=traceback.format_exc())
        )
        return 1


def diagnose() -> int:
    """Print environment diagnostics (``python lcsc_action.py --diagnose``)."""
    load_language_from_disk()
    print(f"Plugin:       v{PLUGIN_VERSION} ({T('LCSC / EasyEDA 搜索')})")
    print(f"Language:     {current_language()} (setting: {load_language_from_disk()})")
    print(f"Python:       {sys.executable}")
    print(f"base_prefix:  {getattr(sys, 'base_prefix', sys.prefix)}")
    print(f"error log:    {_error_log_path()}")
    found = _ensure_kipy_path()
    err = _kipy_import_error()
    print(f"kipy dir:     {found}")
    print(f"kipy source:  {_kipy_source() or 'none'}")
    print(f"kipy import:  {'OK' if err is None else f'{type(err).__name__}: {err}'}")
    print(f"missing deps: {', '.join(_missing_dependencies()) or 'none'}")
    if err is not None:
        print(f"inferred:     {', '.join(_deps_from_kipy_error(err)) or 'unknown'}")
    for mod in ("wx", "easyeda2kicad", "google.protobuf", "pynng", "zstandard", "kipy"):
        try:
            m = __import__(mod)
            print(f"  OK   {mod}: {getattr(m, '__version__', '')} {getattr(m, '__file__', '')}")
        except Exception as exc:
            print(f"  FAIL {mod}: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    if "--diagnose" in sys.argv:
        sys.exit(diagnose())
    sys.exit(main())
