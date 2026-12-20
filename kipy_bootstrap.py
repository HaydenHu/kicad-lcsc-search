"""Ensure the complete KiCad 11 ``kipy`` client is used by this plugin.

PyPI ``kicad-python==0.9.3`` ships ``schematic.py`` importing ``PageSettings``
while its own ``common_types.py`` / protobuf descriptors do not define it.
This makes ``place_symbol_from_library`` raise::

    ImportError: cannot import name 'PageSettings' from 'kipy.common_types'

The plugin therefore bundles a complete KiCad 11 kipy client in
``kipy_vendor/kipy`` and makes sure it wins over the broken wheel.
"""

from __future__ import annotations

import os
import shutil
import sys


def _has_page_settings(path: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return "class PageSettings" in fh.read()
    except OSError:
        return False


def ensure() -> str | None:
    """Call before importing ``kipy`` or ``lcsc_ipc``.

    Returns a user-facing message if the running Python process already loaded
    the broken 0.9.3 kipy (in which case a KiCad restart is required).
    """
    vendor = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kipy_vendor")
    vendor_kipy = os.path.join(vendor, "kipy")
    has_vendor = os.path.isdir(vendor_kipy)
    if has_vendor and vendor not in sys.path:
        sys.path.insert(0, vendor)

    broken_loaded = False
    ct = sys.modules.get("kipy.common_types")
    if ct is not None and not hasattr(ct, "PageSettings"):
        broken_loaded = True
    pb = sys.modules.get("kipy.proto.common.types.base_types_pb2")
    if pb is not None and not hasattr(pb, "PageSettings"):
        broken_loaded = True

    # PCM packages have no vendor copy: they rely on KiCad 11's own complete
    # kipy client (visible through the plugin venv's system site-packages).
    # Only the local install carries a vendor copy that can self-heal a broken
    # 0.9.3 wheel restored by pip.
    if has_vendor:
        try:
            import site

            dirs = list(site.getsitepackages())
            try:
                dirs.append(site.getusersitepackages())
            except Exception:
                pass
            for sp in dirs:
                target = os.path.join(sp, "kipy")
                if not os.path.isdir(sp) or not os.access(sp, os.W_OK):
                    continue
                if os.path.abspath(target) == os.path.abspath(vendor_kipy):
                    continue
                if not _has_page_settings(os.path.join(target, "common_types.py")):
                    shutil.copytree(vendor_kipy, target, dirs_exist_ok=True)
        except Exception:
            pass

    if broken_loaded:
        return (
            "检测到当前 KiCad 进程已加载存在缺陷的 kicad-python 0.9.3 "
            "（kipy.common_types 缺少 PageSettings），会导致放置符号失败。\n\n"
            "插件需要使用 KiCad 11 自带的完整 kipy 客户端，"
            "请完全退出 KiCad 11 后重新启动，再点击工具栏图标即可正常放置。"
        )
    return None
