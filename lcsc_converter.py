"""Convert EasyEDA / LCSC component data into native KiCad 11 libraries.

Uses the well-tested ``easyeda2kicad`` conversion core to produce:
  * ``<nickname>.kicad_sym``               (KiCad symbol library)
  * ``<nickname>.pretty/<name>.kicad_mod`` (KiCad footprint library)
  * ``<nickname>.3dshapes/<name>.wrl/.step`` (3D models, referenced from footprint)
"""

from __future__ import annotations

import math
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from easyeda2kicad.easyeda.easyeda_api import EasyedaApi
from easyeda2kicad.easyeda.easyeda_importer import (
    Easyeda3dModelImporter,
    EasyedaFootprintImporter,
    EasyedaSymbolImporter,
)
from easyeda2kicad.kicad.export_kicad_3d_model import Exporter3dModelKicad
from easyeda2kicad.kicad.export_kicad_footprint import ExporterFootprintKicad
from easyeda2kicad.kicad.export_kicad_symbol import ExporterSymbolKicad

from lcsc_api import LcscApi, PartInfo

SYM_LIB_HEADER = (
    '(kicad_symbol_lib\n'
    '\t(version 20251024)\n'
    '\t(generator "kicad_symbol_editor")\n'
    '\t(generator_version "11.0")\n'
    ')\n'
)
# Marks STEP files whose EasyEDA rotation/centring/offset have been baked in
# as a valid rigid transform.  Bump this when the bake rule changes so cached
# STEP files from older versions are regenerated instead of reused.
STEP_BAKE_MARKER = "/* LCSC_KICAD_BAKED_4 */"


@dataclass
class ConvertResult:
    lib_nickname: str
    symbol_name: str = ""
    footprint_name: str = ""
    symbol_path: str = ""
    footprint_path: str = ""
    model3d_dir: str = ""
    model3d_name: str = ""
    model3d_ext: str = ""
    messages: list[str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.messages is None:
            self.messages = []

    @property
    def symbol_lib_id(self) -> str:
        return f"{self.lib_nickname}:{self.symbol_name}" if self.symbol_name else ""

    @property
    def footprint_lib_id(self) -> str:
        return f"{self.lib_nickname}:{self.footprint_name}" if self.footprint_name else ""


def _safe_filename(name: str) -> str:
    """Make a KiCad library/entry name safe and portable."""
    name = name.strip().replace(" ", "_")
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
    return name or "LCSC_PART"


def _kicad_symbol_name(name: str) -> str:
    """Mirror easyeda2kicad's ``sanitize_fields`` for symbol entry names.

    ``KiSymbol.export()`` writes ``(symbol "<sanitized>")`` into the library,
    while the exporter's ``save_to_lib`` uses the raw ``info.name`` for lookup.
    Normalising the name before export keeps the written entry, duplicate
    detection and the LIB_ID used for placement identical.
    """
    return name.strip().replace(" ", "").replace("/", "_").replace(":", "_")


def ensure_symbol_lib(path: str) -> None:
    """Create a fresh KiCad 11 .kicad_sym file if it does not exist yet."""
    p = Path(path)
    if p.is_file() and p.stat().st_size > 0:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(SYM_LIB_HEADER, encoding="utf-8")


def write_lib_table_entry(
    table_path: str, nickname: str, uri: str, lib_type: str, description: str
) -> bool:
    """Add or update one entry in a sym-lib-table / fp-lib-table file.

    Returns True when the table was modified.
    """
    p = Path(table_path)
    content = p.read_text(encoding="utf-8") if p.is_file() else "(sym_lib_table\n)\n"
    if re.search(r'\(lib\s+\(name\s+"' + re.escape(nickname) + r'"\)', content):
        return False
    root_tag = "sym_lib_table" if lib_type == "sym" else "fp_lib_table"
    entry = (
        f'  (lib (name "{nickname}")(type "KiCad")(uri "{uri}")'
        f'(options "")(descr "{description}"))\n'
    )
    if root_tag in content:
        idx = content.rfind(")")
        content = content[:idx] + entry + content[idx:]
    else:
        content = f"({root_tag}\n{entry})\n"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(p) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp, str(p))
    return True


