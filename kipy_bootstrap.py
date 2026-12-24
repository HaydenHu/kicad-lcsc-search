"""Check that a complete KiCad 11 ``kipy`` client is loaded by this plugin.

PyPI ``kicad-python==0.9.3`` ships ``schematic.py`` importing ``PageSettings``
while its own ``common_types.py`` / protobuf descriptors do not define it.
This makes ``place_symbol_from_library`` raise::

    ImportError: cannot import name 'PageSettings' from 'kipy.common_types'

The plugin therefore uses KiCad 11's own complete ``kipy`` client; when a
minimal KiCad installation lacks kipy, ``lcsc_action._ensure_kipy_path()``
falls back to the plugin's bundled ``kipy_bundled/kipy`` copy.  Neither
``kicad-python`` nor any kipy wheel is ever installed into site-packages.
"""

from __future__ import annotations

import sys


def ensure() -> str | None:
    """Call before importing ``kipy`` or ``lcsc_ipc``.

    Returns a user-facing message if the running Python process already loaded
    the broken 0.9.3 kipy (in which case a KiCad restart is required).
    """
    broken_loaded = False
    ct = sys.modules.get("kipy.common_types")
    if ct is not None and not hasattr(ct, "PageSettings"):
        broken_loaded = True
    pb = sys.modules.get("kipy.proto.common.types.base_types_pb2")
    if pb is not None and not hasattr(pb, "PageSettings"):
        broken_loaded = True

    if broken_loaded:
        return (
            "检测到当前 KiCad 进程已加载存在缺陷的 kicad-python 0.9.3 "
            "（kipy.common_types 缺少 PageSettings），会导致放置符号失败。\n\n"
            "插件需要使用 KiCad 11 自带的完整 kipy 客户端，"
            "请完全退出 KiCad 11 后重新启动，再点击工具栏图标即可正常放置。"
        )
    return None
