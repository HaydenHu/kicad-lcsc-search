"""KiCad 11 IPC API bridge (no legacy SWIG ``pcbnew`` imports).

Uses the KiCad 11 ``kipy`` client shipped with this plugin (``kipy_vendor/``)
or installed in the plugin virtual environment.  KiCad's official PyPI
``kicad-python`` 0.9.3 wheel is internally inconsistent: its ``schematic.py``
imports ``PageSettings`` which its own ``common_types.py`` does not define,
so ``place_symbol_from_library`` always fails with an ImportError.  Bundling
the complete KiCad 11 client avoids that failure entirely.
"""

from __future__ import annotations

import os
import platform
import threading
import time
from typing import Any

from kipy import KiCad
from kipy.geometry import Vector2
from kipy.proto.board import board_commands_pb2
from kipy.proto.common.commands import editor_commands_pb2, library_commands_pb2
from kipy.proto.common.types import DocumentType, library_types_pb2

CTX_SCHEMATIC = "schematic"
CTX_PCB = "pcb"
CTX_SYMBOL = "symbol"
CTX_FOOTPRINT = "footprint"

_DOC_TYPES = {
    CTX_SCHEMATIC: DocumentType.DOCTYPE_SCHEMATIC,
    CTX_PCB: DocumentType.DOCTYPE_PCB,
    CTX_SYMBOL: DocumentType.DOCTYPE_SYMBOL,
    CTX_FOOTPRINT: DocumentType.DOCTYPE_FOOTPRINT,
}


def _get_place_footprint_class():
    """Return the native ``PlaceFootprintFromLibrary`` protobuf command class."""
    return board_commands_pb2.PlaceFootprintFromLibrary


