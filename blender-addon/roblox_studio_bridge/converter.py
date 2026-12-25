"""Roblox Studio Model & Multi-Car Fleet -> Blender (.blend) & Multi-Object (.obj) Converter.

Fixes Roblox Studio's default OBJ export (which writes only `g` group tags and
zero `o` object tags, flattens the entire Model hierarchy, loses per-part pivots,
and writes broken MTL `Ke 1 1 1` emission) into:
  1. Clean per-vehicle `.blend` scenes with EVERY BasePart as its own separate
     Mesh object, nested inside exact Blender Collections mirroring the Roblox
     Explorer tree, with true per-part CFrame origins/pivots and clean PBR
     materials (while preserving original textures on TextureID / Decal parts).
  2. Fixed universal multi-object `*_Split.obj` + cleaned `*_Split.mtl` using
     proper `o` object headers so ANY 3D app imports separate parts by default.
  3. Multi-Car Batch Splitting (`roblox_blender_batch_v2`): export 2-50 cars
     from Roblox Studio in ONE Save dialog, and automatically split + build
     individual centered, grounded `<CarSlug>/<CarSlug>.blend` & `*_Split.obj`
     files for every vehicle!

Usage (pure Python — split/fix single or batch OBJ without Blender):
    python tools/roblox_obj_to_blend.py --split-only --obj fleet.obj [--manifest fleet.rbxexport.json]

Usage (inside Blender headless — single car, multi-car batch, or whole folder):
    blender -b --python tools/roblox_obj_to_blend.py -- --obj car.obj
    blender -b --python tools/roblox_obj_to_blend.py -- --obj fleet_batch.obj --manifest fleet_batch.rbxexport.json
    blender -b --python tools/roblox_obj_to_blend.py -- --batch-dir D:\\Exports\\RobloxCars
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import urllib.request
from typing import Any, Dict, List, Optional, Set, Tuple


STUD_TO_METER = 0.28
CAR_RXP_ID_RE = re.compile(r"^car(\d{2,3})rxp(\d{4,5})", re.IGNORECASE)
RXP_ID_RE = re.compile(r"^rxp(\d{4,5})", re.IGNORECASE)
Q9Q_SPLIT_RE = re.compile(r"q9q", re.IGNORECASE)
ASSET_ID_RE = re.compile(r"(\d{5,})")


def extract_asset_id(uri: Optional[str]) -> str:
    if not uri or not isinstance(uri, str):
        return ""
    m = ASSET_ID_RE.search(uri)
    return m.group(1) if m else ""


def fetch_highres_roblox_textures(
    manifest: Optional[Dict[str, Any]],
    out_dir: str,
    size: str = "700x700",
) -> Dict[str, str]:
    """Downloads crisp official Roblox CDN PNGs (700px max side, exact aspect ratio, full RGBA)
    for all MeshPart.TextureID / visible Decal / SurfaceAppearance asset IDs in the manifest.
    Uses Roblox's documented public thumbnails.roblox.com/v1/assets API.
    """
    if not manifest:
        return {}

    asset_ids: Set[str] = set()
    parts_iter: List[Dict[str, Any]] = []
    if is_batch_manifest(manifest):
        for car in manifest.get("cars") or []:
            parts_iter.extend(car.get("parts") or [])
    else:
        parts_iter = list(manifest.get("parts") or [])

    for part in parts_iter:
        tid = extract_asset_id(part.get("textureId"))
        if tid:
            asset_ids.add(tid)
        for dec in part.get("decals") or []:
            if float(dec.get("transparency") or 0.0) < 0.99:
                did = extract_asset_id(dec.get("texture"))
                if did:
                    asset_ids.add(did)
        sa = part.get("surfaceAppearance")
        if isinstance(sa, dict):
            for k in ("colorMap", "normalMap", "roughnessMap", "metalnessMap"):
                sid = extract_asset_id(sa.get(k))
                if sid:
                    asset_ids.add(sid)

    if not asset_ids:
        return {}

    tex_dir = os.path.join(out_dir, "textures_hd")
    os.makedirs(tex_dir, exist_ok=True)

    resolved: Dict[str, str] = {}
    to_fetch: List[str] = []
    for aid in sorted(asset_ids):
        cached = os.path.join(tex_dir, f"rbx_{aid}.png")
        if os.path.isfile(cached) and os.path.getsize(cached) > 100:
            resolved[aid] = cached
        else:
            to_fetch.append(aid)

    # Batch query Roblox public thumbnails API (up to 50 IDs per request, retry Pending up to 3x!)
    import time

    pending = list(to_fetch)
    for attempt in range(3):
        if not pending:
            break
        if attempt > 0:
            time.sleep(1.5)
        next_pending: List[str] = []
        for i in range(0, len(pending), 50):
            batch = pending[i : i + 50]
            api_url = (
                f"https://thumbnails.roblox.com/v1/assets?assetIds={','.join(batch)}"
                f"&size={size}&format=Png&isCircular=false"
            )
            try:
                req = urllib.request.Request(api_url, headers={"User-Agent": "RobloxBlenderExporter/2.2"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except Exception:
                continue

            for item in data.get("data") or []:
                tid = str(item.get("targetId") or "")
                state = str(item.get("state") or "")
                if state == "Pending":
                    next_pending.append(tid)
                    continue
                if state != "Completed":
                    continue
                img_url = str(item.get("imageUrl") or "")
                if not tid or not img_url:
                    continue
                dst = os.path.join(tex_dir, f"rbx_{tid}.png")
                try:
                    ireq = urllib.request.Request(img_url, headers={"User-Agent": "RobloxBlenderExporter/2.2"})
                    with urllib.request.urlopen(ireq, timeout=15) as iresp:
                        raw = iresp.read()
                    if raw[:8] == b"\x89PNG\r\n\x1a\n":
                        with open(dst, "wb") as fh:
                            fh.write(raw)
                        resolved[tid] = dst
                except Exception:
                    continue
        pending = next_pending

    return resolved


def parse_mtl_materials(obj_path: str) -> Dict[str, Dict[str, Any]]:
    """Parses all `newmtl` blocks from the OBJ's sibling/referenced .mtl file.
    Roblox Studio writes exact linear RGB `Kd`, specular `Ks`, opacity `d`, and map paths."""
    src_dir = os.path.dirname(os.path.abspath(obj_path))
    mtl_path = os.path.splitext(obj_path)[0] + ".mtl"
    if not os.path.isfile(mtl_path) and os.path.isfile(obj_path):
        try:
            with open(obj_path, "r", encoding="utf-8", errors="ignore") as fh:
                for _ in range(40):
                    ln = fh.readline()
                    if not ln:
                        break
                    if ln.startswith("mtllib "):
                        cand = os.path.join(src_dir, ln[7:].strip())
                        if os.path.isfile(cand):
                            mtl_path = cand
                        break
        except OSError:
            pass
    if not os.path.isfile(mtl_path):
        return {}

    def _parse_rgb(vals: str) -> Tuple[float, float, float]:
        parts = vals.split()
        if len(parts) >= 3:
            try:
                return (float(parts[0]), float(parts[1]), float(parts[2]))
            except ValueError:
                pass
        return (1.0, 1.0, 1.0)

    mtls: Dict[str, Dict[str, Any]] = {}
    cur_name = ""
    cur: Optional[Dict[str, Any]] = None
    with open(mtl_path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("newmtl "):
                cur_name = s[7:].strip()
                cur = {
                    "name": cur_name,
                    "kd": None,
                    "ks": None,
                    "ke": None,
                    "d": 1.0,
                    "map_kd": "",
                    "map_bump": "",
                    "map_ks": "",
                }
                mtls[cur_name] = cur
            elif cur is not None:
                if s.startswith("Kd "):
                    cur["kd"] = _parse_rgb(s[3:])
                elif s.startswith("Ks "):
                    cur["ks"] = _parse_rgb(s[3:])
                elif s.startswith("Ke "):
                    cur["ke"] = _parse_rgb(s[3:])
                elif s.startswith("d "):
                    try:
                        cur["d"] = float(s.split()[1])
                    except (IndexError, ValueError):
                        pass
                elif s.startswith("map_Kd "):
                    cur["map_kd"] = s[7:].strip()
                elif s.startswith("map_Bump ") or s.startswith("bump "):
                    cur["map_bump"] = s.split(None, 1)[1].strip()
                elif s.startswith("map_Ks "):
                    cur["map_ks"] = s[7:].strip()
    return mtls


def parse_mtl_zero_alpha_materials(obj_path: str) -> Set[str]:
    """Finds materials written with `d 0` in Studio's .mtl (disabled Transparency=1 decals)."""
    mtls = parse_mtl_materials(obj_path)
    return {name for name, info in mtls.items() if float(info.get("d", 1.0)) <= 0.001}

_CYRILLIC_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Е": "E", "Ё": "E",
    "Ж": "Zh", "З": "Z", "И": "I", "Й": "Y", "К": "K", "Л": "L", "М": "M",
    "Н": "N", "О": "O", "П": "P", "Р": "R", "С": "S", "Т": "T", "У": "U",
    "Ф": "F", "Х": "H", "Ц": "Ts", "Ч": "Ch", "Ш": "Sh", "Щ": "Sch",
    "Ъ": "", "Ы": "Y", "Ь": "", "Э": "E", "Ю": "Yu", "Я": "Ya",
}


def transliterate_ascii(text: str) -> str:
    return "".join(_CYRILLIC_MAP.get(ch, ch) for ch in text)


def sanitize_filename(name: str) -> str:
    ascii_name = transliterate_ascii(name.strip())
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_name)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._-")
    return cleaned or "RobloxModel"


def sanitize_obj_token(name: str) -> str:
    ascii_name = transliterate_ascii(name.strip())
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", ascii_name)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or "Part"


def srgb_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, c))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def is_batch_manifest(manifest: Optional[Dict[str, Any]]) -> bool:
    return bool(
        isinstance(manifest, dict)
        and (manifest.get("format") == "roblox_blender_batch_v2" or isinstance(manifest.get("cars"), list))
    )