class LcscConverter:
    def __init__(
        self,
        api: LcscApi,
        lib_root: str,
        lib_nickname: str = "LCSC_KICAD",
        kicad_cli: str = "",
    ):
        self.api = api
        self.lib_root = os.path.abspath(os.path.expanduser(lib_root))
        self.lib_nickname = _safe_filename(lib_nickname)
        self.kicad_cli = kicad_cli
        os.makedirs(self.lib_root, exist_ok=True)

    def _upgrade_footprint_lib(self) -> str:
        """Use KiCad 11's own CLI to convert legacy .kicad_mod into native format."""
        if not self.kicad_cli or not os.path.isfile(self.kicad_cli):
            return ""
        try:
            run_kwargs: dict[str, Any] = {}
            if os.name == "nt":
                # kicad-cli is a console app; without this flag Windows flashes a
                # black console window every time a search result is pre-generated.
                run_kwargs["creationflags"] = getattr(
                    subprocess, "CREATE_NO_WINDOW", 0x08000000
                )
            proc = subprocess.run(
                [self.kicad_cli, "fp", "upgrade", self.footprint_lib_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                **run_kwargs,
            )
            if proc.returncode != 0:
                return f"封装格式升级失败: {(proc.stderr or proc.stdout).strip()[:200]}"
            return "已用 KiCad 11 升级封装库格式"
        except Exception as exc:
            return f"封装格式升级跳过: {exc}"

    @property
    def symbol_lib_path(self) -> str:
        return os.path.join(self.lib_root, f"{self.lib_nickname}.kicad_sym")

    @property
    def footprint_lib_path(self) -> str:
        return os.path.join(self.lib_root, f"{self.lib_nickname}.pretty")

    @property
    def model3d_dir(self) -> str:
        return os.path.join(self.lib_root, f"{self.lib_nickname}.3dshapes")

    def _custom_fields(self, part: PartInfo) -> dict[str, str]:
        fields: dict[str, str] = {}
        mapping = [
            ("LCSC", part.lcsc),
            ("Manufacturer", part.brand),
            ("MPN", part.model or part.name),
            ("Package", part.package),
            ("Datasheet", part.datasheet),
            ("LCSC_URL", part.url),
            ("Stock", str(part.stock) if part.stock else ""),
            ("Price", part.price),
        ]
        for key, value in mapping:
            if value:
                fields[key] = value
        return fields

    def _symbol_in_lib(self, name: str) -> bool:
        name = _kicad_symbol_name(name)
        try:
            with open(self.symbol_lib_path, "r", encoding="utf-8") as fh:
                return f'(symbol "{name}"' in fh.read()
        except OSError:
            return False

    def _footprint_exists(self, name: str) -> bool:
        return os.path.isfile(os.path.join(self.footprint_lib_path, f"{name}.kicad_mod"))

    def _model_file(self, name: str, ext: str) -> str:
        return os.path.join(self.model3d_dir, f"{name}.{ext}")

    @staticmethod
    def _rotate_xyz(
        x: float, y: float, z: float, rx: float, ry: float, rz: float
    ) -> tuple[float, float, float]:
        """Rotate by EasyEDA's ``c_rotation`` Euler angles (degrees, X→Y→Z)."""
        if rx:
            a = math.radians(rx)
            c, s = math.cos(a), math.sin(a)
            y, z = y * c - z * s, y * s + z * c
        if ry:
            a = math.radians(ry)
            c, s = math.cos(a), math.sin(a)
            x, z = x * c + z * s, -x * s + z * c
        if rz:
            a = math.radians(rz)
            c, s = math.cos(a), math.sin(a)
            x, y = x * c - y * s, x * s + y * c
        return x, y, z

    @staticmethod
    def _step_is_baked(path: str) -> bool:
        try:
            with open(path, "r", encoding="latin-1") as fh:
                return STEP_BAKE_MARKER in fh.read()
        except OSError:
            return False

    @classmethod
    def _bake_step_transform(
        cls, step: bytes, translation: Any, rotation: Any = None
    ) -> bytes:
        """Bake EasyEDA rotation + centring + offset into STEP geometry.

        KiCad ignores the footprint's 3D ``offset`` for STEP models and does
        not reliably apply ``rotate`` to them, so placement must be baked into
        the STEP itself.  To match the 3D preview (and EasyEDA's 2D outline):

          0. Keep the file's root AXIS2_PLACEMENT_3D frame untouched so the
             transform is applied exactly once.
          1. Apply ``c_rotation`` to all CARTESIAN_POINTs *and* DIRECTIONs
             (a proper rigid rotation, so the BRep stays valid).
          2. Centre XY / rest Z=0 using the actual solid vertices referenced
             by VERTEX_POINTs — not every CARTESIAN_POINT, which also holds
             placement origins far outside the model.
          3. Add ``c_origin - canvas_origin`` translation from EasyEDA.
        """
        if not step:
            return step
        try:
            text = step.decode("latin-1")
        except UnicodeDecodeError:
            return step
        if STEP_BAKE_MARKER in text:
            return step

        point_re = re.compile(
            r"(?P<head>#(?P<id>\d+)\s*=\s*CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\()"
            r"(?P<coords>[^)]*)(?P<tail>\))"
        )
        dir_re = re.compile(
            r"(?P<head>#(?P<id>\d+)\s*=\s*DIRECTION\s*\(\s*'[^']*'\s*,\s*\()"
            r"(?P<coords>[^)]*)(?P<tail>\))"
        )
        # EasyEDA / SolidWorks STEP files reference a root AXIS2_PLACEMENT_3D
        # from the top-level SHAPE_REPRESENTATION.  It is the model's coordinate
        # frame (identity in EasyEDA exports); its origin and direction entities
        # must stay untouched.  Baking a transform into both that frame and the
        # geometry applies the transform twice when the file is loaded: it
        # doubles the translation and cancels a 180-degree model rotation.
        shape_rep_re = re.compile(
            r"#\d+\s*=\s*(?:ADVANCED_BREP_)?SHAPE_REPRESENTATION\s*\(\s*"
            r"'[^']*'\s*,\s*\(([^)]*)\)"
        )
        axis_re = re.compile(
            r"#(?P<id>\d+)\s*=\s*AXIS2_PLACEMENT_3D\s*\(\s*'[^']*'\s*,\s*"
            r"#(?P<origin>\d+)\s*,\s*#(?P<z>\d+)\s*,\s*#(?P<x>\d+)\s*\)"
        )
        root_ids: set[str] = set()
        for rep in shape_rep_re.finditer(text):
            items = set(re.findall(r"#(\d+)", rep.group(1)))
            for axis in axis_re.finditer(text):
                if axis.group("id") in items:
                    root_ids.update(
                        (axis.group("origin"), axis.group("z"), axis.group("x"))
                    )
        rx = float(getattr(rotation, "x", 0) or 0)
        ry = float(getattr(rotation, "y", 0) or 0)
        rz = float(getattr(rotation, "z", 0) or 0)
        has_rot = bool(rx or ry or rz)

        def parse_vec(raw: str) -> tuple[float, float, float] | None:
            nums = [n.strip() for n in raw.split(",")]
            if len(nums) < 3:
                return None
            try:
                return float(nums[0]), float(nums[1]), float(nums[2])
            except ValueError:
                return None

        def rot(v: tuple[float, float, float]) -> tuple[float, float, float]:
            return cls._rotate_xyz(v[0], v[1], v[2], rx, ry, rz) if has_rot else v

        pts: dict[str, tuple[float, float, float]] = {}
        for match in point_re.finditer(text):
            if match.group("id") in root_ids:
                continue
            v = parse_vec(match.group("coords"))
            if v is not None:
                pts[match.group("id")] = rot(v)
        if not pts:
            return step

        vertex_ids = re.findall(
            r"VERTEX_POINT\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*\)", text
        )
        verts = [pts[k] for k in vertex_ids if k in pts] or list(pts.values())
        xs = [p[0] for p in verts]
        ys = [p[1] for p in verts]
        zs = [p[2] for p in verts]
        ox = -(min(xs) + max(xs)) / 2.0 + float(getattr(translation, "x", 0) or 0)
        oy = -(min(ys) + max(ys)) / 2.0 + float(getattr(translation, "y", 0) or 0)
        oz = -min(zs) + float(getattr(translation, "z", 0) or 0)

        def replace_point(match: re.Match[str]) -> str:
            if match.group("id") in root_ids:
                return match.group(0)
            v = parse_vec(match.group("coords"))
            if v is None:
                return match.group(0)
            # Rotate *and* translate every geometric point so CARTESIAN_POINT
            # stays consistent with the rotated DIRECTIONs used by AXIS2_PLACEMENT
            # and surface definitions.  Rotating only DIRECTION produces an
            # invalid BRep that can hang KiCad's 3D viewer / OpenCascade.
            x, y, z = rot(v)
            return (
                f"{match.group('head')}{x + ox:.9f}, {y + oy:.9f}, {z + oz:.9f}"
                f"{match.group('tail')}"
            )

        def replace_dir(match: re.Match[str]) -> str:
            if match.group("id") in root_ids:
                return match.group(0)
            v = parse_vec(match.group("coords"))
            if v is None:
                return match.group(0)
            x, y, z = rot(v)
            length = math.sqrt(x * x + y * y + z * z)
            if length > 1e-12:
                # STEP requires DIRECTION to be a unit vector; rounding to 9
                # decimals can perturb its length slightly.
                x, y, z = x / length, y / length, z / length
            return (
                f"{match.group('head')}{x:.9f}, {y:.9f}, {z:.9f}"
                f"{match.group('tail')}"
            )

        baked = point_re.sub(replace_point, text)
        if has_rot:
            baked = dir_re.sub(replace_dir, baked)
        baked = baked.replace("DATA;", "DATA;\n" + STEP_BAKE_MARKER, 1)
        return baked.encode("latin-1")

    def _patch_footprint_to_step(self, fp_path: str, model_name: str) -> None:
        """Point a footprint at the baked STEP with zero offset/rotation."""
        step_path = self._model_file(model_name, "step")
        if not os.path.isfile(step_path) or not os.path.isfile(fp_path):
            return
        try:
            with open(fp_path, "r", encoding="utf-8") as fh:
                text = fh.read()
            new_text = re.sub(
                r'(\(model\s+"[^"]+\.)wrl(")',
                r"\1step\2",
                text,
            )
            # Rotation and placement are already baked into the STEP geometry.
            new_text = re.sub(
                r'(\(model\s+"[^"]+"\s*\n\s*\(offset\s*(?:\n\s*)?\(xyz\s+)[^)]+(\))',
                r"\g<1>0 0 0\2",
                new_text,
            )
            new_text = re.sub(
                r'(\(rotate\s*(?:\n\s*)?\(xyz\s+)[^)]+(\))',
                r"\g<1>0 0 0\2",
                new_text,
            )
            if new_text != text:
                tmp = fp_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(new_text)
                os.replace(tmp, fp_path)
        except OSError:
            pass

    def convert(
        self,
        part: PartInfo,
        symbol: bool = True,
        footprint: bool = True,
        model3d: bool = True,
        overwrite: bool = True,
        cad_data: dict[str, Any] | None = None,
        skip_if_exists: bool = False,
    ) -> ConvertResult:
        """Generate native KiCad library files for *part* (3D model in STEP)."""
        cad = cad_data or self.api.get_cad_data(part)
        res = ConvertResult(lib_nickname=self.lib_nickname, model3d_dir=self.model3d_dir)

        # Fast path: reuse library entries already on disk. When a STEP model
        # is required we only reuse it if the .step file is cached as well.
        if skip_if_exists:
            sym_name = ""
            fp_name = ""
            model_name = ""
            if symbol:
                try:
                    sym_name = _kicad_symbol_name(
                        EasyedaSymbolImporter(easyeda_cp_cad_data=cad).get_symbol().info.name
                    )
                except Exception:
                    sym_name = ""
            fp_data = None
            if footprint:
                try:
                    fp_data = EasyedaFootprintImporter(easyeda_cp_cad_data=cad).get_footprint()
                    fp_name = fp_data.info.name
                    model_obj = getattr(fp_data, "model_3d", None)
                    model_name = getattr(model_obj, "name", "") if model_obj else ""
                except Exception:
                    fp_name = ""
            sym_ok = (not symbol) or (bool(sym_name) and self._symbol_in_lib(sym_name))
            fp_ok = (not footprint) or (bool(fp_name) and self._footprint_exists(fp_name))
            step_path = self._model_file(model_name, "step") if model_name else ""
            model_ok = (
                not model3d
                or not model_name
                or (os.path.isfile(step_path) and self._step_is_baked(step_path))
            )
            if sym_ok and fp_ok and model_ok:
                res.symbol_name = sym_name
                res.footprint_name = fp_name
                res.symbol_path = self.symbol_lib_path if sym_name else ""
                res.footprint_path = (
                    os.path.join(self.footprint_lib_path, f"{fp_name}.kicad_mod") if fp_name else ""
                )
                if model3d and model_name:
                    res.model3d_name = model_name
                    res.model3d_ext = "step"
                    self._patch_footprint_to_step(res.footprint_path, model_name)
                res.messages.append("复用已生成的 KiCad 库条目")
                return res

        raw_api = EasyedaApi()

        if symbol:
            ensure_symbol_lib(self.symbol_lib_path)
            ee_sym = EasyedaSymbolImporter(easyeda_cp_cad_data=cad).get_symbol()
            ee_sym.info.name = _kicad_symbol_name(ee_sym.info.name)
            exporter = ExporterSymbolKicad(
                symbol=ee_sym,
                lib_path=self.symbol_lib_path,
                custom_fields=self._custom_fields(part),
            )
            ok = exporter.save_to_lib(
                lib_path=self.symbol_lib_path,
                footprint_lib_name=self.lib_nickname,
                overwrite=overwrite,
            )
            if not ok:
                raise RuntimeError(f"符号 {ee_sym.info.name} 已存在，请勾选覆盖后重试")
            res.symbol_name = ee_sym.info.name
            res.symbol_path = self.symbol_lib_path
            res.messages.append(f"符号已保存: {res.symbol_lib_id}")

        fp_data = None
        if footprint or model3d:
            fp_data = EasyedaFootprintImporter(easyeda_cp_cad_data=cad).get_footprint()

        model_name = ""
        model_ext = ""
        if model3d:
            try:
                ee_model = Easyeda3dModelImporter(
                    easyeda_cp_cad_data=cad, download_raw_3d_model=True, api=raw_api
                ).output
                exporter_3d = Exporter3dModelKicad(model_3d=ee_model)
                if exporter_3d.output:
                    exporter_3d.export(output_dir=self.model3d_dir, overwrite=True)
                    model_name = exporter_3d.output.name
                    step_file = self._model_file(model_name, "step")
                    if os.path.isfile(step_file):
                        with open(step_file, "rb") as fh:
                            step_bytes = fh.read()
                        step_bytes = self._bake_step_transform(
                            step_bytes,
                            getattr(ee_model, "translation", None),
                            getattr(ee_model, "rotation", None),
                        )
                        with open(step_file, "wb") as fh:
                            fh.write(step_bytes)
                    model_ext = (
                        "step"
                        if os.path.isfile(self._model_file(model_name, "step"))
                        else "wrl"
                    )
                    res.model3d_name = model_name
                    res.model3d_ext = model_ext
                    res.messages.append(
                        f"3D 模型已保存: {model_name}.{model_ext}"
                        + ("（STEP）" if model_ext == "step" else "（无 STEP，回退 WRL）")
                    )
                else:
                    res.messages.append("该元件暂无 3D 模型")
            except Exception as exc:
                res.messages.append(f"3D 模型下载失败（不影响符号/封装）: {exc}")
        elif footprint and fp_data is not None:
            # No fresh download: only reference a model that is already cached.
            cached_name = getattr(getattr(fp_data, "model_3d", None), "name", "")
            if cached_name:
                if os.path.isfile(self._model_file(cached_name, "step")):
                    model_name, model_ext = cached_name, "step"
                elif os.path.isfile(self._model_file(cached_name, "wrl")):
                    model_name, model_ext = cached_name, "wrl"

        if footprint and fp_data is not None:
            model_3d_path = self.model3d_dir.replace("\\", "/") if model_name else ""
            fp_file = os.path.join(self.footprint_lib_path, f"{fp_data.info.name}.kicad_mod")
            ExporterFootprintKicad(footprint=fp_data).export(
                footprint_full_path=fp_file,
                model_3d_path=model_3d_path,
                model_3d_extension=model_ext or "step",
            )
            res.footprint_name = fp_data.info.name
            res.footprint_path = fp_file
            if model_name:
                res.model3d_name = model_name
                res.model3d_ext = model_ext or "step"
            res.messages.append(f"封装已保存: {res.footprint_lib_id}")
            upgrade_note = self._upgrade_footprint_lib()
            if upgrade_note:
                res.messages.append(upgrade_note)
            if model_name and model_ext == "step":
                self._patch_footprint_to_step(fp_file, model_name)

        return res