class KiCad11Session:
    """Small facade over the KiCad 11 IPC API for this plugin."""

    def __init__(self, timeout_ms: int = 15000):
        self.kicad = KiCad(timeout_ms=timeout_ms)
        self._client = self.kicad._client
        # pynng Req0 sockets are not safe for concurrent send/recv from
        # multiple threads; serialize every IPC call through one lock.
        self._ipc_lock = threading.RLock()
        _raw_send = self._client.send

        def _locked_send(command, response_type):
            with self._ipc_lock:
                return _raw_send(command, response_type)

        self._client.send = _locked_send
        self._registered_libs: set[tuple[str, bool]] = set()
        self._open_docs: dict[str, list[Any]] = {}
        for name, dtype in _DOC_TYPES.items():
            try:
                self._open_docs[name] = list(self.kicad.get_open_documents(dtype))
            except Exception:
                self._open_docs[name] = []
        self.version = self._safe_version()

    def _safe_version(self) -> str:
        try:
            return str(self.kicad.get_version())
        except Exception:
            return "unknown"

    def is_open(self, context: str) -> bool:
        return bool(self._open_docs.get(context))

    @property
    def open_contexts(self) -> list[str]:
        return [k for k, v in self._open_docs.items() if v]

    @property
    def project_path(self) -> str:
        for docs in self._open_docs.values():
            for doc in docs:
                try:
                    return doc.project.path or ""
                except Exception:
                    pass
        return ""

    @property
    def plugin_settings_path(self) -> str:
        try:
            return self.kicad.get_plugin_settings_path("com.lcsc.kicad.search")
        except Exception:
            return ""

    def get_schematic(self):
        return self.kicad.get_schematic()

    def get_board(self):
        return self.kicad.get_board()

    # ------------------------------------------------------------------
    # Library tables
    # ------------------------------------------------------------------

    def _has_library_entry(self, nickname: str, lib_type: int, is_symbol: bool) -> bool:
        if (nickname, is_symbol) in self._registered_libs:
            return True
        cmd = library_commands_pb2.GetLibraryTable()
        cmd.type = lib_type
        cmd.scope = library_types_pb2.LTS_GLOBAL
        try:
            resp = self._client.send(cmd, library_commands_pb2.LibraryTableResponse)
            rows = getattr(resp, "rows", None) or getattr(resp, "entries", [])
            found = any(e.nickname == nickname for e in rows)
            if found:
                self._registered_libs.add((nickname, is_symbol))
            return found
        except Exception:
            return False

    @staticmethod
    def _global_config_dir() -> str:
        env = os.environ.get("KICAD_CONFIG_HOME")
        if env:
            return env
        home = os.path.expanduser("~")
        if platform.system() == "Windows":
            return os.path.join(os.environ.get("APPDATA") or home, "kicad", "11.0")
        if platform.system() == "Darwin":
            return os.path.join(home, "Library", "Application Support", "kicad", "11.0")
        return os.path.join(home, ".config", "kicad", "11.0")

    def ensure_library(
        self, nickname: str, uri: str, is_symbol: bool, description: str = "LCSC / EasyEDA"
    ) -> None:
        """Register a library row (global table) and reload it in the running KiCad."""
        lib_type = (
            library_types_pb2.LT_SYMBOL if is_symbol else library_types_pb2.LT_FOOTPRINT
        )
        scope = library_types_pb2.LTS_GLOBAL
        try:
            if not self._has_library_entry(nickname, lib_type, is_symbol):
                cmd = library_commands_pb2.AddLibraryTableEntry()
                cmd.scope = scope
                cmd.entry.nickname = nickname
                cmd.entry.uri = uri
                cmd.entry.type = lib_type
                cmd.entry.scope = scope
                cmd.entry.description = description
                cmd.entry.writable = True
                status = self._client.send(cmd, library_types_pb2.LibraryCommandStatus)
                # kiapi.common.types.LibraryCommandStatus.Code.LCS_OK == 1
                if status.code != 1:
                    raise RuntimeError(status.error_message or "AddLibraryTableEntry failed")
                self._registered_libs.add((nickname, is_symbol))
            self.reload_library(nickname, is_symbol)
        except Exception:
            # Fallback: update KiCad's global library table file directly
            from lcsc_converter import write_lib_table_entry

            cfg = self._global_config_dir()
            table = os.path.join(cfg, "sym-lib-table" if is_symbol else "fp-lib-table")
            write_lib_table_entry(
                table, nickname, uri.replace("\\", "/"),
                "sym" if is_symbol else "fp", description,
            )
            try:
                self.reload_library(nickname, is_symbol)
            except Exception:
                pass

    def reload_library(self, nickname: str, is_symbol: bool) -> None:
        cmd = library_commands_pb2.ReloadLibrary()
        cmd.type = library_types_pb2.LT_SYMBOL if is_symbol else library_types_pb2.LT_FOOTPRINT
        cmd.scope = library_types_pb2.LTS_GLOBAL
        cmd.nickname.append(nickname)
        self._client.send(cmd, library_types_pb2.LibraryCommandStatus)

    # ------------------------------------------------------------------
    # Placement
    # ------------------------------------------------------------------

    def _place_symbol_raw(
        self, sch, lib_id: str, pos: Vector2, kwargs: dict[str, Any]
    ) -> Any:
        try:
            return sch.place_symbol_from_library(lib_id, pos, **kwargs)
        except Exception:
            # Library table may still be loading asynchronously: reload and retry once
            nickname = lib_id.partition(":")[0]
            if ":" in lib_id:
                self.reload_library(nickname, True)
                time.sleep(0.25)
            return sch.place_symbol_from_library(lib_id, pos, **kwargs)

    def place_symbol(
        self, lib_id: str, position_mm: tuple[float, float] = (100.0, 100.0),
        reference: str | None = None,
    ) -> Any:
        sch = self.get_schematic()
        pos = Vector2.from_xy_mm(position_mm[0], position_mm[1])
        kwargs: dict[str, Any] = {}
        if reference:
            kwargs["reference"] = reference
        return self._place_symbol_raw(sch, lib_id, pos, kwargs)

    def place_symbol_interactive(
        self, lib_id: str, position_mm: tuple[float, float] = (100.0, 100.0),
        reference: str | None = None,
    ) -> tuple[Any, bool]:
        """Place a symbol and immediately attach it to the mouse cursor.

        Uses KiCad 11's ``eeschema.InteractiveMove.move`` tool action so the
        user can move the symbol with the mouse and click to drop it.
        Returns ``(item, attached)``.
        """
        sch = self.get_schematic()
        pos = Vector2.from_xy_mm(position_mm[0], position_mm[1])
        kwargs: dict[str, Any] = {}
        if reference:
            kwargs["reference"] = reference
        item = self._place_symbol_raw(sch, lib_id, pos, kwargs)
        attached = False
        try:
            sch.clear_selection()
            sch.add_to_selection(item)
        except Exception:
            pass
        # KiCad 11 builds with RunAction support can enter move mode directly.
        try:
            resp = self.kicad.run_action("eeschema.InteractiveMove.move")
            attached = getattr(resp, "status", 0) == 1
        except Exception:
            attached = False
        if not attached:
            # KiCad 11.0.0-rc1: no RunAction IPC handler -> trigger the
            # schematic editor's standard Move (M) tool on the selection.
            from cursor_attach import attach_to_cursor

            attached = attach_to_cursor(CTX_SCHEMATIC)
        return item, attached

    def _suggest_pcb_position(self) -> tuple[float, float]:
        try:
            board = self.get_board()
            footprints = list(board.get_footprints())
            if footprints:
                xs = [fp.position.x / 1e6 for fp in footprints]
                ys = [fp.position.y / 1e6 for fp in footprints]
                return (max(xs) + 12.0, sum(ys) / len(ys))
        except Exception:
            pass
        return (100.0, 100.0)

    def _place_footprint_raw(
        self, board, lib_id: str, pos: Vector2, orientation_deg: float, back_layer: bool
    ) -> Any:
        from kipy.proto.board.board_types_pb2 import BoardLayer
        from kipy.geometry import Angle

        layer = BoardLayer.Value("BL_B_Cu" if back_layer else "BL_F_Cu")
        try:
            return board.place_footprint_from_library(
                lib_id, pos, orientation=Angle.from_degrees(orientation_deg), layer=layer
            )
        except Exception:
            nickname = lib_id.partition(":")[0]
            self.reload_library(nickname, False)
            time.sleep(0.25)
            return board.place_footprint_from_library(
                lib_id, pos, orientation=Angle.from_degrees(orientation_deg), layer=layer
            )

    def place_footprint(
        self,
        lib_id: str,
        position_mm: tuple[float, float] | None = None,
        orientation_deg: float = 0.0,
        back_layer: bool = False,
    ) -> Any:
        board = self.get_board()
        pos = Vector2.from_xy_mm(*(position_mm or self._suggest_pcb_position()))
        return self._place_footprint_raw(board, lib_id, pos, orientation_deg, back_layer)

    def place_footprint_interactive(
        self,
        lib_id: str,
        position_mm: tuple[float, float] | None = None,
        orientation_deg: float = 0.0,
        back_layer: bool = False,
    ) -> tuple[Any, bool]:
        """Place a footprint and attach it to the mouse cursor for click-to-drop.

        Uses KiCad 11's native ``InteractiveMoveItems`` command (with a
        ``pcbnew.InteractiveMove.move`` fallback).  Returns ``(item, attached)``.
        """
        board = self.get_board()
        pos = Vector2.from_xy_mm(*(position_mm or self._suggest_pcb_position()))
        item = self._place_footprint_raw(board, lib_id, pos, orientation_deg, back_layer)
        attached = False
        try:
            board.interactive_move(item.id)
            attached = True
        except Exception:
            try:
                board.clear_selection()
                board.add_to_selection(item)
                resp = self.kicad.run_action("pcbnew.InteractiveMove.move")
                attached = getattr(resp, "status", 0) == 1
            except Exception:
                attached = False
            if not attached:
                from cursor_attach import attach_to_cursor

                attached = attach_to_cursor(CTX_PCB)
        return item, attached

    def open_library_item(self, nickname: str, name: str, doc_type: int) -> None:
        """Open a saved symbol/footprint in the matching KiCad editor (if open)."""
        if hasattr(self.kicad, "open_library_item"):
            self.kicad.open_library_item(nickname, name, doc_type)
            return
        cmd = editor_commands_pb2.OpenLibraryItem()
        cmd.type = doc_type
        cmd.identifier.library_nickname = nickname
        cmd.identifier.entry_name = name
        self._client.send(cmd, library_types_pb2.LibraryCommandStatus)