def load_manifest(manifest_path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not manifest_path or not os.path.isfile(manifest_path):
        return None
    low = manifest_path.lower()
    if low.endswith(".rbxmx"):
        import xml.etree.ElementTree as ET

        try:
            tree = ET.parse(manifest_path)
            root = tree.getroot()
            for elem in root.iter():
                if elem.tag in ("string", "ProtectedString") and elem.attrib.get("name") in ("Value", "Source"):
                    txt = (elem.text or "").strip()
                    if txt.startswith("{") and ('"parts"' in txt or '"cars"' in txt):
                        data = json.loads(txt)
                        if isinstance(data, dict) and ("parts" in data or "cars" in data):
                            return data
        except Exception:
            return None
        return None
    with open(manifest_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict) and ("parts" in data or "cars" in data):
        return data
    return None


def find_sidecar_manifest(obj_path: str) -> Optional[str]:
    base, _ = os.path.splitext(obj_path)
    parent = os.path.dirname(obj_path)
    stem = os.path.basename(base)
    slug = sanitize_filename(stem)
    candidates = [
        f"{base}.rbxbatch.json",
        f"{base}.rbxexport.json",
        f"{base}.manifest.json",
        f"{base}.json",
        f"{base}_Manifest.rbxmx",
        f"{base}.rbxmx",
        os.path.join(parent, f"{slug}.rbxbatch.json"),
        os.path.join(parent, f"{slug}.rbxexport.json"),
        os.path.join(parent, f"{slug}_Manifest.rbxmx"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return None


def is_valid_blend_file(blend_path: str) -> bool:
    """Returns True if blend_path exists, is not mid-save (.blend@), and has a valid Blender header."""
    if not blend_path or not os.path.isfile(blend_path):
        return False
    if os.path.exists(blend_path + "@"):
        return False
    try:
        if os.path.getsize(blend_path) < 512:
            return False
        with open(blend_path, "rb") as fh:
            hdr = fh.read(16)
    except OSError:
        return False
    return hdr.startswith(b"BLENDER") or hdr.startswith(b"\x1f\x8b") or hdr.startswith(b"\x28\xb5\x2f\xfd")


def is_roblox_obj_file(obj_path: str) -> bool:
    """Detects whether an .obj file came from Roblox Studio (or has a Roblox exporter manifest)."""
    if not obj_path or not os.path.isfile(obj_path):
        return False
    if find_sidecar_manifest(obj_path):
        return True
    try:
        with open(obj_path, "r", encoding="utf-8", errors="ignore") as fh:
            for _ in range(120):
                line = fh.readline()
                if not line:
                    break
                low = line.lower()
                if "roblox" in low or "rxp" in low and (low.startswith("g ") or low.startswith("o ")):
                    return True
    except OSError:
        pass
    return False


def find_matching_blend_for_obj(obj_path: str) -> Optional[str]:
    """Finds the companion .blend file generated for obj_path (handles *_Split.obj, batch folders,
    manifest rootName, and single-car folder exports)."""
    if not obj_path:
        return None
    abs_obj = os.path.abspath(obj_path)
    parent = os.path.dirname(abs_obj)
    stem = os.path.splitext(os.path.basename(abs_obj))[0]
    clean_stem = re.sub(r"(_Split|_Import)$", "", stem, flags=re.IGNORECASE)

    candidates: List[str] = [
        os.path.join(parent, f"{clean_stem}.blend"),
        os.path.join(parent, f"{stem}.blend"),
        os.path.join(parent, clean_stem, f"{clean_stem}.blend"),
    ]

    sidecar = find_sidecar_manifest(abs_obj) or find_sidecar_manifest(os.path.join(parent, f"{clean_stem}.obj"))
    if sidecar:
        mf = load_manifest(sidecar)
        if isinstance(mf, dict):
            if is_batch_manifest(mf):
                bname = sanitize_filename(str(mf.get("batchName") or f"Fleet_{len(mf.get('cars') or [])}_Cars"))
                candidates.append(os.path.join(parent, f"{bname}.blend"))
                for car in mf.get("cars") or []:
                    cslug = sanitize_filename(str(car.get("rootName") or ""))
                    if cslug:
                        candidates.append(os.path.join(parent, cslug, f"{cslug}.blend"))
            else:
                rname = sanitize_filename(str(mf.get("rootName") or ""))
                if rname:
                    candidates.append(os.path.join(parent, f"{rname}.blend"))
                    candidates.append(os.path.join(parent, rname, f"{rname}.blend"))

    seen: Set[str] = set()
    for cand in candidates:
        norm = os.path.normcase(os.path.abspath(cand))
        if norm in seen:
            continue
        seen.add(norm)
        if is_valid_blend_file(cand):
            return os.path.abspath(cand)

    # Fallback: if this is a Roblox OBJ inside a dedicated folder containing exactly 1 valid .blend
    # created at or after the OBJ (e.g. ca.obj + Toyota_Camry_2.5_FSB.blend), return it!
    if os.path.isdir(parent) and is_roblox_obj_file(abs_obj):
        try:
            obj_mtime = os.path.getmtime(abs_obj)
            blends = [
                os.path.join(parent, name)
                for name in os.listdir(parent)
                if name.lower().endswith(".blend")
            ]
            valid_blends = [
                b for b in blends
                if is_valid_blend_file(b) and os.path.getmtime(b) >= obj_mtime - 15.0
            ]
            if len(valid_blends) == 1:
                return os.path.abspath(valid_blends[0])
        except OSError:
            pass
    return None


def build_manifest_index(manifest: Optional[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    index: Dict[int, Dict[str, Any]] = {}
    if not manifest:
        return index
    for part in manifest.get("parts", []):
        idx = part.get("index")
        if isinstance(idx, int):
            index[idx] = part
        elif isinstance(part.get("id"), str):
            m = RXP_ID_RE.match(part["id"])
            if m:
                index[int(m.group(1))] = part
    return index


def resolve_group_metadata(
    raw_name: str,
    manifest: Optional[Dict[str, Any]],
    manifest_index: Dict[int, Dict[str, Any]],
    fallback_root: str,
) -> Tuple[List[str], str, Optional[Dict[str, Any]]]:
    """Resolves a Studio OBJ group name into (collection_path, part_name, manifest_record)."""
    base_name = re.sub(r"\.\d{3}$", "", raw_name.strip())

    # 1. Exact manifest lookup via CarCCRxpNNNN or RxpNNNN token
    mc = CAR_RXP_ID_RE.match(base_name)
    if mc:
        idx = int(mc.group(2))
        rec = manifest_index.get(idx)
        if rec is not None:
            path = list(rec.get("path") or [(manifest or {}).get("rootName") or fallback_root])
            part_name = str(rec.get("name") or f"Part_{idx:04d}")
            return path, part_name, rec

    m = RXP_ID_RE.match(base_name)
    if m:
        idx = int(m.group(1))
        rec = manifest_index.get(idx)
        if rec is not None:
            path = list(rec.get("path") or [(manifest or {}).get("rootName") or fallback_root])
            part_name = str(rec.get("name") or f"Part_{idx:04d}")
            return path, part_name, rec

    # 2. Zero-manifest fallback: decode q9q-delimited path encoded by RobloxBlenderExporter plugin
    if Q9Q_SPLIT_RE.search(base_name):
        tokens = [t for t in Q9Q_SPLIT_RE.split(base_name) if t]
        if tokens and (RXP_ID_RE.match(tokens[0]) or CAR_RXP_ID_RE.match(tokens[0])):
            tokens = tokens[1:]
        if tokens:
            last = re.sub(r"(\d+)$", "", tokens[-1]) or tokens[-1]
            tokens[-1] = last
            pretty = [t[:1].upper() + t[1:] for t in tokens]
            if len(pretty) >= 2:
                return [fallback_root] + pretty[:-1], pretty[-1], None
            return [fallback_root], pretty[0], None

    # 3. Raw Roblox Studio OBJ fallback (no plugin used)
    clean_part = re.sub(r"(\d+)$", r"_\1", base_name)
    return [fallback_root], clean_part or "Part", None


def _png_file_is_plastic_strip(png_path: str) -> bool:
    """Fast 24-byte PNG header check for Roblox Studio's 128x2048 / 256x4096 procedural plastic strip."""
    if not png_path or not os.path.isfile(png_path):
        return False
    try:
        import struct

        with open(png_path, "rb") as fh:
            hdr = fh.read(24)
        if len(hdr) == 24 and hdr[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", hdr[16:24])
            return (w == 128 and h == 2048) or (w == 256 and h == 4096)
    except OSError:
        pass
    return False


def rewrite_fixed_mtl(
    src_mtl_path: str,
    dst_mtl_path: str,
    neon_mtl_names: Optional[Set[str]] = None,
    opaque_mtl_names: Optional[Set[str]] = None,
    allowed_mtl_names: Optional[Set[str]] = None,
) -> bool:
    """Cleans Roblox Studio's .mtl file (removes 'Material Color', strips 128x2048 plastic strips
    so Kd colors show accurately, fixes Ke 1 1 1, filters per-car if given)."""
    if not os.path.isfile(src_mtl_path):
        return False

    neon_set = neon_mtl_names or set()
    opaque_set = opaque_mtl_names or set()
    src_dir = os.path.dirname(os.path.abspath(src_mtl_path))
    dst_dir = os.path.dirname(os.path.abspath(dst_mtl_path))
    os.makedirs(dst_dir, exist_ok=True)
    same_dir = os.path.normcase(src_dir) == os.path.normcase(dst_dir)

    out_lines: List[str] = []
    cur_mtl = ""
    keep_block = True
    strip_cache: Dict[str, bool] = {}

    with open(src_mtl_path, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            stripped = raw_line.strip()
            if stripped.startswith("newmtl "):
                cur_mtl = stripped[7:].strip()
                keep_block = (allowed_mtl_names is None) or (cur_mtl in allowed_mtl_names)
                if keep_block:
                    out_lines.append(raw_line)
                continue

            if not keep_block:
                continue
            if stripped == "Material Color":
                continue
            if stripped.startswith("Ke ") and cur_mtl not in neon_set:
                out_lines.append("Ke 0 0 0\n")
                continue
            if stripped.startswith("map_d ") and cur_mtl in opaque_set:
                continue

            if (
                stripped.startswith("map_Kd ")
                or stripped.startswith("map_Ka ")
                or stripped.startswith("map_Bump ")
                or stripped.startswith("map_d ")
            ):
                parts = stripped.split(None, 1)
                if len(parts) == 2:
                    tex_rel = parts[1].strip()
                    src_tex = os.path.join(src_dir, tex_rel)
                    is_strip = strip_cache.get(src_tex)
                    if is_strip is None:
                        is_strip = _png_file_is_plastic_strip(src_tex)
                        strip_cache[src_tex] = is_strip
                    if is_strip:
                        # Drop Roblox's 128x2048 white plastic strip so Kd tint is never overwritten
                        continue
                    if not same_dir:
                        dst_tex = os.path.join(dst_dir, os.path.basename(tex_rel))
                        if os.path.isfile(src_tex) and not os.path.isfile(dst_tex):
                            shutil.copy2(src_tex, dst_tex)
                        out_lines.append(f"{parts[0]} {os.path.basename(tex_rel)}\n")
                        continue

            out_lines.append(raw_line)

    with open(dst_mtl_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(out_lines)
    return True


def rewrite_split_obj(
    src_obj_path: str,
    dst_obj_path: str,
    manifest: Optional[Dict[str, Any]] = None,
    scale: float = 1.0,
) -> Dict[str, Any]:
    """Converts a single-model Roblox Studio OBJ into a universal multi-object OBJ with proper `o` headers."""
    src_dir = os.path.dirname(os.path.abspath(src_obj_path))
    dst_dir = os.path.dirname(os.path.abspath(dst_obj_path))
    os.makedirs(dst_dir, exist_ok=True)

    fallback_root = sanitize_filename(os.path.splitext(os.path.basename(src_obj_path))[0])
    manifest_index = build_manifest_index(manifest)

    dst_stem = os.path.splitext(os.path.basename(dst_obj_path))[0]
    dst_mtl_name = f"{dst_stem}.mtl"
    dst_mtl_path = os.path.join(dst_dir, dst_mtl_name)

    used_obj_names: Dict[str, int] = {}
    src_mtl_name: Optional[str] = None
    neon_mtls: Set[str] = set()
    opaque_mtls: Set[str] = set()
    zero_alpha_mtls = parse_mtl_zero_alpha_materials(src_obj_path)
    object_count = 0
    vertex_count = 0
    face_count = 0

    # Buffer each `g` group block so we can inspect its actual `usemtl` before emitting faces!
    cur_header_lines: List[str] = []
    cur_body_lines: List[str] = []
    cur_is_secondary = False
    cur_has_visible_decals = False
    cur_mtl_is_zero = False
    cur_record: Optional[Dict[str, Any]] = None
    in_group = False

    def flush_group(fout: Any) -> None:
        nonlocal object_count, face_count
        if not in_group:
            return
        if cur_is_secondary and cur_mtl_is_zero and not cur_has_visible_decals:
            # Keep v/vt/vn lines so global OBJ vertex indices stay 100% aligned,
            # but omit the disabled `o`/`g`/`usemtl`/`f` ghost decal object!
            for ln in cur_body_lines:
                if ln.startswith(("v ", "vt ", "vn ")):
                    fout.write(ln)
            return
        for ln in cur_header_lines:
            fout.write(ln)
        object_count += 1
        for ln in cur_body_lines:
            fout.write(ln)
            if ln.startswith("f "):
                face_count += 1

    with open(src_obj_path, "r", encoding="utf-8", errors="replace") as fin, open(
        dst_obj_path, "w", encoding="utf-8", newline="\n"
    ) as fout:
        fout.write("# Exported & Split by Roblox -> Blender Hierarchy Exporter\n")
        fout.write("# Every Roblox BasePart has its own `o` object header and `g` hierarchy path.\n")

        for raw_line in fin:
            if raw_line.startswith("mtllib "):
                src_mtl_name = raw_line[7:].strip()
                fout.write(f"mtllib {dst_mtl_name}\n")
                continue

            if raw_line.startswith("g "):
                flush_group(fout)
                in_group = True
                cur_header_lines = []
                cur_body_lines = []
                cur_mtl_is_zero = False

                raw_group = raw_line[2:].strip()
                col_path, part_name, rec = resolve_group_metadata(
                    raw_group, manifest, manifest_index, fallback_root
                )
                cur_record = rec
                tok_low = str((rec or {}).get("token") or "").lower()
                cur_is_secondary = False
                if tok_low and raw_group.lower().startswith(tok_low):
                    suf = raw_group[len(tok_low) :]
                    if suf.isdigit() and int(suf) >= 2:
                        cur_is_secondary = True
                visible_decals = [
                    d for d in ((rec or {}).get("decals") or []) if float(d.get("transparency") or 0.0) < 0.99
                ]
                cur_has_visible_decals = len(visible_decals) > 0

                hier_tokens = [sanitize_obj_token(p) for p in col_path]
                part_tok = sanitize_obj_token(part_name)
                base_path_key = "/".join(hier_tokens + [part_tok])
                count = used_obj_names.get(base_path_key, 0) + 1
                used_obj_names[base_path_key] = count
                unique_obj_name = base_path_key if count == 1 else f"{base_path_key}_{count:02d}"
                group_path_name = "/".join(hier_tokens)

                cur_header_lines.append(f"o {unique_obj_name}\n")
                cur_header_lines.append(f"g {group_path_name}\n")
                continue

            if raw_line.startswith("o "):
                continue

            if raw_line.startswith("usemtl "):
                mtl_name = raw_line[7:].strip()
                if mtl_name in zero_alpha_mtls:
                    cur_mtl_is_zero = True
                if cur_record is not None:
                    mat_name = str(cur_record.get("material") or "")
                    trans = float(cur_record.get("transparency") or 0.0)
                    if mat_name == "Neon":
                        neon_mtls.add(mtl_name)
                    if trans <= 0.02 and mat_name not in ("Glass", "Ice"):
                        opaque_mtls.add(mtl_name)
                if in_group:
                    cur_body_lines.append(raw_line)
                else:
                    fout.write(raw_line)
                continue

            if scale != 1.0 and raw_line.startswith("v "):
                parts = raw_line.split()
                if len(parts) >= 4:
                    vx = float(parts[1]) * scale
                    vy = float(parts[2]) * scale
                    vz = float(parts[3]) * scale
                    scaled_line = f"v {vx:.6f} {vy:.6f} {vz:.6f}\n"
                    vertex_count += 1
                    if in_group:
                        cur_body_lines.append(scaled_line)
                    else:
                        fout.write(scaled_line)
                    continue

            if raw_line.startswith("v "):
                vertex_count += 1

            if in_group:
                cur_body_lines.append(raw_line)
            else:
                fout.write(raw_line)

        flush_group(fout)

    mtl_written = False
    if src_mtl_name:
        src_mtl_path = os.path.join(src_dir, src_mtl_name)
        mtl_written = rewrite_fixed_mtl(src_mtl_path, dst_mtl_path, neon_mtls, opaque_mtls)

    return {
        "dst_obj": dst_obj_path,
        "dst_mtl": dst_mtl_path if mtl_written else None,
        "objects": object_count,
        "vertices": vertex_count,
        "faces": face_count,
        "scale": scale,
    }


def _remap_face_token(
    tok: str,
    g_v_total: int,
    g_vt_total: int,
    g_vn_total: int,
    v_map: Dict[int, int],
    vt_map: Dict[int, int],
    vn_map: Dict[int, int],
) -> str:
    parts = tok.split("/")
    out: List[str] = []
    maps = (v_map, vt_map, vn_map)
    totals = (g_v_total, g_vt_total, g_vn_total)
    for i, raw_idx in enumerate(parts):
        if not raw_idx:
            out.append("")
            continue
        idx = int(raw_idx)
        if idx < 0:
            idx = totals[i] + 1 + idx
        mapped = maps[i].get(idx)
        out.append(str(mapped) if mapped is not None else raw_idx)
    return "/".join(out)


def split_batch_obj_per_car(
    batch_obj_path: str,
    batch_manifest: Dict[str, Any],
    out_root_dir: str,
    scale_override: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Streams a single multi-car Roblox Studio OBJ into separate centered per-car folders.

    Each car `c` gets its own subfolder `<out_root_dir>/<CarSlug>/` containing:
      - `<CarSlug>_Raw.obj` (canonical studs, shifted by `-batchOffset` back to origin, exact tokens for Blender)
      - `<CarSlug>_Split.obj` + `<CarSlug>_Split.mtl` (universal multi-object OBJ with `o` headers, scaled)
      - `<CarSlug>.rbxexport.json` (car's standalone v1 manifest)
      - Copied textures referenced by that car's materials
    """
    src_dir = os.path.dirname(os.path.abspath(batch_obj_path))
    os.makedirs(out_root_dir, exist_ok=True)

    batch_opts = batch_manifest.get("options") or {}
    if scale_override is not None and scale_override > 0:
        split_scale = float(scale_override)
    elif batch_opts.get("unitMode") == "studs":
        split_scale = 1.0
    elif batch_opts.get("scale") is not None:
        split_scale = float(batch_opts["scale"])
    else:
        split_scale = STUD_TO_METER

    cars_list = batch_manifest.get("cars") or []
    if not cars_list:
        raise ValueError("Batch manifest contains zero cars.")

    # Prepare per-car writers & index remapping tables
    car_states: Dict[int, Dict[str, Any]] = {}
    used_slugs: Dict[str, int] = {}

    for car in cars_list:
        c_idx = int(car["carIndex"])
        root_name = str(car.get("rootName") or f"Vehicle_{c_idx:02d}")
        base_slug = sanitize_filename(str(car.get("slug") or root_name))
        dup = used_slugs.get(base_slug, 0) + 1
        used_slugs[base_slug] = dup
        slug = base_slug if dup == 1 else f"{base_slug}_{dup:02d}"

        car_dir = os.path.join(out_root_dir, slug)
        os.makedirs(car_dir, exist_ok=True)

        offset = car.get("batchOffset") or [0.0, 0.0, 0.0]
        ox, oy, oz = float(offset[0]), float(offset[1]), float(offset[2])

        # Write standalone per-car v1 manifest (preserving exact original collections list too!)
        single_manifest = {
            "format": "roblox_blender_export_v1",
            "rootName": root_name,
            "slug": slug,
            "partCount": len(car.get("parts") or []),
            "options": dict(batch_opts),
            "collections": car.get("collections") or [],
            "parts": car.get("parts") or [],
        }
        manifest_path = os.path.join(car_dir, f"{slug}.rbxexport.json")
        with open(manifest_path, "w", encoding="utf-8", newline="\n") as mfh:
            json.dump(single_manifest, mfh, indent=2)

        raw_obj_path = os.path.join(car_dir, f"{slug}_Import.obj")
        split_obj_path = os.path.join(car_dir, f"{slug}_Split.obj")
        mtl_name = f"{slug}.mtl"

        raw_fh = open(raw_obj_path, "w", encoding="utf-8", newline="\n")
        split_fh = open(split_obj_path, "w", encoding="utf-8", newline="\n")
        raw_fh.write(f"# Car {c_idx}: {root_name} (centered import OBJ)\n")
        raw_fh.write(f"mtllib {mtl_name}\n")
        split_fh.write(f"# Car {c_idx}: {root_name} (universal multi-object Split OBJ)\n")
        split_fh.write(f"mtllib {mtl_name}\n")

        car_states[c_idx] = {
            "carIndex": c_idx,
            "rootName": root_name,
            "slug": slug,
            "car_dir": car_dir,
            "offset": (ox, oy, oz),
            "manifest": single_manifest,
            "manifest_index": build_manifest_index(single_manifest),
            "manifest_path": manifest_path,
            "raw_obj_path": raw_obj_path,
            "split_obj_path": split_obj_path,
            "mtl_path": os.path.join(car_dir, mtl_name),
            "raw_fh": raw_fh,
            "split_fh": split_fh,
            "v_map": {},
            "vt_map": {},
            "vn_map": {},
            "local_v": 0,
            "local_vt": 0,
            "local_vn": 0,
            "used_obj_names": {},
            "used_mtls": set(),
            "neon_mtls": set(),
            "opaque_mtls": set(),
            "objects": 0,
            "faces": 0,
        }

    src_mtl_name: Optional[str] = None
    g_v_total = 0
    g_vt_total = 0
    g_vn_total = 0
    cur_state: Optional[Dict[str, Any]] = None
    cur_record: Optional[Dict[str, Any]] = None

    try:
        with open(batch_obj_path, "r", encoding="utf-8", errors="replace") as fin:
            for raw_line in fin:
                if raw_line.startswith("mtllib "):
                    src_mtl_name = raw_line[7:].strip()
                    continue

                if raw_line.startswith("g "):
                    raw_group = raw_line[2:].strip()
                    mc = CAR_RXP_ID_RE.match(raw_group)
                    if mc:
                        c_idx = int(mc.group(1))
                        cur_state = car_states.get(c_idx)
                    else:
                        cur_state = None
                    cur_record = None
                    if cur_state is not None:
                        col_path, part_name, rec = resolve_group_metadata(
                            raw_group,
                            cur_state["manifest"],
                            cur_state["manifest_index"],
                            cur_state["rootName"],
                        )
                        cur_record = rec
                        # Raw import OBJ preserves exact Studio group tag so Blender matches manifest 1:1
                        cur_state["raw_fh"].write(f"g {raw_group}\n")

                        hier_tokens = [sanitize_obj_token(p) for p in col_path]
                        part_tok = sanitize_obj_token(part_name)
                        base_path_key = "/".join(hier_tokens + [part_tok])
                        cnt = cur_state["used_obj_names"].get(base_path_key, 0) + 1
                        cur_state["used_obj_names"][base_path_key] = cnt
                        unique_obj = base_path_key if cnt == 1 else f"{base_path_key}_{cnt:02d}"
                        group_path = "/".join(hier_tokens)

                        cur_state["split_fh"].write(f"o {unique_obj}\n")
                        cur_state["split_fh"].write(f"g {group_path}\n")
                        cur_state["objects"] += 1
                    continue

                if raw_line.startswith("o "):
                    continue

                if raw_line.startswith("v "):
                    g_v_total += 1
                    if cur_state is not None:
                        parts = raw_line.split()
                        if len(parts) >= 4:
                            ox, oy, oz = cur_state["offset"]
                            vx = float(parts[1]) - ox
                            vy = float(parts[2]) - oy
                            vz = float(parts[3]) - oz
                            cur_state["local_v"] += 1
                            cur_state["v_map"][g_v_total] = cur_state["local_v"]
                            cur_state["raw_fh"].write(f"v {vx:.6f} {vy:.6f} {vz:.6f}\n")
                            cur_state["split_fh"].write(
                                f"v {vx * split_scale:.6f} {vy * split_scale:.6f} {vz * split_scale:.6f}\n"
                            )
                    continue

                if raw_line.startswith("vt "):
                    g_vt_total += 1
                    if cur_state is not None:
                        cur_state["local_vt"] += 1
                        cur_state["vt_map"][g_vt_total] = cur_state["local_vt"]
                        cur_state["raw_fh"].write(raw_line)
                        cur_state["split_fh"].write(raw_line)
                    continue

                if raw_line.startswith("vn "):
                    g_vn_total += 1
                    if cur_state is not None:
                        cur_state["local_vn"] += 1
                        cur_state["vn_map"][g_vn_total] = cur_state["local_vn"]
                        cur_state["raw_fh"].write(raw_line)
                        cur_state["split_fh"].write(raw_line)
                    continue

                if raw_line.startswith("usemtl "):
                    if cur_state is not None:
                        mtl_name = raw_line[7:].strip()
                        cur_state["used_mtls"].add(mtl_name)
                        if cur_record is not None:
                            mname = str(cur_record.get("material") or "")
                            tr = float(cur_record.get("transparency") or 0.0)
                            if mname == "Neon":
                                cur_state["neon_mtls"].add(mtl_name)
                            if tr <= 0.02 and mname not in ("Glass", "Ice"):
                                cur_state["opaque_mtls"].add(mtl_name)
                        cur_state["raw_fh"].write(raw_line)
                        cur_state["split_fh"].write(raw_line)
                    continue

                if raw_line.startswith("f "):
                    if cur_state is not None:
                        toks = raw_line.split()[1:]
                        remapped = [
                            _remap_face_token(
                                t,
                                g_v_total,
                                g_vt_total,
                                g_vn_total,
                                cur_state["v_map"],
                                cur_state["vt_map"],
                                cur_state["vn_map"],
                            )
                            for t in toks
                        ]
                        f_line = "f " + " ".join(remapped) + "\n"
                        cur_state["raw_fh"].write(f_line)
                        cur_state["split_fh"].write(f_line)
                        cur_state["faces"] += 1
                    continue

                if raw_line.startswith("s ") and cur_state is not None:
                    cur_state["raw_fh"].write(raw_line)
                    cur_state["split_fh"].write(raw_line)
    finally:
        for st in car_states.values():
            st["raw_fh"].close()
            st["split_fh"].close()

    # Write filtered clean .mtl + copy only textures used by each car
    results: List[Dict[str, Any]] = []
    src_mtl_path = os.path.join(src_dir, src_mtl_name) if src_mtl_name else None
    for c_idx in sorted(car_states.keys()):
        st = car_states[c_idx]
        mtl_ok = False
        if src_mtl_path and os.path.isfile(src_mtl_path) and st["used_mtls"]:
            mtl_ok = rewrite_fixed_mtl(
                src_mtl_path,
                st["mtl_path"],
                neon_mtl_names=st["neon_mtls"],
                opaque_mtl_names=st["opaque_mtls"],
                allowed_mtl_names=st["used_mtls"],
            )
        results.append(
            {
                "carIndex": c_idx,
                "rootName": st["rootName"],
                "slug": st["slug"],
                "car_dir": st["car_dir"],
                "raw_obj_path": st["raw_obj_path"],
                "split_obj_path": st["split_obj_path"],
                "mtl_path": st["mtl_path"] if mtl_ok else None,
                "manifest_path": st["manifest_path"],
                "manifest": st["manifest"],
                "objects": st["objects"],
                "vertices": st["local_v"],
                "faces": st["faces"],
            }
        )
    return results


# ---------------------------------------------------------------------------
# Blender Scene Construction (runs inside Blender 4.x / 5.x)
# ---------------------------------------------------------------------------


def _ensure_collection_path(root_parent: Any, path_segments: List[str], cache: Dict[Tuple[str, ...], Any]) -> Any:
    import bpy

    parent = root_parent
    key: Tuple[str, ...] = ()
    for seg in path_segments:
        clean_seg = seg.strip() or "Group"
        key = key + (clean_seg,)
        col = cache.get(key)
        if col is None:
            col = bpy.data.collections.new(clean_seg)
            parent.children.link(col)
            cache[key] = col
        parent = col
    return parent


def _roblox_cframe_to_blender_matrix(cframe_12: List[float], scale: float) -> Any:
    """Converts Roblox canonical CFrame [x, y, z, r00..r22] to Blender Z-up world Matrix."""
    from mathutils import Matrix, Vector

    x, y, z = float(cframe_12[0]), float(cframe_12[1]), float(cframe_12[2])
    r00, r01, r02 = float(cframe_12[3]), float(cframe_12[4]), float(cframe_12[5])
    r10, r11, r12 = float(cframe_12[6]), float(cframe_12[7]), float(cframe_12[8])
    r20, r21, r22 = float(cframe_12[9]), float(cframe_12[10]), float(cframe_12[11])

    b_mat = Matrix(((1.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0)))
    r_rbx = Matrix(((r00, r01, r02), (r10, r11, r12), (r20, r21, r22)))
    r_bl = b_mat @ r_rbx @ b_mat.transposed()
    p_bl = (b_mat @ Vector((x, y, z))) * float(scale)

    mat4 = r_bl.to_4x4()
    mat4.translation = p_bl
    return mat4


def _set_bsdf_input(bsdf: Any, name: str, value: Any) -> None:
    sock = bsdf.inputs.get(name)
    if sock is not None:
        try:
            sock.default_value = value
        except Exception:
            pass


def _material_pbr_params(
    mat_name: str,
    reflectance: float,
    transparency: float,
    lin_rgb: Optional[Tuple[float, float, float]] = None,
) -> Dict[str, Any]:
    m = (mat_name or "SmoothPlastic").strip()
    is_glass = m in ("Glass", "Ice") or transparency >= 0.15
    if m == "Neon":
        return {"metallic": 0.0, "roughness": 0.18, "coat": 0.0, "transmission": 0.0, "emission_strength": 3.0, "ior": 1.45}
    if is_glass:
        return {
            "metallic": 0.05,
            "roughness": 0.05 if m == "Glass" else 0.08,
            "coat": 0.85,
            "transmission": 0.0,  # Smooth blended alpha avoids EEVEE dither speckles on vehicle windshields
            "emission_strength": 0.0,
            "ior": 1.50,
        }
    if m in ("Metal", "DiamondPlate", "Foil"):
        # Dark metallic automotive paint (e.g. jet-black Metal car bodies) needs clearcoat sheen
        # instead of pure 0.90 metallic (which renders dead flat black with F0 ~ 0.003 in EEVEE).
        max_lin = max(lin_rgb) if lin_rgb is not None else 0.5
        if m in ("Metal", "Foil") and max_lin < 0.05:
            return {
                "metallic": 0.35,
                "roughness": 0.16,
                "coat": 1.0,
                "transmission": 0.0,
                "emission_strength": 0.0,
                "ior": 1.50,
            }
        return {
            "metallic": 0.90,
            "roughness": 0.18 if m == "Foil" else (0.28 if m == "DiamondPlate" else 0.22),
            "coat": 0.20,
            "transmission": 0.0,
            "emission_strength": 0.0,
            "ior": 1.50,
        }
    if m == "CorrodedMetal":
        return {"metallic": 0.70, "roughness": 0.58, "coat": 0.0, "transmission": 0.0, "emission_strength": 0.0, "ior": 1.50}
    if m in ("Concrete", "Slate", "Asphalt", "Rubber", "Basalt", "Rock", "Sandstone", "Pavement"):
        return {"metallic": 0.0, "roughness": 0.82, "coat": 0.0, "transmission": 0.0, "emission_strength": 0.0, "ior": 1.45}
    if m in ("Fabric", "Leather", "Carpet"):
        return {"metallic": 0.0, "roughness": 0.78 if m == "Fabric" else 0.52, "coat": 0.0, "transmission": 0.0, "emission_strength": 0.0, "ior": 1.45}
    if m in ("Wood", "WoodPlanks"):
        return {"metallic": 0.0, "roughness": 0.55, "coat": 0.10, "transmission": 0.0, "emission_strength": 0.0, "ior": 1.48}
    if m == "SmoothPlastic":
        coat = max(0.45, min(1.0, 0.45 + reflectance * 0.55))
        return {
            "metallic": 0.15 if reflectance > 0.1 else 0.08,
            "roughness": max(0.12, 0.24 - reflectance * 0.12),
            "coat": coat,
            "transmission": 0.0,
            "emission_strength": 0.0,
            "ior": 1.48,
        }
    return {"metallic": 0.05, "roughness": 0.45, "coat": min(1.0, reflectance * 0.5), "transmission": 0.0, "emission_strength": 0.0, "ior": 1.46}


def _get_or_create_clean_pbr_material(rec: Dict[str, Any], mat_cache: Dict[str, Any]) -> Any:
    import bpy

    rgb = rec.get("color") or [163, 162, 165]
    r255, g255, b255 = int(round(rgb[0])), int(round(rgb[1])), int(round(rgb[2]))
    rbx_mat = str(rec.get("material") or "SmoothPlastic")
    trans = max(0.0, min(1.0, float(rec.get("transparency") or 0.0)))
    refl = max(0.0, min(1.0, float(rec.get("reflectance") or 0.0)))
    is_helper = bool(rec.get("isHiddenHelper"))

    trans_key = int(round(trans * 100))
    refl_key = int(round(refl * 100))
    key = f"RBX_{rbx_mat}_{r255}_{g255}_{b255}_T{trans_key}_R{refl_key}"
    if key in mat_cache:
        return mat_cache[key]

    mat = bpy.data.materials.get(key)
    if mat is None:
        mat = bpy.data.materials.new(name=key)
    if not mat.use_nodes:
        mat.use_nodes = True

    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        nt.nodes.clear()
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    lin_r = srgb_to_linear(r255 / 255.0)
    lin_g = srgb_to_linear(g255 / 255.0)
    lin_b = srgb_to_linear(b255 / 255.0)
    if trans >= 0.99 and not is_helper:
        alpha = 0.85
    else:
        alpha = max(0.05, 1.0 - trans) if trans < 0.99 else 0.0

    params = _material_pbr_params(
        rbx_mat, refl, 0.15 if (trans >= 0.99 and not is_helper) else trans, lin_rgb=(lin_r, lin_g, lin_b)
    )
    _set_bsdf_input(bsdf, "Base Color", (lin_r, lin_g, lin_b, 1.0))
    _set_bsdf_input(bsdf, "Metallic", params["metallic"])
    _set_bsdf_input(bsdf, "Roughness", params["roughness"])
    _set_bsdf_input(bsdf, "IOR", params["ior"])
    _set_bsdf_input(bsdf, "Coat Weight", params["coat"])
    _set_bsdf_input(bsdf, "Coat Roughness", 0.08)
    _set_bsdf_input(bsdf, "Transmission Weight", params["transmission"])
    _set_bsdf_input(bsdf, "Alpha", alpha)

    if params["emission_strength"] > 0.0:
        _set_bsdf_input(bsdf, "Emission Color", (lin_r, lin_g, lin_b, 1.0))
        _set_bsdf_input(bsdf, "Emission Strength", params["emission_strength"])
    else:
        _set_bsdf_input(bsdf, "Emission Strength", 0.0)

    mat.diffuse_color = (lin_r, lin_g, lin_b, alpha if trans < 0.99 else 0.35)
    mat.roughness = params["roughness"]
    mat.metallic = params["metallic"]
    if alpha < 0.99 and hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"

    mat_cache[key] = mat
    return mat


def _is_roblox_plastic_atlas(img: Any) -> bool:
    """Detects Roblox Studio's built-in 128x2048 procedural plastic/studs texture strip."""
    if img is None:
        return False
    w, h = img.size[0], img.size[1]
    return (w == 128 and h == 2048) or (w == 256 and h == 4096)


def _material_uses_only_plastic_atlas(mat: Any) -> bool:
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return True
    tex_nodes = [n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.image is not None]
    if not tex_nodes:
        return True
    return all(_is_roblox_plastic_atlas(n.image) for n in tex_nodes)


def _inspect_image_stats(img: Any, cache: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Classifies an imported Roblox Studio texture into plastic_strip / builtin_tint_tile / custom_texture
    and measures real alpha + average RGB in ~1 ms via NumPy."""
    default = {
        "kind": "custom_texture",
        "is_flat_white": False,
        "has_alpha": False,
        "mean_rgb": (0.5, 0.5, 0.5),
        "std": 0.2,
        "sat": 0.1,
    }
    if img is None:
        return default
    key = img.filepath or img.name
    if key in cache:
        return cache[key]

    if _is_roblox_plastic_atlas(img):
        res = {
            "kind": "plastic_strip",
            "is_flat_white": False,
            "has_alpha": False,
            "mean_rgb": (0.5, 0.5, 0.5),
            "std": 0.05,
            "sat": 0.0,
        }
        cache[key] = res
        return res

    res = dict(default)
    try:
        w, h = int(img.size[0]), int(img.size[1])
        ch = int(img.channels)
        if w > 0 and h > 0 and ch >= 3:
            import numpy as np

            px = np.empty(w * h * ch, dtype=np.float32)
            img.pixels.foreach_get(px)
            px = px.reshape((-1, ch))
            rgb = px[:, :3]
            mean_rgb = tuple(float(x) for x in rgb.mean(axis=0))
            mean_luma = float(rgb.mean())
            std_val = float(rgb.std())
            sat_val = float((rgb.max(axis=1) - rgb.min(axis=1)).mean())
            has_alpha = False
            if ch >= 4:
                alphas = px[:, 3]
                # Require genuine transparent pixels (< 0.90) so a 1-pixel rounding dip doesn't make opaque parts glass
                has_alpha = bool(alphas.min() < 0.90 and (alphas < 0.95).mean() >= 0.0005)

            is_builtin_tint = (
                mean_luma > (180.0 / 255.0)
                and sat_val < (12.0 / 255.0)
                and std_val < (22.0 / 255.0)
            )
            res = {
                "kind": "builtin_tint_tile" if is_builtin_tint else "custom_texture",
                "is_flat_white": is_builtin_tint and (std_val < (6.0 / 255.0)),
                "has_alpha": has_alpha,
                "mean_rgb": mean_rgb,
                "std": std_val,
                "sat": sat_val,
            }
    except Exception:
        pass

    cache[key] = res
    return res


def _image_has_real_alpha(img: Any, cache: Dict[str, bool]) -> bool:
    """Fast check for whether an image actually contains transparent pixels (alpha < 0.90)."""
    if img is None:
        return False
    key = img.filepath or img.name
    if key in cache:
        return cache[key]
    has_alpha = False
    try:
        if img.channels >= 4 and img.size[0] > 0 and img.size[1] > 0:
            import numpy as np

            px = np.empty(img.size[0] * img.size[1] * 4, dtype=np.float32)
            img.pixels.foreach_get(px)
            alphas = px[3::4]
            has_alpha = bool(alphas.min() < 0.90 and (alphas < 0.95).mean() >= 0.0005)
    except Exception:
        has_alpha = False
    cache[key] = has_alpha
    return has_alpha


def _load_hd_image(filepath: str, colorspace: str, img_cache: Dict[Tuple[str, str], Any]) -> Any:
    import bpy

    norm = os.path.abspath(filepath)
    key = (os.path.normcase(norm), colorspace)
    if key in img_cache:
        return img_cache[key]
    img = bpy.data.images.load(norm, check_existing=True)
    try:
        img.colorspace_settings.name = colorspace
    except Exception:
        pass
    try:
        if not img.packed_file:
            img.pack()
    except Exception:
        pass
    img_cache[key] = img
    return img


def _get_or_create_hd_textured_material(
    rec: Dict[str, Any],
    hd_tex_map: Dict[str, str],
    mat_cache: Dict[str, Any],
    img_cache: Dict[Tuple[str, str], Any],
    alpha_cache: Dict[str, bool],
    decal_rec: Optional[Dict[str, Any]] = None,
) -> Optional[Any]:
    """Builds a clean deduplicated Principled BSDF material using crisp 700px Roblox CDN PNGs."""
    import bpy

    rbx_mat = str(rec.get("material") or "SmoothPlastic")
    trans = max(0.0, min(1.0, float(decal_rec.get("transparency") if decal_rec else (rec.get("transparency") or 0.0))))
    refl = max(0.0, min(1.0, float(rec.get("reflectance") or 0.0)))

    sa = rec.get("surfaceAppearance") if (decal_rec is None and isinstance(rec.get("surfaceAppearance"), dict)) else None
    color_aid = ""
    norm_aid = ""
    rough_aid = ""
    metal_aid = ""

    if decal_rec is not None:
        color_aid = extract_asset_id(decal_rec.get("texture"))
    elif sa is not None:
        color_aid = extract_asset_id(sa.get("colorMap"))
        norm_aid = extract_asset_id(sa.get("normalMap"))
        rough_aid = extract_asset_id(sa.get("roughnessMap"))
        metal_aid = extract_asset_id(sa.get("metalnessMap"))
    else:
        color_aid = extract_asset_id(rec.get("textureId"))

    color_path = hd_tex_map.get(color_aid, "")
    norm_path = hd_tex_map.get(norm_aid, "")
    rough_path = hd_tex_map.get(rough_aid, "")
    metal_path = hd_tex_map.get(metal_aid, "")

    if not any((color_path, norm_path, rough_path, metal_path)):
        return None

    trans_key = int(round(trans * 100))
    key = f"RBX_HD_{color_aid or 'none'}_{norm_aid}_{rbx_mat}_T{trans_key}"
    if key in mat_cache:
        return mat_cache[key]

    mat = bpy.data.materials.get(key)
    if mat is None:
        mat = bpy.data.materials.new(name=key)
    if not mat.use_nodes:
        mat.use_nodes = True

    nt = mat.node_tree
    nt.nodes.clear()
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (200, 0)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (520, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    params = _material_pbr_params(rbx_mat, refl, trans)
    _set_bsdf_input(bsdf, "Metallic", params["metallic"])
    _set_bsdf_input(bsdf, "Roughness", params["roughness"])
    _set_bsdf_input(bsdf, "IOR", params["ior"])
    _set_bsdf_input(bsdf, "Coat Weight", params["coat"])
    _set_bsdf_input(bsdf, "Coat Roughness", 0.08)
    _set_bsdf_input(bsdf, "Emission Strength", params["emission_strength"])

    if color_path:
        img = _load_hd_image(color_path, "sRGB", img_cache)
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = img
        tex.location = (-280, 220)
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        if params["emission_strength"] > 0.0 and bsdf.inputs.get("Emission Color"):
            nt.links.new(tex.outputs["Color"], bsdf.inputs["Emission Color"])

        if _image_has_real_alpha(img, alpha_cache):
            if trans > 0.02:
                mult = nt.nodes.new("ShaderNodeMath")
                mult.operation = "MULTIPLY"
                mult.inputs[1].default_value = max(0.0, 1.0 - trans)
                mult.location = (-20, -60)
                nt.links.new(tex.outputs["Alpha"], mult.inputs[0])
                nt.links.new(mult.outputs["Value"], bsdf.inputs["Alpha"])
            else:
                nt.links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
        elif trans > 0.02 and trans < 0.99:
            _set_bsdf_input(bsdf, "Alpha", max(0.05, 1.0 - trans))
            _set_bsdf_input(bsdf, "Transmission Weight", params["transmission"])
        else:
            _set_bsdf_input(bsdf, "Alpha", 1.0)

    if rough_path:
        r_img = _load_hd_image(rough_path, "Non-Color", img_cache)
        r_tex = nt.nodes.new("ShaderNodeTexImage")
        r_tex.image = r_img
        r_tex.location = (-280, -40)
        nt.links.new(r_tex.outputs["Color"], bsdf.inputs["Roughness"])

    if metal_path:
        m_img = _load_hd_image(metal_path, "Non-Color", img_cache)
        m_tex = nt.nodes.new("ShaderNodeTexImage")
        m_tex.image = m_img
        m_tex.location = (-280, -280)
        nt.links.new(m_tex.outputs["Color"], bsdf.inputs["Metallic"])

    if norm_path:
        n_img = _load_hd_image(norm_path, "Non-Color", img_cache)
        n_tex = nt.nodes.new("ShaderNodeTexImage")
        n_tex.image = n_img
        n_tex.location = (-480, -520)
        nmap = nt.nodes.new("ShaderNodeNormalMap")
        nmap.location = (-120, -520)
        nt.links.new(n_tex.outputs["Color"], nmap.inputs["Color"])
        nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

    mat.roughness = params["roughness"]
    mat.metallic = params["metallic"]
    a_sock = bsdf.inputs.get("Alpha")
    if a_sock is not None and (a_sock.is_linked or a_sock.default_value < 0.99):
        if hasattr(mat, "surface_render_method"):
            mat.surface_render_method = "BLENDED"
    mat_cache[key] = mat
    return mat


_LIGHT_NAME_RE = re.compile(
    r"(light|led|neon|bulb|glow|strobe|flash|brake|headlight|taillight|ind|eye|sr\d|bl\d|rb\d|hl\d)",
    re.IGNORECASE,
)
_WHEEL_NAME_RE = re.compile(r"(wheel|tire|tyre|rubber)", re.IGNORECASE)


def _fix_imported_mtl_material(
    mat: Any,
    rec: Optional[Dict[str, Any]],
    alpha_cache: Optional[Dict[str, bool]] = None,
    mtl_info: Optional[Dict[str, Any]] = None,
    img_stats_cache: Optional[Dict[str, Dict[str, Any]]] = None,
    part_hint: str = "",
) -> None:
    """Upgrades any Studio MTL material (works identically with OR without a manifest!):
    - Strips Roblox's 128x2048 / 256x4096 procedural plastic strips (both diffuse & bump)
      and restores exact linear Kd colors that Blender's wm.obj_import discards.
    - Detects near-white built-in Roblox material tiles (1024x1024 Metal, 512x512 Glass/Foil)
      and tints/replaces them with exact linear Kd instead of turning black cars white!
    - Preserves real custom textures (TextureID / Decal / SurfaceAppearance) untinted,
      sets Non-Color on normals/spec, packs images into the .blend, and infers clean PBR
      (clearcoat dark metal, chrome, smooth BLENDED glass, matte tires, glowing lightbars)."""
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return

    ac = alpha_cache if alpha_cache is not None else {}
    sc = img_stats_cache if img_stats_cache is not None else {}

    # Resolve exact linear Kd color, opacity d, and Ks/Kd ratio from manifest OR .mtl
    kd_rgb: Optional[Tuple[float, float, float]] = None
    ks_rgb: Optional[Tuple[float, float, float]] = None
    ke_rgb: Optional[Tuple[float, float, float]] = None
    mtl_d = 1.0
    if isinstance(mtl_info, dict):
        kd_rgb = mtl_info.get("kd")
        ks_rgb = mtl_info.get("ks")
        ke_rgb = mtl_info.get("ke")
        mtl_d = max(0.0, min(1.0, float(mtl_info.get("d", 1.0))))

    if rec is not None:
        rbx_mat = str(rec.get("material") or "SmoothPlastic")
        trans = max(0.0, min(1.0, float(rec.get("transparency") or 0.0)))
        refl = max(0.0, min(1.0, float(rec.get("reflectance") or 0.0)))
        if kd_rgb is None and rec.get("color"):
            c = rec["color"]
            kd_rgb = (srgb_to_linear(c[0] / 255.0), srgb_to_linear(c[1] / 255.0), srgb_to_linear(c[2] / 255.0))
    else:
        rbx_mat = ""
        trans = max(0.0, min(1.0, 1.0 - mtl_d))
        refl = 0.0

    bc_sock = bsdf.inputs.get("Base Color")
    alpha_sock = bsdf.inputs.get("Alpha")
    norm_sock = bsdf.inputs.get("Normal")
    rough_sock = bsdf.inputs.get("Roughness")
    spec_sock = bsdf.inputs.get("Specular IOR Level") or bsdf.inputs.get("Specular")

    if kd_rgb is None and bc_sock is not None:
        v = bc_sock.default_value
        kd_rgb = (float(v[0]), float(v[1]), float(v[2]))
    if kd_rgb is None:
        kd_rgb = (0.37, 0.37, 0.38)

    # Fix normal/spec colorspaces & remove any 128x2048 plastic bump/normal strips
    for node in list(nt.nodes):
        if node.type == "TEX_IMAGE" and node.image is not None:
            iname = (node.image.name or "").lower()
            is_norm_link = any(
                lk.to_node.type in ("NORMAL_MAP", "BUMP")
                for out_s in node.outputs
                for lk in out_s.links
            )
            if is_norm_link or "_nmap" in iname or "_spec" in iname:
                if _is_roblox_plastic_atlas(node.image):
                    # Remove 128x2048 plastic strip bump link cleanly
                    for out_s in node.outputs:
                        for lk in list(out_s.links):
                            to_n = lk.to_node
                            nt.links.remove(lk)
                            if to_n.type in ("NORMAL_MAP", "BUMP"):
                                for n_out in to_n.outputs:
                                    for n_lk in list(n_out.links):
                                        nt.links.remove(n_lk)
                else:
                    try:
                        node.image.colorspace_settings.name = "Non-Color"
                    except Exception:
                        pass
                    if is_norm_link:
                        for out_s in node.outputs:
                            for lk in out_s.links:
                                if lk.to_node.type in ("NORMAL_MAP", "BUMP"):
                                    s_in = lk.to_node.inputs.get("Strength")
                                    if s_in is not None and s_in.default_value > 0.35:
                                        s_in.default_value = 0.25

    # Inspect Base Color texture node (if any)
    base_tex_node = (
        bc_sock.links[0].from_node
        if (bc_sock is not None and bc_sock.is_linked and bc_sock.links[0].from_node.type == "TEX_IMAGE")
        else None
    )
    tex_kind = "none"
    tex_stats: Dict[str, Any] = {}
    if base_tex_node is not None and base_tex_node.image is not None:
        tex_stats = _inspect_image_stats(base_tex_node.image, sc)
        tex_kind = tex_stats["kind"]

    # Unlink broken Specular / Roughness image maps imported from *_spec.png on built-in tiles
    if tex_kind in ("plastic_strip", "builtin_tint_tile"):
        if spec_sock is not None and spec_sock.is_linked:
            for lk in list(spec_sock.links):
                nt.links.remove(lk)
        if rough_sock is not None and rough_sock.is_linked:
            for lk in list(rough_sock.links):
                nt.links.remove(lk)

    # Restore true Kd color for Roblox built-in strips & near-white built-in material tiles!
    kept_custom_texture = False
    if tex_kind == "plastic_strip":
        if bc_sock is not None:
            for lk in list(bc_sock.links):
                nt.links.remove(lk)
            bc_sock.default_value = (kd_rgb[0], kd_rgb[1], kd_rgb[2], 1.0)
        if alpha_sock is not None:
            for lk in list(alpha_sock.links):
                nt.links.remove(lk)
        base_tex_node = None
    elif tex_kind == "builtin_tint_tile":
        # Neutral near-white Roblox Metal (1024x1024) / Glass / Foil (512x512) tile:
        # Blender's OBJ importer discarded Kd and showed pure white! Restore exact Kd tint!
        if alpha_sock is not None:
            for lk in list(alpha_sock.links):
                nt.links.remove(lk)
        if bc_sock is not None:
            for lk in list(bc_sock.links):
                nt.links.remove(lk)
            if tex_stats.get("is_flat_white", True):
                bc_sock.default_value = (kd_rgb[0], kd_rgb[1], kd_rgb[2], 1.0)
            else:
                mix = nt.nodes.new("ShaderNodeMix")
                mix.data_type = "RGBA"
                mix.blend_type = "MULTIPLY"
                mix.clamp_factor = True
                mix.location = (0, 200)
                mix.inputs[0].default_value = 1.0
                mix.inputs[7].default_value = (kd_rgb[0], kd_rgb[1], kd_rgb[2], 1.0)
                nt.links.new(base_tex_node.outputs["Color"], mix.inputs[6])
                nt.links.new(mix.outputs[2], bc_sock)
        base_tex_node = None
    elif tex_kind == "custom_texture":
        kept_custom_texture = True
    else:
        if bc_sock is not None and not bc_sock.is_linked:
            bc_sock.default_value = (kd_rgb[0], kd_rgb[1], kd_rgb[2], 1.0)

    # Infer PBR material class from Ks/Kd + d + Ke + part/material name when manifest is absent
    max_kd = max(kd_rgb)
    max_ks = max(ks_rgb) if ks_rgb is not None else 0.0
    ks_ratio = (max_ks / max_kd) if max_kd > 1e-5 else 0.0
    has_ke = bool(ke_rgb is not None and max(ke_rgb) > 0.05)
    hint_text = f"{mat.name} {part_hint}"

    if not rbx_mat:
        if trans >= 0.04:
            rbx_mat = "Glass"
        elif has_ke or (
            tex_kind == "none"
            and abs(ks_ratio - 0.0902) < 0.025
            and max_kd > 0.18
            and _LIGHT_NAME_RE.search(hint_text)
        ):
            rbx_mat = "Neon"
        elif ks_ratio >= 0.55 and not kept_custom_texture:
            rbx_mat = "Foil" if ks_ratio >= 0.90 else "Metal"
        elif _WHEEL_NAME_RE.search(hint_text) and max_kd < 0.06 and not kept_custom_texture:
            rbx_mat = "Rubber" if ks_ratio < 0.30 else "SmoothPlastic"
        elif ks_ratio >= 0.25:
            rbx_mat = "SmoothPlastic"
        else:
            rbx_mat = "Plastic"
        refl = max(0.0, min(1.0, ks_ratio))

    params = _material_pbr_params(rbx_mat, refl, trans, lin_rgb=kd_rgb)

    # Clean Emission (zero Studio Ke 1 1 1 bug except on real Neon / glowing lightbars)
    em_sock = bsdf.inputs.get("Emission Strength")
    em_col = bsdf.inputs.get("Emission Color")
    if rbx_mat == "Neon":
        if em_col is not None and not em_col.is_linked:
            em_col.default_value = (kd_rgb[0], kd_rgb[1], kd_rgb[2], 1.0)
        _set_bsdf_input(bsdf, "Emission Strength", params["emission_strength"])
    else:
        if em_sock is not None:
            for lk in list(em_sock.links):
                nt.links.remove(lk)
            em_sock.default_value = 0.0
        if em_col is not None and not em_col.is_linked:
            em_col.default_value = (0.0, 0.0, 0.0, 1.0)

    # Smart Alpha: real RGBA cutouts stay linked; translucent glass uses smooth BLENDED alpha; opaque stays 1.0
    eff_alpha = max(0.05, 1.0 - trans) if (0.02 < trans < 0.99) else (0.0 if trans >= 0.99 else 1.0)
    if alpha_sock is not None:
        if kept_custom_texture and base_tex_node is not None and tex_stats.get("has_alpha", False):
            if not alpha_sock.is_linked:
                nt.links.new(base_tex_node.outputs["Alpha"], alpha_sock)
        else:
            for lk in list(alpha_sock.links):
                nt.links.remove(lk)
            alpha_sock.default_value = eff_alpha

    # Apply clean PBR roughness / metallic / clearcoat (never clobbering linked roughness/metallic maps)
    if not (rough_sock is not None and rough_sock.is_linked):
        _set_bsdf_input(bsdf, "Roughness", params["roughness"])
    metal_sock = bsdf.inputs.get("Metallic")
    if not (metal_sock is not None and metal_sock.is_linked):
        _set_bsdf_input(bsdf, "Metallic", params["metallic"])
    _set_bsdf_input(bsdf, "IOR", params["ior"])
    _set_bsdf_input(bsdf, "Coat Weight", params["coat"])
    _set_bsdf_input(bsdf, "Coat Roughness", 0.06)
    _set_bsdf_input(bsdf, "Transmission Weight", params["transmission"])

    # Sync Solid-view viewport color & EEVEE blended transparency
    if kept_custom_texture and tex_stats.get("mean_rgb"):
        mr, mg, mb = tex_stats["mean_rgb"]
        mat.diffuse_color = (srgb_to_linear(mr), srgb_to_linear(mg), srgb_to_linear(mb), eff_alpha)
    else:
        mat.diffuse_color = (kd_rgb[0], kd_rgb[1], kd_rgb[2], eff_alpha)
    mat.roughness = params["roughness"]
    mat.metallic = params["metallic"]
    if alpha_sock is not None and (alpha_sock.is_linked or eff_alpha < 0.99):
        if hasattr(mat, "surface_render_method"):
            mat.surface_render_method = "BLENDED"

    # Pack all actively linked images so the .blend is 100% self-contained
    for node in nt.nodes:
        if node.type == "TEX_IMAGE" and node.image is not None:
            if any(out_s.is_linked for out_s in node.outputs):
                try:
                    if not node.image.packed_file:
                        node.image.pack()
                except Exception:
                    pass


def _weld_and_clean_shading(
    mesh: Any,
    dist: float = 0.00015,
    use_modifiers: bool = True,
) -> Tuple[int, int]:
    """Welds duplicate OBJ seam vertices while keeping UVs intact, clears broken
    custom split normals and all baked cyan sharp_edge flags, and sets clean
    Shade Smooth (letting EdgeSplit + WeightedNormal handle creases cleanly)."""
    import bmesh

    if len(mesh.vertices) == 0 or len(mesh.polygons) == 0:
        return 0, 0
    v_before = len(mesh.vertices)

    for attr_name in ("custom_normal", "sharp_edge", "sharp_face"):
        attr = mesh.attributes.get(attr_name)
        if attr is not None:
            try:
                mesh.attributes.remove(attr)
            except Exception:
                pass

    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=dist)
    bm.normal_update()

    if use_modifiers:
        # With EdgeSplit + WeightedNormal modifiers on every object, all faces
        # should be smooth-shaded so EdgeSplit splits crisp creases cleanly and
        # WeightedNormal biases smooth normals onto large flat panels.
        use_smooth = True
    else:
        non_planar_angs = [
            math.degrees(e.calc_face_angle(0.0))
            for e in bm.edges
            if len(e.link_faces) == 2 and math.degrees(e.calc_face_angle(0.0)) > 1.0
        ]
        is_pure_box = bool(non_planar_angs) and min(non_planar_angs) >= 75.0
        use_smooth = not is_pure_box

    for f in bm.faces:
        f.smooth = use_smooth
    for e in bm.edges:
        e.smooth = True

    v_after = len(bm.verts)
    bm.to_mesh(mesh)
    bm.free()

    # Ensure no sharp_edge attribute was recreated by bm.to_mesh
    se = mesh.attributes.get("sharp_edge")
    if se is not None:
        try:
            mesh.attributes.remove(se)
        except Exception:
            pass
    # Native Blender 4.0 compatibility for WeightedNormal (removed in Blender 4.1+;
    # guard by bpy.app.version so 3rd-party 4.1+ shims don't inject Smooth by Angle)
    import bpy

    if use_modifiers and bpy.app.version < (4, 1, 0) and hasattr(mesh, "use_auto_smooth"):
        try:
            mesh.use_auto_smooth = True
        except Exception:
            pass
    mesh.update()
    return v_before, v_after


def _apply_shading_modifiers(obj: Any, edge_split_angle_deg: float = 30.0) -> None:
    """Adds EdgeSplit (first) + WeightedNormal (second) modifiers to a mesh object."""
    if obj is None or obj.type != "MESH":
        return

    angle_rad = math.radians(max(0.0, min(180.0, float(edge_split_angle_deg))))

    es = next((m for m in obj.modifiers if m.type == "EDGE_SPLIT"), None)
    if es is None:
        es = obj.modifiers.new(name="EdgeSplit", type="EDGE_SPLIT")
    es.use_edge_angle = True
    es.split_angle = angle_rad
    es.use_edge_sharp = True

    wn = next((m for m in obj.modifiers if m.type == "WEIGHTED_NORMAL"), None)
    if wn is None:
        wn = obj.modifiers.new(name="WeightedNormal", type="WEIGHTED_NORMAL")
    wn.mode = "FACE_AREA"
    wn.weight = 50
    wn.thresh = 0.01
    wn.keep_sharp = False


def _apply_part_pivot(obj: Any, rec: Optional[Dict[str, Any]], scale: float, pivot_mode: str) -> None:
    from mathutils import Matrix, Vector

    old_mw = obj.matrix_world.copy()
    mesh = obj.data
    if len(mesh.vertices) == 0:
        return

    if pivot_mode == "part_cframe" and rec is not None and isinstance(rec.get("cframe"), list) and len(rec["cframe"]) == 12:
        target_mw = _roblox_cframe_to_blender_matrix(rec["cframe"], scale)
    else:
        xs, ys, zs = [], [], []
        for v in mesh.vertices:
            w = old_mw @ v.co
            xs.append(w.x)
            ys.append(w.y)
            zs.append(w.z)
        center = Vector(((min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5, (min(zs) + max(zs)) * 0.5))
        target_mw = Matrix.Translation(center)

    delta = target_mw.inverted() @ old_mw
    mesh.transform(delta)
    mesh.update()
    obj.matrix_world = target_mw


def _frame_3d_viewports(mesh_objs: List[Any]) -> None:
    import bpy
    from mathutils import Euler, Vector

    if not mesh_objs or bpy.context.window_manager is None:
        return
    # Ensure depsgraph & bound_box reflect updated mesh transforms before framing!
    bpy.context.view_layer.update()
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for obj in mesh_objs:
        if obj.hide_viewport:
            continue
        for corner in obj.bound_box:
            w = obj.matrix_world @ Vector(corner)
            min_x = min(min_x, w.x)
            min_y = min(min_y, w.y)
            min_z = min(min_z, w.z)
            max_x = max(max_x, w.x)
            max_y = max(max_y, w.y)
            max_z = max(max_z, w.z)
    if not math.isfinite(min_x):
        return
    center = Vector(((min_x + max_x) * 0.5, (min_y + max_y) * 0.5, (min_z + max_z) * 0.5))
    diag = Vector((max_x - min_x, max_y - min_y, max_z - min_z)).length
    dist = max(2.0, diag * 1.35)

    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                for space in area.spaces:
                    if space.type == "VIEW_3D":
                        rv3d = space.region_3d
                        if rv3d is not None:
                            rv3d.view_location = center
                            rv3d.view_distance = dist
                            # Front-3/4 elevated view looking down at the +Y-forward vehicle
                            rv3d.view_rotation = Euler((math.radians(66.0), 0.0, math.radians(140.0)), "XYZ").to_quaternion()
                            rv3d.view_perspective = "PERSP"


def _clear_current_scene_data() -> None:
    """Clears objects, collections, meshes, materials cleanly without destroying UI layout or addon timers."""
    import bpy

    scene = bpy.context.scene
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for col in list(bpy.data.collections):
        bpy.data.collections.remove(col)
    for mesh in list(bpy.data.meshes):
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    for mat in list(bpy.data.materials):
        if mat.users == 0:
            bpy.data.materials.remove(mat)
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0


def _ensure_empty_parent_path(
    path_segments: List[str],
    col_cache: Dict[Tuple[str, ...], Any],
    empty_cache: Dict[Tuple[str, ...], Any],
) -> Any:
    import bpy

    parent_empty = None
    key: Tuple[str, ...] = ()
    for seg in path_segments:
        clean_seg = seg.strip() or "Group"
        key = key + (clean_seg,)
        emp = empty_cache.get(key)
        if emp is None:
            emp = bpy.data.objects.new(clean_seg, None)
            emp.empty_display_type = "PLAIN_AXES"
            emp.empty_display_size = 0.25
            target_col = col_cache.get(key)
            if target_col is not None:
                target_col.objects.link(emp)
            else:
                bpy.context.scene.collection.objects.link(emp)
            if parent_empty is not None:
                emp.parent = parent_empty
            empty_cache[key] = emp
        parent_empty = emp
    return parent_empty


def import_roblox_export_into_scene(
    obj_path: str,
    manifest_path: Optional[str] = None,
    manifest_data: Optional[Dict[str, Any]] = None,
    scale_override: Optional[float] = None,
    pivot_mode: Optional[str] = None,
    material_mode: Optional[str] = None,
    clear_scene: bool = False,
    save_blend_path: Optional[str] = None,
    write_split_obj_path: Optional[str] = None,
    out_root_dir: Optional[str] = None,
    keep_temp_import_obj: bool = False,
    create_parent_empties: bool = False,
    build_combined_fleet_blend: bool = False,
    world_offset_x: float = 0.0,
    add_shading_modifiers: bool = True,
    edge_split_angle_deg: float = 30.0,
) -> Dict[str, Any]:
    """Imports a single Roblox model OR a multi-car batch OBJ (`roblox_blender_batch_v2`)."""
    import bpy
    from mathutils import Vector

    if not os.path.isfile(obj_path):
        raise FileNotFoundError(f"OBJ file not found: {obj_path}")

    manifest = manifest_data
    if manifest is None:
        mpath = manifest_path or find_sidecar_manifest(obj_path)
        manifest = load_manifest(mpath)

    # Dispatch automatically if this is a multi-car batch manifest!
    if is_batch_manifest(manifest):
        return import_roblox_batch(
            batch_obj_path=obj_path,
            batch_manifest=manifest,
            out_root_dir=out_root_dir or os.path.dirname(os.path.abspath(obj_path)),
            scale_override=scale_override,
            pivot_mode=pivot_mode,
            material_mode=material_mode,
            save_blends=(save_blend_path is not None) or True,
            keep_temp_import_obj=keep_temp_import_obj,
            create_parent_empties=create_parent_empties,
            build_combined_fleet_blend=build_combined_fleet_blend,
            add_shading_modifiers=add_shading_modifiers,
            edge_split_angle_deg=edge_split_angle_deg,
        )

    manifest_index = build_manifest_index(manifest)
    manifest_opts = (manifest or {}).get("options") or {}
    if scale_override is not None and scale_override > 0:
        scale = float(scale_override)
    elif manifest_opts.get("unitMode") == "studs":
        scale = 1.0
    elif manifest_opts.get("scale") is not None:
        scale = float(manifest_opts["scale"])
    else:
        scale = STUD_TO_METER

    effective_pivot = pivot_mode or manifest_opts.get("pivotMode") or "part_cframe"
    effective_mat_mode = material_mode or manifest_opts.get("materialMode") or "clean_pbr"

    if clear_scene:
        _clear_current_scene_data()

    scene = bpy.context.scene
    root_name = (manifest or {}).get("rootName") or os.path.splitext(os.path.basename(obj_path))[0]

    before_objs = set(bpy.data.objects.keys())
    before_mats = set(bpy.data.materials.keys())

    bpy.ops.wm.obj_import(
        filepath=obj_path,
        use_split_objects=True,
        use_split_groups=True,
        forward_axis="NEGATIVE_Z",
        up_axis="Y",
        global_scale=scale,
    )

    imported_objs = [
        bpy.data.objects[name]
        for name in bpy.data.objects.keys()
        if name not in before_objs and bpy.data.objects[name].type == "MESH"
    ]

    if not imported_objs:
        raise RuntimeError(f"No mesh objects were imported from {obj_path}")

    col_cache: Dict[Tuple[str, ...], Any] = {}
    empty_cache: Dict[Tuple[str, ...], Any] = {}
    mat_cache: Dict[str, Any] = {}
    img_cache: Dict[Tuple[str, str], Any] = {}
    alpha_cache: Dict[str, bool] = {}
    img_stats_cache: Dict[str, Dict[str, Any]] = {}
    fixed_mtl_ptrs: Set[int] = set()

    # Download crisp 700px official Roblox CDN PNGs for all TextureID / visible Decal / SurfaceAppearance assets
    tex_out_dir = os.path.dirname(os.path.abspath(save_blend_path or obj_path))
    hd_tex_map = fetch_highres_roblox_textures(manifest, tex_out_dir) if manifest else {}
    mtl_materials = parse_mtl_materials(obj_path)
    zero_alpha_mtls = {name for name, info in mtl_materials.items() if float(info.get("d", 1.0)) <= 0.001}

    # Pre-create exact original Explorer Model/Folder Collections in order (even empty ones!)
    for orig_col_path in (manifest or {}).get("collections") or []:
        if isinstance(orig_col_path, list) and orig_col_path:
            _ensure_collection_path(scene.collection, [str(s) for s in orig_col_path], col_cache)
            if create_parent_empties:
                _ensure_empty_parent_path([str(s) for s in orig_col_path], col_cache, empty_cache)

    matched_count = 0
    hidden_count = 0
    dropped_ghost_decals = 0
    kept_objs: List[Any] = []

    for obj in imported_objs:
        raw_name = obj.name
        col_path, part_name, rec = resolve_group_metadata(raw_name, manifest, manifest_index, root_name)
        if rec is not None:
            matched_count += 1

        # Detect secondary Decal overlay mesh groups (exact suffix after rec["token"]: "1" = primary, "2"+ = Decal overlay)
        orig_mat = obj.material_slots[0].material if len(obj.material_slots) > 0 else None
        orig_mat_name = re.sub(r"\.\d{3}$", "", orig_mat.name) if orig_mat else ""
        base_raw = re.sub(r"\.\d{3}$", "", raw_name.strip())
        tok_low = str((rec or {}).get("token") or "").lower()
        is_secondary_group = False
        if tok_low and base_raw.lower().startswith(tok_low):
            suffix = base_raw[len(tok_low) :]
            if suffix.isdigit() and int(suffix) >= 2:
                is_secondary_group = True
        elif rec is None and re.search(r"[a-z][2-9]$", base_raw, re.IGNORECASE):
            is_secondary_group = True
        if orig_mat_name in zero_alpha_mtls and (is_secondary_group or rec is None):
            visible_decals = [d for d in ((rec or {}).get("decals") or []) if float(d.get("transparency") or 0.0) < 0.99]
            if not visible_decals:
                m_data = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                if m_data is not None and m_data.users == 0:
                    bpy.data.meshes.remove(m_data)
                dropped_ghost_decals += 1
                continue

        # Always preserve the EXACT original Roblox Model/Folder Collection path!
        target_col = _ensure_collection_path(scene.collection, col_path, col_cache)

        for existing_col in list(obj.users_collection):
            existing_col.objects.unlink(obj)
        target_col.objects.link(obj)

        obj.name = part_name
        if obj.data is not None:
            obj.data.name = obj.name
            _weld_and_clean_shading(obj.data, dist=0.00015, use_modifiers=add_shading_modifiers)
        if add_shading_modifiers:
            _apply_shading_modifiers(obj, edge_split_angle_deg=edge_split_angle_deg)

        _apply_part_pivot(obj, rec, scale, effective_pivot)

        if create_parent_empties:
            parent_emp = _ensure_empty_parent_path(col_path, col_cache, empty_cache)
            if parent_emp is not None:
                world_mat = obj.matrix_world.copy()
                obj.parent = parent_emp
                obj.matrix_parent_inverse = parent_emp.matrix_world.inverted()
                obj.matrix_world = world_mat
        elif world_offset_x != 0.0:
            obj.location.x += world_offset_x

        # Smart Material Upgrade:
        #   1. If secondary decal group + visible decal in manifest -> crisp 700px HD decal material
        #   2. If primary part has TextureID or SurfaceAppearance -> crisp 700px HD textured material
        #   3. If MTL only uses Roblox's 128x2048 procedural plastic strip (no real texture) -> Clean PBR!
        #   4. Fallback: keep Studio MTL with fixed Non-Color normals, smart RGBA alpha, and zero Ke glow.
        assigned_mat = None
        if rec is not None and effective_mat_mode == "clean_pbr":
            visible_decals = [d for d in (rec.get("decals") or []) if float(d.get("transparency") or 0.0) < 0.99]
            if is_secondary_group and visible_decals:
                assigned_mat = _get_or_create_hd_textured_material(
                    rec, hd_tex_map, mat_cache, img_cache, alpha_cache, decal_rec=visible_decals[0]
                )
            elif extract_asset_id(rec.get("textureId")) or isinstance(rec.get("surfaceAppearance"), dict):
                assigned_mat = _get_or_create_hd_textured_material(
                    rec, hd_tex_map, mat_cache, img_cache, alpha_cache
                )
            elif not is_secondary_group or _material_uses_only_plastic_atlas(orig_mat):
                assigned_mat = _get_or_create_clean_pbr_material(rec, mat_cache)

        if assigned_mat is not None:
            obj.data.materials.clear()
            obj.data.materials.append(assigned_mat)
            for poly in obj.data.polygons:
                poly.material_index = 0
        else:
            part_hint = "/".join(col_path + [part_name])
            for slot in obj.material_slots:
                smat = slot.material
                if smat is None:
                    continue
                ptr = smat.as_pointer()
                if ptr in fixed_mtl_ptrs:
                    continue
                fixed_mtl_ptrs.add(ptr)
                base_mname = re.sub(r"\.\d{3}$", "", smat.name)
                minfo = mtl_materials.get(base_mname) or mtl_materials.get(smat.name)
                _fix_imported_mtl_material(
                    smat,
                    rec,
                    alpha_cache=alpha_cache,
                    mtl_info=minfo,
                    img_stats_cache=img_stats_cache,
                    part_hint=part_hint,
                )

        if rec is not None:
            obj["rbx_class"] = str(rec.get("className") or "BasePart")
            obj["rbx_material"] = str(rec.get("material") or "")
            obj["rbx_transparency"] = float(rec.get("transparency") or 0.0)
            obj["rbx_path"] = "/".join(col_path + [part_name])
            if rec.get("meshId"):
                obj["rbx_mesh_id"] = str(rec["meshId"])

        is_hidden_helper = bool(rec and rec.get("isHiddenHelper"))
        if is_hidden_helper:
            obj.display_type = "WIRE"
            obj.hide_render = True
            hidden_count += 1

        kept_objs.append(obj)

    imported_objs = kept_objs

    # Shift root Empty if world_offset_x applied with parent empties
    if create_parent_empties and world_offset_x != 0.0:
        root_emp = empty_cache.get((root_name,))
        if root_emp is not None:
            root_emp.location.x = world_offset_x

    for m_name in list(bpy.data.materials.keys()):
        if m_name not in before_mats:
            mat = bpy.data.materials.get(m_name)
            if mat is not None and mat.users == 0:
                bpy.data.materials.remove(mat)

    _frame_3d_viewports(imported_objs)

    try:
        bpy.ops.object.select_all(action="DESELECT")
    except Exception:
        pass

    split_info = None
    if write_split_obj_path:
        split_info = rewrite_split_obj(obj_path, write_split_obj_path, manifest=manifest, scale=scale)

    if save_blend_path:
        os.makedirs(os.path.dirname(os.path.abspath(save_blend_path)), exist_ok=True)
        # If clear_scene replaced the active scene, bind bpy.data.filepath to the new .blend
        # (copy=False) so Ctrl+S saves this vehicle instead of clobbering any prior .blend.
        save_as_copy = (not clear_scene) and bool(bpy.data.filepath) and (
            os.path.normcase(os.path.abspath(bpy.data.filepath))
            != os.path.normcase(os.path.abspath(save_blend_path))
        )
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(save_blend_path), copy=save_as_copy)

    return {
        "ok": True,
        "batch": False,
        "root_name": root_name,
        "imported_objects": len(imported_objs),
        "manifest_matched": matched_count,
        "collections_created": len(col_cache),
        "materials_created": len(mat_cache),
        "hidden_helpers": hidden_count,
        "scale": scale,
        "pivot_mode": effective_pivot,
        "material_mode": effective_mat_mode,
        "blend_path": os.path.abspath(save_blend_path) if save_blend_path else None,
        "split_obj": split_info,
    }


def import_roblox_batch(
    batch_obj_path: str,
    batch_manifest: Dict[str, Any],
    out_root_dir: str,
    scale_override: Optional[float] = None,
    pivot_mode: Optional[str] = None,
    material_mode: Optional[str] = None,
    save_blends: bool = True,
    keep_temp_import_obj: bool = False,
    create_parent_empties: bool = False,
    build_combined_fleet_blend: bool = True,
    add_shading_modifiers: bool = True,
    edge_split_angle_deg: float = 30.0,
) -> Dict[str, Any]:
    """Splits a multi-car batch OBJ into individual per-car folders (.blend + _Split.obj)
    and optionally builds a combined fleet .blend with every car grouped in its exact nested Collections."""
    import bpy

    per_car_splits = split_batch_obj_per_car(
        batch_obj_path=batch_obj_path,
        batch_manifest=batch_manifest,
        out_root_dir=out_root_dir,
        scale_override=scale_override,
    )

    car_reports: List[Dict[str, Any]] = []
    valid_items: List[Dict[str, Any]] = []
    total_objects = 0

    for item in per_car_splits:
        if item["objects"] == 0:
            car_reports.append(
                {
                    "root_name": item["rootName"],
                    "slug": item["slug"],
                    "skipped": True,
                    "reason": "0 geometry groups in batch OBJ",
                }
            )
            continue

        blend_path = os.path.join(item["car_dir"], f"{item['slug']}.blend") if save_blends else None
        res = import_roblox_export_into_scene(
            obj_path=item["raw_obj_path"],
            manifest_path=item["manifest_path"],
            manifest_data=item["manifest"],
            scale_override=scale_override,
            pivot_mode=pivot_mode,
            material_mode=material_mode,
            clear_scene=True,
            save_blend_path=blend_path,
            write_split_obj_path=None,
            create_parent_empties=create_parent_empties,
            add_shading_modifiers=add_shading_modifiers,
            edge_split_angle_deg=edge_split_angle_deg,
        )
        valid_items.append(item)
        total_objects += res["imported_objects"]
        car_reports.append(
            {
                "root_name": item["rootName"],
                "slug": item["slug"],
                "car_dir": item["car_dir"],
                "imported_objects": res["imported_objects"],
                "collections_created": res["collections_created"],
                "blend_path": res["blend_path"],
                "split_obj_path": item["split_obj_path"],
                "mtl_path": item["mtl_path"],
            }
        )

    fleet_blend_path: Optional[str] = None
    if build_combined_fleet_blend and len(valid_items) >= 2:
        _clear_current_scene_data()
        # Spacing between cars in combined showcase scene (meters vs studs)
        batch_opts = batch_manifest.get("options") or {}
        eff_scale = scale_override if (scale_override and scale_override > 0) else (
            1.0 if batch_opts.get("unitMode") == "studs" else float(batch_opts.get("scale") or STUD_TO_METER)
        )
        spacing = 4.5 if eff_scale < 0.5 else 16.0
        for idx, item in enumerate(valid_items):
            import_roblox_export_into_scene(
                obj_path=item["raw_obj_path"],
                manifest_path=item["manifest_path"],
                manifest_data=item["manifest"],
                scale_override=scale_override,
                pivot_mode=pivot_mode,
                material_mode=material_mode,
                clear_scene=False,
                save_blend_path=None,
                write_split_obj_path=None,
                create_parent_empties=create_parent_empties,
                world_offset_x=idx * spacing,
                add_shading_modifiers=add_shading_modifiers,
                edge_split_angle_deg=edge_split_angle_deg,
            )
        _frame_3d_viewports([o for o in bpy.data.objects if o.type == "MESH"])
        fleet_name = sanitize_filename(str(batch_manifest.get("batchName") or f"Fleet_{len(valid_items)}_Cars"))
        fleet_blend_path = os.path.join(out_root_dir, f"{fleet_name}.blend")
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(fleet_blend_path))

    # Clean up temporary un-split *_Import.obj files now that all .blends are saved
    if not keep_temp_import_obj:
        for item in per_car_splits:
            if os.path.isfile(item["raw_obj_path"]):
                try:
                    os.remove(item["raw_obj_path"])
                except OSError:
                    pass

    return {
        "ok": True,
        "batch": True,
        "cars_processed": len(valid_items),
        "total_cars": len(per_car_splits),
        "total_objects": total_objects,
        "out_root_dir": os.path.abspath(out_root_dir),
        "fleet_blend_path": os.path.abspath(fleet_blend_path) if fleet_blend_path else None,
        "cars": car_reports,
    }


def batch_convert_obj_folder(
    folder_path: str,
    scale_override: Optional[float] = None,
    pivot_mode: Optional[str] = None,
    material_mode: Optional[str] = None,
    add_shading_modifiers: bool = True,
    edge_split_angle_deg: float = 30.0,
) -> Dict[str, Any]:
    """Converts every .obj in a folder (skipping *_Split.obj / *_Import.obj) into per-car .blend + _Split.obj."""
    folder = os.path.abspath(folder_path)
    obj_files = sorted(
        os.path.join(folder, name)
        for name in os.listdir(folder)
        if name.lower().endswith(".obj")
        and not name.lower().endswith("_split.obj")
        and not name.lower().endswith("_import.obj")
    )
    reports: List[Dict[str, Any]] = []
    for obj_path in obj_files:
        stem = sanitize_filename(os.path.splitext(os.path.basename(obj_path))[0])
        car_dir = os.path.join(folder, stem)
        os.makedirs(car_dir, exist_ok=True)
        res = import_roblox_export_into_scene(
            obj_path=obj_path,
            scale_override=scale_override,
            pivot_mode=pivot_mode,
            material_mode=material_mode,
            clear_scene=True,
            save_blend_path=os.path.join(car_dir, f"{stem}.blend"),
            write_split_obj_path=os.path.join(car_dir, f"{stem}_Split.obj"),
            out_root_dir=folder,
            add_shading_modifiers=add_shading_modifiers,
            edge_split_angle_deg=edge_split_angle_deg,
        )
        reports.append(res)
    return {"ok": True, "folder": folder, "files_converted": len(reports), "results": reports}


def _parse_cli_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = argv[1:]

    parser = argparse.ArgumentParser(
        description="Convert single or multi-car Roblox Studio OBJ exports into clean hierarchical .blend and _Split.obj files."
    )
    parser.add_argument("--obj", default="", help="Input .obj exported from Roblox Studio (single car or multi-car batch).")
    parser.add_argument("--batch-dir", default="", help="Convert every .obj inside this directory into per-car .blend + _Split.obj.")
    parser.add_argument("--manifest", default="", help="Optional .rbxexport.json / .rbxbatch.json / .rbxmx manifest path.")
    parser.add_argument("--out-dir", default="", help="Output root folder for multi-car batch exports.")
    parser.add_argument("--blend", default="", help="Output .blend path (single-car mode).")
    parser.add_argument("--split-obj", default="", help="Output fixed multi-object .obj path (single-car mode).")
    parser.add_argument("--split-only", action="store_true", help="Only rewrite/split OBJ & MTL without running Blender.")
    parser.add_argument("--scale", type=float, default=0.0, help="Scale override (0.28 for meters, 1.0 for studs; 0=auto).")
    parser.add_argument("--pivot", choices=["part_cframe", "bounds_center"], default="", help="Object pivot mode.")
    parser.add_argument("--materials", choices=["clean_pbr", "keep_mtl"], default="", help="Material mode.")
    parser.add_argument("--no-shading-modifiers", action="store_true", help="Disable adding EdgeSplit + WeightedNormal modifiers to every object.")
    parser.add_argument("--edge-split-angle", type=float, default=30.0, help="EdgeSplit modifier split angle in degrees (default: 30.0).")
    return parser.parse_args(argv)


def main() -> int:
    args = _parse_cli_args()
    use_mods = not bool(args.no_shading_modifiers)
    split_deg = float(args.edge_split_angle)

    if args.batch_dir:
        res = batch_convert_obj_folder(
            args.batch_dir,
            scale_override=args.scale if args.scale > 0 else None,
            pivot_mode=args.pivot or None,
            material_mode=args.materials or None,
            add_shading_modifiers=use_mods,
            edge_split_angle_deg=split_deg,
        )
        print(json.dumps(res, indent=2))
        return 0

    if not args.obj:
        raise SystemExit("Pass --obj <file.obj> or --batch-dir <folder>")

    obj_path = os.path.abspath(args.obj)
    manifest_path = args.manifest or find_sidecar_manifest(obj_path)
    manifest = load_manifest(manifest_path)

    if args.split_only:
        if is_batch_manifest(manifest):
            out_root = os.path.abspath(args.out_dir) if args.out_dir else os.path.dirname(obj_path)
            res = split_batch_obj_per_car(
                obj_path,
                manifest,
                out_root,
                scale_override=args.scale if args.scale > 0 else None,
            )
            # Strip bulky manifest dict from printed summary
            summary = [{k: v for k, v in r.items() if k != "manifest"} for r in res]
            print(json.dumps({"ok": True, "cars": summary}, indent=2))
            return 0
        dst_obj = args.split_obj or (os.path.splitext(obj_path)[0] + "_Split.obj")
        scale = args.scale if args.scale > 0 else 1.0
        res = rewrite_split_obj(obj_path, os.path.abspath(dst_obj), manifest=manifest, scale=scale)
        print(json.dumps(res, indent=2))
        return 0

    base, _ = os.path.splitext(obj_path)
    out_root = os.path.abspath(args.out_dir) if args.out_dir else os.path.dirname(obj_path)
    res = import_roblox_export_into_scene(
        obj_path=obj_path,
        manifest_path=manifest_path,
        manifest_data=manifest,
        scale_override=args.scale if args.scale > 0 else None,
        pivot_mode=args.pivot or None,
        material_mode=args.materials or None,
        clear_scene=True,
        save_blend_path=os.path.abspath(args.blend) if args.blend else f"{base}.blend",
        write_split_obj_path=os.path.abspath(args.split_obj) if args.split_obj else f"{base}_Split.obj",
        out_root_dir=out_root,
        add_shading_modifiers=use_mods,
        edge_split_angle_deg=split_deg,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
