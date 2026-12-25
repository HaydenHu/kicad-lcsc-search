"""Export JLC / LCSC SMT production files from the open KiCad PCB.

Produces two CSV files following the official JLC SMT specification:

* ``<project>_BOM.csv`` — ``Comment, Designator, Footprint, Quantity, 嘉立创元件编号``
* ``<project>_CPL.csv`` — ``Designator, Mid X, Mid Y, Layer, Rotation``

Coordinates and rotations match KiCad's own ``pcb export pos --units mm``
output (millimetres, Y flipped into the assembly frame, T/B layer codes).
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from typing import Any

BOM_HEADER = ["Comment", "Designator", "Footprint", "Quantity", "嘉立创元件编号"]
CPL_HEADER = ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]

LCSC_FIELDS = (
    "LCSC",
    "LCSC PN",
    "LCSC Part Number",
    "LCSC Part #",
    "嘉立创元件编号",
    "JLCPCB Part Number",
    "JLCPCB PN",
    "JLC",
    "C Number",
)
COMMENT_FIELDS = (
    "MPN",
    "Comment",
    "Part Number",
    "Part No",
    "Model",
    "型号",
)
FOOTPRINT_FIELDS = ("Package", "Footprint", "封装")
DNP_FIELDS = ("DNP", "DNF", "Not in BOM", "Exclude from BOM", "不贴片")

_LCSC_RE = re.compile(r"\bC\s*(\d{4,})\b", re.IGNORECASE)
_TRUE_VALUES = {"1", "y", "yes", "true", "on", "dnp", "dnf", "是", "不贴"}


@dataclass
class SmtPart:
    ref: str
    comment: str
    footprint: str
    lcsc: str
    x_mm: float
    y_mm: float
    rotation: float
    layer: str


@dataclass
class ExportResult:
    bom_path: str = ""
    cpl_path: str = ""
    parts: list[SmtPart] = field(default_factory=list)
    missing_lcsc: list[str] = field(default_factory=list)
    bom_rows: int = 0
    skipped: int = 0
    gerber_zip: str = ""
    gerber_dir: str = ""
    gerber_files: list[str] = field(default_factory=list)
    gerber_error: str = ""


def _safe_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _read_fields(fp: Any) -> dict[str, str]:
    """Collect all field / custom property values from a footprint instance."""
    values: dict[str, str] = {}

    def add(name: Any, value: Any) -> None:
        key = _safe_str(name).strip().lower()
        text = _safe_str(value)
        if key and text:
            values[key] = text

    try:
        for prop in fp.custom_properties:
            add(getattr(prop, "key", ""), getattr(prop, "value", ""))
    except Exception:
        pass
    try:
        for item in fp.texts_and_fields:
            name = getattr(item, "name", "")
            txt = getattr(item, "text", None)
            val = getattr(txt, "value", "") if txt is not None else getattr(item, "value", "")
            add(name, val)
    except Exception:
        pass
    return values


def _field_value(values: dict[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        val = values.get(name.lower(), "")
        if val:
            return val
    return ""


def _normalize_lcsc(raw: str) -> str:
    match = _LCSC_RE.search(raw or "")
    return f"C{match.group(1)}" if match else ""


def _is_dnp(fp: Any, values: dict[str, str]) -> bool:
    try:
        attrs = fp.attributes
        if (
            getattr(attrs, "do_not_populate", False)
            or getattr(attrs, "exclude_from_bill_of_materials", False)
            or getattr(attrs, "exclude_from_position_files", False)
        ):
            return True
    except Exception:
        pass
    return any(values.get(name.lower(), "").lower() in _TRUE_VALUES for name in DNP_FIELDS)


def _norm_rotation(deg: float) -> float:
    try:
        value = float(deg) % 360.0
    except (TypeError, ValueError):
        return 0.0
    value = round(value, 3)
    return 0.0 if value >= 359.9995 else value


def _board_layer_name(fp: Any, board: Any = None) -> str:
    try:
        from kipy.proto.board import board_types_pb2

        if fp.layer == board_types_pb2.BoardLayer.BL_B_Cu:
            return "B"
        if fp.layer == board_types_pb2.BoardLayer.BL_F_Cu:
            return "T"
    except Exception:
        pass
    try:
        name = board.get_layer_name(fp.layer) if board is not None else str(fp.layer)
    except Exception:
        name = str(fp.layer)
    upper = name.upper()
    return "B" if "B.CU" in upper or upper == "B" else "T"


def collect_smt_parts(session: Any) -> tuple[list[SmtPart], int]:
    """Read all SMD/through-hole footprints from the open PCB."""
    board = session.get_board()
    if board is None:
        return [], 0
    parts: list[SmtPart] = []
    skipped = 0
    for fp in board.get_footprints():
        values = _read_fields(fp)
        try:
            ref = _safe_str(fp.reference_field.text.value)
        except Exception:
            ref = ""
        if not ref or ref.startswith("#") or _is_dnp(fp, values):
            skipped += 1
            continue

        try:
            value = _safe_str(fp.value_field.text.value)
        except Exception:
            value = ""
        comment = _field_value(values, COMMENT_FIELDS) or value

        try:
            fp_id = fp.definition.id
            footprint = _safe_str(getattr(fp_id, "name", ""))
        except Exception:
            footprint = ""
        footprint = _field_value(values, FOOTPRINT_FIELDS) or footprint

        lcsc = _normalize_lcsc(_field_value(values, LCSC_FIELDS))

        pos = fp.position
        x_mm = float(pos.x) / 1_000_000.0
        # KiCad's own .pos exporter negates Y into the assembly coordinate frame.
        y_mm = -float(pos.y) / 1_000_000.0
        try:
            rotation = _norm_rotation(fp.orientation.degrees)
        except Exception:
            rotation = 0.0

        parts.append(
            SmtPart(
                ref=ref,
                comment=comment or footprint or ref,
                footprint=footprint,
                lcsc=lcsc,
                x_mm=x_mm,
                y_mm=y_mm,
                rotation=rotation,
                layer=_board_layer_name(fp, board),
            )
        )
    parts.sort(key=lambda p: (p.ref,))
    return parts, skipped


def _write_csv(path: str, header: list[str], rows: list[list[Any]]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _project_file(session: Any) -> str:
    """Best-effort lookup of the current project / board file path."""
    # ``project_path`` is a property on the IPC session wrapper, but tolerate a
    # method as well in case the wrapper changes.
    try:
        value = getattr(session, "project_path", "")
        if callable(value):
            value = value()
        value = _safe_str(value).rstrip("/\\")
        if value:
            return value
    except Exception:
        pass
    board = None
    try:
        board = session.get_board()
    except Exception:
        pass
    if board is not None:
        try:
            value = _safe_str(getattr(board, "document", None).board_filename)
            if value:
                return value
        except Exception:
            pass
        try:
            value = _safe_str(board.name)
            if value:
                return value
        except Exception:
            pass
        try:
            value = _safe_str(board.get_project().path).rstrip("/\\")
            if value:
                return value
        except Exception:
            pass
    return ""


def _project_root(session: Any) -> str:
    path = _project_file(session)
    if not path:
        return ""
    if path.lower().endswith((".kicad_pro", ".kicad_pcb", ".kicad_sch")) or os.path.isfile(path):
        root = os.path.dirname(path)
    else:
        root = path
    if not os.path.isdir(root):
        parent = os.path.dirname(root)
        if os.path.isdir(parent):
            root = parent
    return root if os.path.isdir(root) else ""


def _project_name(session: Any, project_root: str = "") -> str:
    """Project name used as the exported file prefix."""
    path = _project_file(session)
    name = ""
    if path and not os.path.isdir(path):
        name = os.path.splitext(os.path.basename(path))[0]
    if not name and path:
        name = os.path.basename(path.rstrip("/\\"))
    if not name:
        root = project_root or _project_root(session)
        if root:
            name = os.path.basename(root.rstrip("/\\"))
    return name


def default_output_dir(session: Any) -> str:
    """Default export folder: ``<project root>/JLC`` (created if missing)."""
    project_dir = _project_root(session)
    if not project_dir:
        return ""
    target = os.path.join(project_dir, "JLC")
    try:
        os.makedirs(target, exist_ok=True)
    except Exception:
        return project_dir
    return target


def export_jlc_smt(session: Any, output_dir: str, prefix: str = "") -> ExportResult:
    """Write JLC-compatible BOM and CPL CSV files into *output_dir*."""
    parts, skipped = collect_smt_parts(session)
    os.makedirs(output_dir, exist_ok=True)
    if not prefix:
        prefix = _project_name(session, _project_root(session))
    prefix = prefix or "LCSC_PCB"

    result = ExportResult(
        bom_path=os.path.join(output_dir, f"{prefix}_BOM.csv"),
        cpl_path=os.path.join(output_dir, f"{prefix}_CPL.csv"),
        parts=parts,
        skipped=skipped,
    )
    result.missing_lcsc = [p.ref for p in parts if not p.lcsc]

    # Group identical (Comment, Footprint, LCSC) parts into BOM rows.
    groups: dict[tuple[str, str, str], list[str]] = {}
    for part in parts:
        key = (part.comment, part.footprint, part.lcsc)
        groups.setdefault(key, []).append(part.ref)

    bom_rows = [
        [comment, ",".join(refs), footprint, len(refs), lcsc]
        for (comment, footprint, lcsc), refs in sorted(
            groups.items(), key=lambda kv: kv[1][0]
        )
    ]
    cpl_rows = [
        [p.ref, f"{p.x_mm:.4f}", f"{p.y_mm:.4f}", p.layer, f"{p.rotation:.3f}"]
        for p in parts
    ]

    _write_csv(result.bom_path, BOM_HEADER, bom_rows)
    _write_csv(result.cpl_path, CPL_HEADER, cpl_rows)
    result.bom_rows = len(bom_rows)
    return result

def _board_file(session: Any) -> str:
    """Absolute path of the PCB file currently open in KiCad."""
    board = None
    try:
        board = session.get_board()
    except Exception:
        pass
    names: list[str] = []
    if board is not None:
        for getter in (
            lambda: board.document.board_filename,
            lambda: board.name,
        ):
            try:
                value = _safe_str(getter())
                if value:
                    names.append(value)
            except Exception:
                pass
    try:
        value = _safe_str(_project_file(session))
        if value:
            names.append(value)
    except Exception:
        pass
    root = _project_root(session)
    candidates: list[str] = []
    for path in names:
        path = path.rstrip("/\\")
        if not path:
            continue
        candidates.append(path)
        if not os.path.isabs(path):
            if root:
                candidates.append(os.path.join(root, path))
                candidates.append(os.path.join(root, os.path.basename(path)))
    if root:
        for path in names:
            base = os.path.basename(path.rstrip("/\\"))
            if base.lower().endswith(".kicad_pcb"):
                candidates.append(os.path.join(root, base))
    for path in candidates:
        if path and path.lower().endswith(".kicad_pcb") and os.path.isfile(path):
            return path
    # Last resort: if the project folder holds exactly one PCB, use it.
    if root:
        try:
            found = sorted(
                os.path.join(root, name) for name in os.listdir(root)
                if name.lower().endswith(".kicad_pcb")
                and os.path.isfile(os.path.join(root, name))
            )
            if len(found) == 1:
                return found[0]
        except Exception:
            pass
    return ""


def _find_kicad_cli(session: Any, provided: str = "") -> str:
    for path in (provided, shutil.which("kicad-cli") or ""):
        if path and os.path.isfile(path):
            return path
    try:
        path = _safe_str(session.kicad.get_kicad_binary_path("kicad-cli"))
        if path and os.path.isfile(path):
            return path
    except Exception:
        pass
    return ""


def export_gerbers(
    session: Any,
    output_dir: str,
    kicad_cli: str = "",
    prefix: str = "",
) -> tuple[str, str, list[str], str]:
    """Plot Gerber + Excellon drill files and zip them for PCB fabrication.

    Returns ``(zip_path, gerber_dir, files, error)``.
    """
    board_path = _board_file(session)
    if not board_path:
        return "", "", [], "board file is not saved"
    cli = _find_kicad_cli(session, kicad_cli)
    if not cli:
        return "", "", [], "kicad-cli not found"
    os.makedirs(output_dir, exist_ok=True)
    gerber_dir = os.path.join(output_dir, "gerber")
    os.makedirs(gerber_dir, exist_ok=True)
    for name in os.listdir(gerber_dir):
        full = os.path.join(gerber_dir, name)
        try:
            if os.path.isfile(full):
                os.remove(full)
        except Exception:
            pass
    run_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    commands = [
        [cli, "pcb", "export", "gerbers", "-o", gerber_dir, board_path],
        [
            cli, "pcb", "export", "drill", "-o", gerber_dir,
            "--format", "excellon", "--drill-origin", "absolute",
            "--excellon-units", "mm", board_path,
        ],
    ]
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=180, **run_kwargs,
            )
        except Exception as exc:
            return "", gerber_dir, [], str(exc)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:300]
            return "", gerber_dir, [], detail or f"kicad-cli exited {proc.returncode}"
    files = sorted(
        name for name in os.listdir(gerber_dir)
        if os.path.isfile(os.path.join(gerber_dir, name))
    )
    if not files:
        return "", gerber_dir, [], "no Gerber files were generated"
    if not prefix:
        prefix = os.path.splitext(os.path.basename(board_path))[0] or _project_name(session)
    zip_path = os.path.join(output_dir, f"{prefix}_gerber.zip")
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for name in files:
                zf.write(os.path.join(gerber_dir, name), name)
    except Exception as exc:
        return "", gerber_dir, files, str(exc)
    return zip_path, gerber_dir, files, ""
