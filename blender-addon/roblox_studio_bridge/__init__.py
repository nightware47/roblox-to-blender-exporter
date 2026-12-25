bl_info = {
    "name": "Roblox Studio Hierarchy Exporter Bridge",
    "author": "nightware47",
    "version": (2, 4, 0),
    "blender": (4, 0, 0),
    "location": "View3D > Sidebar (N) > Roblox Export & File > Import",
    "description": "Exports & imports Roblox Studio vehicles and models as separate welded meshes inside exact nested Collections, with Edge Split + Weighted Normal modifiers, per-part CFrame pivots, HD 700px textures, clean PBR glass/paint, smart .obj -> .blend opening, and multi-car batch support.",
    "category": "Import-Export",
}

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
import math
import os
import re
import socket
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from . import converter as _converter_mod


DEFAULT_EXPORT_DIR = os.path.join(os.path.expanduser("~"), "Documents", "RobloxBlenderExports")
DEFAULT_PORT = 28847


def _load_converter_module():
    return importlib.reload(_converter_mod)


def _resolve_windows_lnk(lnk_path: str) -> str:
    """Fast pure-Python Windows Shell Link (.lnk) target resolver (<1 ms, zero external deps)."""
    try:
        with open(lnk_path, "rb") as fh:
            data = fh.read()
    except OSError:
        return ""

    candidates: List[str] = []
    for m in re.finditer(rb"(?:[A-Za-z]\x00:\x00\\\x00(?:[^\x00\r\n<>\"|?*]\x00){3,260})", data):
        try:
            s = m.group(0).decode("utf-16le", errors="ignore").strip("\x00")
            if os.path.isfile(s):
                candidates.append(s)
        except Exception:
            pass
    for m in re.finditer(rb"[A-Za-z]:\\[^\x00\r\n<>\"|?*]{3,260}", data):
        try:
            s = m.group(0).decode("mbcs", errors="ignore").strip("\x00")
            if os.path.isfile(s):
                candidates.append(s)
        except Exception:
            pass

    for c in candidates:
        if c.lower().endswith(".obj"):
            return os.path.abspath(c)
    return os.path.abspath(candidates[0]) if candidates else ""


def _scan_windows_recent_obj(staged_at: float, known_snap: Dict[str, float]) -> Optional[str]:
    """Finds any .obj saved anywhere on the machine via Windows Recent shortcuts."""
    appdata = os.environ.get("APPDATA", "")
    recent_dir = os.path.join(appdata, "Microsoft", "Windows", "Recent")
    if not os.path.isdir(recent_dir):
        return None

    best_obj: Optional[str] = None
    best_mtime = 0.0
    try:
        for entry in os.scandir(recent_dir):
            if not entry.is_file():
                continue
            low = entry.name.lower()
            if ".obj" not in low or not low.endswith(".lnk"):
                continue
            if "_split.obj" in low or "_import.obj" in low:
                continue
            try:
                lnk_mtime = entry.stat().st_mtime
            except OSError:
                continue
            if lnk_mtime < staged_at - 3.0:
                continue
            target = _resolve_windows_lnk(entry.path)
            if not target or not target.lower().endswith(".obj"):
                continue
            tlow = os.path.basename(target).lower()
            if tlow.endswith("_split.obj") or tlow.endswith("_import.obj"):
                continue
            try:
                t_mtime = os.path.getmtime(target)
            except OSError:
                continue
            prev = known_snap.get(os.path.normcase(target))
            if prev is None or t_mtime > prev + 0.05 or lnk_mtime >= staged_at - 2.0:
                if max(lnk_mtime, t_mtime) >= best_mtime:
                    best_mtime = max(lnk_mtime, t_mtime)
                    best_obj = target
    except OSError:
        pass
    return best_obj


class _BridgeState:
    def __init__(self) -> None:
        self.servers: List[ThreadingHTTPServer] = []
        self.threads: List[threading.Thread] = []
        self.port: int = DEFAULT_PORT
        self.running: bool = False
        self.last_status: str = "Idle"
        self.last_detail: str = ""
        self.job_id: str = ""
        self.job_state: str = "idle"
        self.staged_manifest: Optional[Dict[str, Any]] = None
        self.staged_manifest_path: Optional[str] = None
        self.staged_at: float = 0.0
        self.armed_auto_watch: bool = False
        self.watch_snapshots: Dict[str, float] = {}
        self.detected_obj_path: Optional[str] = None
        self.last_sig: Optional[Tuple[int, int, int]] = None
        self.stable_since: float = 0.0
        self.last_poll: float = 0.0
        self.last_blend_path: str = ""
        self.last_split_obj_path: str = ""
        self.last_obj_path: str = ""
        self.last_import_dir: str = DEFAULT_EXPORT_DIR
        self.lock = threading.Lock()


_STATE = _BridgeState()


def _get_watch_dirs(export_dir: str) -> List[str]:
    home = os.path.expanduser("~")
    candidates = [
        export_dir,
        _STATE.last_import_dir,
        os.path.join(home, "Desktop"),
        os.path.join(home, "Downloads"),
        os.path.join(home, "Documents"),
    ]
    seen = set()
    dirs: List[str] = []
    for d in candidates:
        if not d:
            continue
        norm = os.path.normcase(os.path.abspath(d))
        if norm not in seen and os.path.isdir(d):
            seen.add(norm)
            dirs.append(os.path.abspath(d))
    return dirs


def _iter_obj_files_depth(base_dirs: List[str], max_depth: int = 2):
    for root_dir in base_dirs:
        try:
            stack = [(root_dir, 0)]
            while stack:
                cur_dir, depth = stack.pop()
                try:
                    with os.scandir(cur_dir) as it:
                        for entry in it:
                            if entry.is_dir(follow_symlinks=False):
                                if depth < max_depth and not entry.name.startswith("."):
                                    stack.append((entry.path, depth + 1))
                            elif entry.is_file(follow_symlinks=False):
                                low = entry.name.lower()
                                if low.endswith(".obj") and not low.endswith("_split.obj") and not low.endswith("_import.obj"):
                                    yield os.path.abspath(entry.path), entry
                except OSError:
                    pass
        except OSError:
            pass


def _snapshot_obj_files(dirs: List[str]) -> Dict[str, float]:
    snap: Dict[str, float] = {}
    for full, entry in _iter_obj_files_depth(dirs, max_depth=2):
        try:
            snap[os.path.normcase(full)] = entry.stat().st_mtime
        except OSError:
            pass
    return snap


def _find_new_obj(dirs: List[str], before_snap: Dict[str, float], staged_at: float) -> Optional[str]:
    recent_hit = _scan_windows_recent_obj(staged_at, before_snap)
    if recent_hit:
        return recent_hit

    newest_path: Optional[str] = None
    newest_mtime = 0.0
    for full, entry in _iter_obj_files_depth(dirs, max_depth=2):
        try:
            st = entry.stat()
        except OSError:
            continue
        prev = before_snap.get(os.path.normcase(full))
        is_new = (prev is None and st.st_mtime >= staged_at - 3.0) or (
            prev is not None and st.st_mtime > prev + 0.05
        )
        if is_new and st.st_mtime >= newest_mtime:
            newest_mtime = st.st_mtime
            newest_path = full
    return newest_path


def _file_write_signature(obj_path: str) -> Tuple[int, int, int]:
    try:
        obj_sz = os.path.getsize(obj_path)
    except OSError:
        obj_sz = 0
    mtl_path = os.path.splitext(obj_path)[0] + ".mtl"
    try:
        mtl_sz = os.path.getsize(mtl_path) if os.path.isfile(mtl_path) else -1
    except OSError:
        mtl_sz = -1
    parent = os.path.dirname(obj_path)
    try:
        sib_count = sum(1 for _ in os.scandir(parent))
    except OSError:
        sib_count = 0
    return (obj_sz, mtl_sz, sib_count)


class _RobloxBridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        data = self.rfile.read(length)
        return json.loads(data.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path.rstrip("/")

        if route == "/ping":
            export_dir = DEFAULT_EXPORT_DIR
            try:
                if bpy.context.scene and hasattr(bpy.context.scene, "rbx_bridge"):
                    export_dir = bpy.context.scene.rbx_bridge.export_dir or DEFAULT_EXPORT_DIR
            except Exception:
                pass
            os.makedirs(export_dir, exist_ok=True)
            self._send_json(
                200,
                {
                    "ok": True,
                    "app": "blender",
                    "bridge": "roblox-studio-hierarchy-exporter",
                    "bridge_version": "2.4.0",
                    "version": bpy.app.version_string,
                    "export_dir": export_dir,
                },
            )
            return

        if route == "/status":
            qs = urllib.parse.parse_qs(parsed.query)
            req_job = (qs.get("job") or [""])[0]
            active_blend = ""
            try:
                active_blend = bpy.data.filepath or ""
            except Exception:
                active_blend = ""
            with _STATE.lock:
                matches = (not req_job) or (req_job == _STATE.job_id)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "pid": os.getpid(),
                        "job_id": _STATE.job_id,
                        "matches": matches,
                        "state": _STATE.job_state if matches else "superseded",
                        "status": _STATE.last_status,
                        "detail": _STATE.last_detail,
                        "blend_path": _STATE.last_blend_path,
                        "active_blend_path": active_blend,
                        "detected_obj_path": _STATE.detected_obj_path or "",
                        "last_obj_path": _STATE.last_obj_path or "",
                    },
                )
            return

        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        route = urllib.parse.urlparse(self.path).path.rstrip("/")
        if route in ("/stage", "/stage-batch"):
            try:
                payload = self._read_json()
                conv = _load_converter_module()
                is_batch = conv.is_batch_manifest(payload)
                job_id = str(payload.get("jobId") or f"job_{int(time.time() * 1000)}")

                export_dir = DEFAULT_EXPORT_DIR
                try:
                    if bpy.context.scene and hasattr(bpy.context.scene, "rbx_bridge"):
                        export_dir = bpy.context.scene.rbx_bridge.export_dir or DEFAULT_EXPORT_DIR
                except Exception:
                    pass
                os.makedirs(export_dir, exist_ok=True)

                if is_batch:
                    batch_name = str(payload.get("batchName") or f"Fleet_{len(payload.get('cars', []))}_Cars")
                    slug = conv.sanitize_filename(batch_name)
                    manifest_path = os.path.join(export_dir, f"{slug}.rbxbatch.json")
                    total_parts = sum(len(c.get("parts") or []) for c in (payload.get("cars") or []))
                    status_str = f"Staged Batch: {len(payload.get('cars', []))} cars ({total_parts} parts)"
                else:
                    root_name = str(payload.get("rootName") or "RobloxModel")
                    slug = conv.sanitize_filename(root_name)
                    manifest_path = os.path.join(export_dir, f"{slug}.rbxexport.json")
                    status_str = f"Staged: {root_name} ({len(payload.get('parts', []))} parts)"

                with open(manifest_path, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(payload, fh, indent=2)

                watch_dirs = _get_watch_dirs(export_dir)
                snap = _snapshot_obj_files(watch_dirs)
                with _STATE.lock:
                    _STATE.job_id = job_id
                    _STATE.job_state = "staged"
                    _STATE.staged_manifest = payload
                    _STATE.staged_manifest_path = manifest_path
                    _STATE.staged_at = time.time()
                    _STATE.armed_auto_watch = True
                    _STATE.detected_obj_path = None
                    _STATE.last_sig = None
                    _STATE.stable_since = 0.0
                    _STATE.watch_snapshots = snap
                    _STATE.last_status = status_str
                    _STATE.last_detail = "Waiting for Studio Save (.obj) in any folder..."

                self._send_json(
                    200,
                    {
                        "ok": True,
                        "job_id": job_id,
                        "batch": is_batch,
                        "manifest_path": manifest_path,
                        "suggested_obj_path": os.path.join(export_dir, f"{slug}.obj"),
                        "export_dir": export_dir,
                    },
                )
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if route == "/export-done":
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"ok": False, "error": "not found"})


class _ReuseThreadingHTTPServerV4(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    address_family = socket.AF_INET


class _ReuseThreadingHTTPServerV6(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    address_family = socket.AF_INET6


def _tag_redraw_view3d() -> None:
    wm = bpy.context.window_manager
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _resolve_import_overrides(props: Any) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    scale_override = None
    pivot_override = None
    mat_override = None
    if props is not None:
        if props.unit_mode == "METERS":
            scale_override = 0.28
        elif props.unit_mode == "STUDS":
            scale_override = 1.0
        if props.pivot_mode != "AUTO":
            pivot_override = props.pivot_mode.lower()
        if props.material_mode != "AUTO":
            mat_override = props.material_mode.lower()
    return scale_override, pivot_override, mat_override


def _execute_import_for_file(found_obj: str) -> None:
    scene = bpy.context.scene
    props = getattr(scene, "rbx_bridge", None)

    with _STATE.lock:
        manifest = _STATE.staged_manifest
        manifest_path = _STATE.staged_manifest_path
        _STATE.job_state = "importing"
        _STATE.last_obj_path = os.path.abspath(found_obj)
        _STATE.last_status = f"Importing {os.path.basename(found_obj)}..."
        _STATE.last_detail = "Welding meshes, downloading HD textures & building Collections..."
    _tag_redraw_view3d()

    _STATE.last_import_dir = os.path.dirname(found_obj)
    conv = _load_converter_module()
    obj_base, _ = os.path.splitext(found_obj)
    is_batch = conv.is_batch_manifest(manifest)
    sidecar_ext = ".rbxbatch.json" if is_batch else ".rbxexport.json"
    sidecar_path = f"{obj_base}{sidecar_ext}"
    if manifest is not None and (not manifest_path or os.path.normcase(manifest_path) != os.path.normcase(sidecar_path)):
        try:
            with open(sidecar_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(manifest, fh, indent=2)
            manifest_path = sidecar_path
        except OSError:
            pass

    scale_override, pivot_override, mat_override = _resolve_import_overrides(props)
    clear_scene = bool(props.clear_scene_on_import) if props else True
    create_empties = bool(props.create_parent_empties) if props else False
    build_fleet = bool(props.build_combined_fleet_blend) if props else True
    use_mods = bool(props.add_shading_modifiers) if props else True
    split_deg = math.degrees(props.edge_split_angle) if props else 30.0
    save_blend = f"{obj_base}.blend" if (not props or props.auto_save_blend) else None
    write_split = f"{obj_base}_Split.obj" if (not props or props.auto_write_split_obj) else None

    try:
        res = conv.import_roblox_export_into_scene(
            obj_path=found_obj,
            manifest_path=manifest_path,
            manifest_data=manifest,
            scale_override=scale_override,
            pivot_mode=pivot_override,
            material_mode=mat_override,
            clear_scene=clear_scene,
            save_blend_path=save_blend,
            write_split_obj_path=write_split,
            out_root_dir=os.path.dirname(found_obj),
            create_parent_empties=create_empties,
            build_combined_fleet_blend=build_fleet,
            add_shading_modifiers=use_mods,
            edge_split_angle_deg=split_deg,
        )
        with _STATE.lock:
            _STATE.job_state = "done"
            _STATE.watch_snapshots[os.path.normcase(os.path.abspath(found_obj))] = os.path.getmtime(found_obj)
            if res.get("batch"):
                _STATE.last_blend_path = res.get("fleet_blend_path") or res.get("out_root_dir") or ""
                _STATE.last_split_obj_path = res.get("out_root_dir") or ""
                _STATE.last_status = f"Batch OK: {res['cars_processed']} cars, {res['total_objects']} parts"
                _STATE.last_detail = f"Saved in {os.path.basename(res['out_root_dir'])}"
            else:
                _STATE.last_blend_path = res.get("blend_path") or ""
                _STATE.last_split_obj_path = (res.get("split_obj") or {}).get("dst_obj") or ""
                _STATE.last_status = (
                    f"Imported {res['root_name']}: {res['imported_objects']} parts, "
                    f"{res['collections_created']} collections"
                )
                _STATE.last_detail = f"Saved: {os.path.basename(_STATE.last_blend_path or found_obj)}"
    except Exception as exc:
        with _STATE.lock:
            _STATE.job_state = "error"
            _STATE.last_status = f"Import error: {exc}"
            _STATE.last_detail = found_obj

    _tag_redraw_view3d()


def _bridge_timer_tick() -> Optional[float]:
    if not _STATE.running:
        return None

    now = time.time()
    if not _STATE.armed_auto_watch:
        return 0.5

    if (now - _STATE.staged_at) > 900.0:
        with _STATE.lock:
            _STATE.armed_auto_watch = False
            _STATE.detected_obj_path = None
        return 0.5

    if (now - _STATE.last_poll) < 0.6:
        return 0.3
    _STATE.last_poll = now

    if not _STATE.detected_obj_path:
        scene = bpy.context.scene
        props = getattr(scene, "rbx_bridge", None)
        export_dir = (props.export_dir if props and props.export_dir else DEFAULT_EXPORT_DIR)
        watch_dirs = _get_watch_dirs(export_dir)
        with _STATE.lock:
            snap = dict(_STATE.watch_snapshots)
            staged_at = _STATE.staged_at
        found = _find_new_obj(watch_dirs, snap, staged_at)
        if found:
            sig = _file_write_signature(found)
            with _STATE.lock:
                _STATE.detected_obj_path = found
                _STATE.job_state = "writing"
                _STATE.last_sig = sig
                _STATE.stable_since = now
                mb = sig[0] / (1024 * 1024)
                _STATE.last_status = f"Studio writing {os.path.basename(found)} ({mb:.1f} MB)..."
                _STATE.last_detail = os.path.dirname(found)
            _tag_redraw_view3d()
        return 0.5

    target_obj = _STATE.detected_obj_path
    if not os.path.isfile(target_obj):
        with _STATE.lock:
            _STATE.detected_obj_path = None
        return 0.5

    sig = _file_write_signature(target_obj)
    obj_sz, mtl_sz, _ = sig
    if sig != _STATE.last_sig:
        with _STATE.lock:
            _STATE.last_sig = sig
            _STATE.stable_since = now
            mb = obj_sz / (1024 * 1024)
            _STATE.last_status = f"Studio writing {os.path.basename(target_obj)} ({mb:.1f} MB)..."
        _tag_redraw_view3d()
        return 0.5

    stable_needed = 3.0 if mtl_sz >= 0 else 5.0
    if obj_sz > 0 and (now - _STATE.stable_since) >= stable_needed:
        with _STATE.lock:
            _STATE.armed_auto_watch = False
            _STATE.detected_obj_path = None
        _execute_import_for_file(target_obj)

    return 0.5


def start_bridge_server(port: int = DEFAULT_PORT) -> Tuple[bool, str]:
    if _STATE.running:
        return True, f"Bridge already listening on localhost:{_STATE.port}"

    started: List[ThreadingHTTPServer] = []
    threads: List[threading.Thread] = []
    errors: List[str] = []

    for cls, host in ((_ReuseThreadingHTTPServerV4, "127.0.0.1"), (_ReuseThreadingHTTPServerV6, "::1")):
        try:
            srv = cls((host, int(port)), _RobloxBridgeHandler)
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
            t.start()
            started.append(srv)
            threads.append(t)
        except OSError as exc:
            errors.append(f"{host}: {exc}")

    if not started:
        _STATE.last_status = f"Port {port} busy: {'; '.join(errors)}"
        return False, _STATE.last_status

    _STATE.servers = started
    _STATE.threads = threads
    _STATE.port = int(port)
    _STATE.running = True
    _STATE.last_status = f"Listening on localhost:{port}"
    _STATE.last_detail = "Ready — click Export Selected in Studio"
    if not bpy.app.timers.is_registered(_bridge_timer_tick):
        bpy.app.timers.register(_bridge_timer_tick, first_interval=0.5, persistent=True)
    _tag_redraw_view3d()
    return True, _STATE.last_status


def stop_bridge_server() -> None:
    _STATE.running = False
    servers = list(_STATE.servers)
    _STATE.servers = []
    _STATE.threads = []
    for srv in servers:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
    if bpy.app.timers.is_registered(_bridge_timer_tick):
        try:
            bpy.app.timers.unregister(_bridge_timer_tick)
        except Exception:
            pass
    _STATE.last_status = "Bridge stopped"
    _tag_redraw_view3d()


class RBXBRIDGE_PG_settings(bpy.types.PropertyGroup):
    export_dir: StringProperty(
        name="Export Folder",
        description="Default folder for manifests & exports (auto-watch also detects saves in ANY folder via Windows Recent)",
        default=DEFAULT_EXPORT_DIR,
        subtype="DIR_PATH",
    )
    port: IntProperty(name="Bridge Port", default=DEFAULT_PORT, min=1024, max=65535)
    unit_mode: EnumProperty(
        name="Scale",
        items=[
            ("AUTO", "Auto (From Studio)", "Use scale chosen in Roblox Studio plugin (defaults to Meters 0.28)"),
            ("METERS", "Meters (0.28 m/stud)", "Convert Roblox studs to real-world meters (1 stud = 0.28 m)"),
            ("STUDS", "Roblox Studs (1:1)", "Keep raw 1:1 Roblox stud scale"),
        ],
        default="AUTO",
    )
    pivot_mode: EnumProperty(
        name="Pivots",
        items=[
            ("AUTO", "Auto (From Studio)", "Use pivot mode chosen in Studio plugin"),
            ("PART_CFRAME", "Roblox Part CFrame", "Set each object origin to its exact Roblox Part CFrame"),
            ("BOUNDS_CENTER", "Bounds Center", "Set each object origin to its geometry bounding-box center"),
        ],
        default="AUTO",
    )
    material_mode: EnumProperty(
        name="Materials",
        items=[
            ("AUTO", "Auto (From Studio)", "Use material mode chosen in Studio plugin"),
            ("CLEAN_PBR", "Clean PBR + HD Textures", "Clean Principled BSDF materials + 700px official Roblox CDN textures"),
            ("KEEP_MTL", "Keep Studio MTL (Fixed)", "Keep Studio MTL materials with glow & alpha bugs fixed"),
        ],
        default="AUTO",
    )
    create_parent_empties: BoolProperty(
        name="Also Create Model Empties",
        description="In addition to exact nested Collections, parent parts under Model Empties",
        default=False,
    )
    build_combined_fleet_blend: BoolProperty(
        name="Build Combined Fleet .blend",
        description="On multi-car batches, also build one showcase .blend with all cars side-by-side",
        default=True,
    )
    auto_save_blend: BoolProperty(
        name="Auto-Save .blend",
        description="Save a clean .blend file next to the imported .obj",
        default=True,
    )
    auto_write_split_obj: BoolProperty(
        name="Auto-Write Fixed _Split.obj",
        description="Write universal multi-object *_Split.obj with `/` collection paths",
        default=True,
    )
    clear_scene_on_import: BoolProperty(
        name="Clear Scene First",
        description="Clear default cube / previous objects before importing a new vehicle",
        default=True,
    )
    add_shading_modifiers: BoolProperty(
        name="Edge Split + Weighted Normal",
        description="Add EdgeSplit (first) and WeightedNormal (second) modifiers to every imported mesh object",
        default=True,
    )
    edge_split_angle: FloatProperty(
        name="Split Angle",
        description="EdgeSplit modifier split angle",
        default=math.radians(30.0),
        min=0.0,
        max=math.radians(180.0),
        subtype="ANGLE",
    )


class RBXBRIDGE_OT_toggle_server(bpy.types.Operator):
    bl_idname = "rbx_bridge.toggle_server"
    bl_label = "Toggle Studio Bridge"

    def execute(self, context):
        props = context.scene.rbx_bridge
        if _STATE.running:
            stop_bridge_server()
            self.report({"INFO"}, "Roblox Studio Bridge stopped.")
        else:
            ok, msg = start_bridge_server(props.port)
            self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"}


class RBXBRIDGE_OT_import_obj(bpy.types.Operator, ImportHelper):
    bl_idname = "rbx_bridge.import_obj"
    bl_label = "Import Roblox Model / Batch (.obj)"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".obj"
    filter_glob: StringProperty(default="*.obj", options={"HIDDEN"})
    use_staged_manifest: BoolProperty(name="Use Staged Studio Manifest (if no sidecar)", default=True)

    def execute(self, context):
        conv = _load_converter_module()
        props = context.scene.rbx_bridge
        obj_path = os.path.abspath(self.filepath)
        _STATE.last_import_dir = os.path.dirname(obj_path)

        sidecar = conv.find_sidecar_manifest(obj_path)
        manifest_data = None
        if sidecar is None and self.use_staged_manifest and _STATE.staged_manifest is not None:
            manifest_data = _STATE.staged_manifest

        scale_override, pivot_override, mat_override = _resolve_import_overrides(props)
        obj_base, _ = os.path.splitext(obj_path)
        save_blend = f"{obj_base}.blend" if props.auto_save_blend else None
        split_obj = f"{obj_base}_Split.obj" if props.auto_write_split_obj else None

        try:
            res = conv.import_roblox_export_into_scene(
                obj_path=obj_path,
                manifest_path=sidecar,
                manifest_data=manifest_data,
                scale_override=scale_override,
                pivot_mode=pivot_override,
                material_mode=mat_override,
                clear_scene=bool(props.clear_scene_on_import),
                save_blend_path=save_blend,
                write_split_obj_path=split_obj,
                out_root_dir=os.path.dirname(obj_path),
                create_parent_empties=bool(props.create_parent_empties),
                build_combined_fleet_blend=bool(props.build_combined_fleet_blend),
                add_shading_modifiers=bool(props.add_shading_modifiers),
                edge_split_angle_deg=math.degrees(props.edge_split_angle),
            )
        except Exception as exc:
            self.report({"ERROR"}, f"Roblox import failed: {exc}")
            return {"CANCELLED"}

        with _STATE.lock:
            if res.get("batch"):
                _STATE.last_blend_path = res.get("fleet_blend_path") or res.get("out_root_dir") or ""
                _STATE.last_status = f"Batch OK: {res['cars_processed']} cars, {res['total_objects']} parts"
            else:
                _STATE.last_blend_path = res.get("blend_path") or ""
                _STATE.last_status = (
                    f"Imported {res['root_name']}: {res['imported_objects']} parts, "
                    f"{res['collections_created']} collections"
                )
        self.report({"INFO"}, _STATE.last_status)
        return {"FINISHED"}


class RBXBRIDGE_OT_batch_convert_folder(bpy.types.Operator):
    bl_idname = "rbx_bridge.batch_convert_folder"
    bl_label = "Batch Convert Folder of .obj Files"

    directory: StringProperty(subtype="DIR_PATH")

    def invoke(self, context, event):
        self.directory = context.scene.rbx_bridge.export_dir or DEFAULT_EXPORT_DIR
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        conv = _load_converter_module()
        props = context.scene.rbx_bridge
        scale_override, pivot_override, mat_override = _resolve_import_overrides(props)
        try:
            res = conv.batch_convert_obj_folder(
                self.directory,
                scale_override=scale_override,
                pivot_mode=pivot_override,
                material_mode=mat_override,
                add_shading_modifiers=bool(props.add_shading_modifiers),
                edge_split_angle_deg=math.degrees(props.edge_split_angle),
            )
        except Exception as exc:
            self.report({"ERROR"}, f"Batch folder convert failed: {exc}")
            return {"CANCELLED"}
        _STATE.last_status = f"Folder Batch OK: {res['files_converted']} file(s) converted"
        self.report({"INFO"}, _STATE.last_status)
        return {"FINISHED"}


class RBXBRIDGE_OT_split_obj_only(bpy.types.Operator, ImportHelper):
    bl_idname = "rbx_bridge.split_obj_only"
    bl_label = "Fix Raw Studio .obj -> Multi-Object _Split.obj"

    filename_ext = ".obj"
    filter_glob: StringProperty(default="*.obj", options={"HIDDEN"})

    def execute(self, context):
        conv = _load_converter_module()
        props = context.scene.rbx_bridge
        obj_path = os.path.abspath(self.filepath)
        sidecar = conv.find_sidecar_manifest(obj_path)
        manifest = conv.load_manifest(sidecar) if sidecar else _STATE.staged_manifest
        scale = 0.28 if props.unit_mode == "METERS" else (1.0 if props.unit_mode == "STUDS" else 0.28)
        try:
            if conv.is_batch_manifest(manifest):
                cars = conv.split_batch_obj_per_car(
                    obj_path, manifest, os.path.dirname(obj_path), scale_override=scale
                )
                _STATE.last_status = f"Split batch into {len(cars)} car folders!"
            else:
                dst = os.path.splitext(obj_path)[0] + "_Split.obj"
                res = conv.rewrite_split_obj(obj_path, dst, manifest=manifest, scale=scale)
                _STATE.last_split_obj_path = res["dst_obj"]
                _STATE.last_status = f"Wrote {res['objects']} separate objects -> {os.path.basename(dst)}"
        except Exception as exc:
            self.report({"ERROR"}, f"Split OBJ failed: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, _STATE.last_status)
        return {"FINISHED"}


class RBXBRIDGE_OT_open_export_dir(bpy.types.Operator):
    bl_idname = "rbx_bridge.open_export_dir"
    bl_label = "Open Export Folder"

    def execute(self, context):
        d = context.scene.rbx_bridge.export_dir or DEFAULT_EXPORT_DIR
        os.makedirs(d, exist_ok=True)
        bpy.ops.wm.path_open(filepath=d)
        return {"FINISHED"}


def _schedule_open_or_import_obj(obj_path: str, timeout_s: float = 180.0) -> None:
    """Opens the matching .blend once it finishes being created (or converts & opens if none exists)."""
    abs_obj = os.path.abspath(obj_path)
    started = time.time()

    def _tick() -> Optional[float]:
        conv = _load_converter_module()
        with _STATE.lock:
            state = _STATE.job_state
            busy_with_export = state in ("staged", "writing", "importing")
            bridge_blend = _STATE.last_blend_path

        # If the bridge is currently building the .blend, wait cleanly until it finishes
        if busy_with_export and (time.time() - started) < timeout_s:
            return 0.5

        match = conv.find_matching_blend_for_obj(abs_obj)
        if not match and bridge_blend and conv.is_valid_blend_file(bridge_blend):
            if os.path.normcase(os.path.dirname(bridge_blend)) == os.path.normcase(os.path.dirname(abs_obj)):
                match = bridge_blend

        if match and conv.is_valid_blend_file(match):
            if os.path.normcase(os.path.abspath(bpy.data.filepath or "")) != os.path.normcase(os.path.abspath(match)):
                bpy.ops.wm.open_mainfile(filepath=match)
            return None

        # Check if a .blend@ temp write is still in progress
        stem = re.sub(r"(_Split|_Import)$", "", os.path.splitext(os.path.basename(abs_obj))[0], flags=re.IGNORECASE)
        pending_lock = os.path.join(os.path.dirname(abs_obj), f"{stem}.blend@")
        if os.path.exists(pending_lock) and (time.time() - started) < timeout_s:
            return 0.5

        # No .blend exists yet -> convert Roblox OBJ (or standard import for non-Roblox OBJ)
        if conv.is_roblox_obj_file(abs_obj):
            _execute_import_for_file(abs_obj)
        else:
            bpy.ops.wm.obj_import(filepath=abs_obj)
        return None

    bpy.app.timers.register(_tick, first_interval=0.1)


class RBXBRIDGE_OT_open_or_import_obj(bpy.types.Operator):
    bl_idname = "rbx_bridge.open_or_import_obj"
    bl_label = "Open Matching .blend / Import Roblox OBJ"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})

    def invoke(self, context, event):
        if self.filepath:
            return self.execute(context)
        return {"CANCELLED"}

    def execute(self, context):
        if not self.filepath or not os.path.isfile(self.filepath):
            return {"CANCELLED"}
        _schedule_open_or_import_obj(self.filepath)
        self.report({"INFO"}, f"Opening / converting {os.path.basename(self.filepath)}...")
        return {"FINISHED"}


@bpy.app.handlers.persistent
def _on_load_post_fail(filepath: str = "", *_args: Any) -> None:
    """Auto-recovers if a user tries File -> Open on a .obj by opening its .blend once ready."""
    try:
        if isinstance(filepath, str) and filepath.lower().endswith(".obj") and os.path.isfile(filepath):
            _schedule_open_or_import_obj(filepath)
    except Exception:
        pass


_FILE_HANDLERS: Tuple[Any, ...] = ()
if hasattr(bpy.types, "FileHandler"):
    class RBXBRIDGE_FH_obj(bpy.types.FileHandler):
        bl_idname = "RBXBRIDGE_FH_obj"
        bl_label = "Roblox Exporter: Open .blend / Import OBJ"
        bl_import_operator = "rbx_bridge.open_or_import_obj"
        bl_file_extensions = ".obj"

        @classmethod
        def poll_drop(cls, context):
            return context.area is not None and context.area.type == "VIEW_3D"

    _FILE_HANDLERS = (RBXBRIDGE_FH_obj,)


class RBXBRIDGE_PT_panel(bpy.types.Panel):
    bl_label = "Roblox Studio Exporter"
    bl_idname = "RBXBRIDGE_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Roblox Export"

    def draw(self, context):
        layout = self.layout
        props = context.scene.rbx_bridge

        box = layout.box()
        row = box.row(align=True)
        icon = "CHECKMARK" if _STATE.running else "CANCEL"
        row.label(text="Studio Bridge: " + ("ONLINE" if _STATE.running else "OFFLINE"), icon=icon)
        row.operator(
            "rbx_bridge.toggle_server",
            text="Stop" if _STATE.running else "Start",
            icon="PAUSE" if _STATE.running else "PLAY",
        )
        col = box.column(align=True)
        col.scale_y = 0.85
        col.label(text=_STATE.last_status)
        if _STATE.last_detail:
            col.label(text=_STATE.last_detail)

        sbox = layout.box()
        sbox.label(text="Import Settings", icon="PREFERENCES")
        sbox.prop(props, "export_dir", text="Folder")
        sbox.prop(props, "unit_mode")
        sbox.prop(props, "pivot_mode")
        sbox.prop(props, "material_mode")
        sbox.prop(props, "create_parent_empties")
        sbox.prop(props, "build_combined_fleet_blend")
        sbox.prop(props, "auto_save_blend")
        sbox.prop(props, "auto_write_split_obj")
        sbox.prop(props, "clear_scene_on_import")
        sbox.prop(props, "add_shading_modifiers")
        if props.add_shading_modifiers:
            sbox.prop(props, "edge_split_angle")

        abox = layout.box()
        abox.label(text="Actions", icon="IMPORT")
        row_main = abox.row()
        row_main.scale_y = 1.35
        row_main.operator("rbx_bridge.import_obj", text="Import Roblox Model / Batch (.obj)", icon="MESH_DATA")
        abox.operator("rbx_bridge.batch_convert_folder", text="Batch Convert Folder of .obj Files", icon="DOCUMENTS")
        abox.operator("rbx_bridge.split_obj_only", text="Fix Raw .obj -> Multi-Object .obj", icon="FILE_REFRESH")
        abox.operator("rbx_bridge.open_export_dir", text="Open Export Folder", icon="FILE_FOLDER")


def _menu_func_import(self, context):
    self.layout.operator(RBXBRIDGE_OT_import_obj.bl_idname, text="Roblox Studio Model / Batch (.obj + Collections)")


_CLASSES = (
    RBXBRIDGE_PG_settings,
    RBXBRIDGE_OT_toggle_server,
    RBXBRIDGE_OT_import_obj,
    RBXBRIDGE_OT_batch_convert_folder,
    RBXBRIDGE_OT_split_obj_only,
    RBXBRIDGE_OT_open_export_dir,
    RBXBRIDGE_OT_open_or_import_obj,
    RBXBRIDGE_PT_panel,
) + _FILE_HANDLERS


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.rbx_bridge = bpy.props.PointerProperty(type=RBXBRIDGE_PG_settings)
    bpy.types.TOPBAR_MT_file_import.append(_menu_func_import)
    if _on_load_post_fail not in bpy.app.handlers.load_post_fail:
        bpy.app.handlers.load_post_fail.append(_on_load_post_fail)
    os.makedirs(DEFAULT_EXPORT_DIR, exist_ok=True)
    start_bridge_server(DEFAULT_PORT)


def unregister():
    stop_bridge_server()
    try:
        bpy.types.TOPBAR_MT_file_import.remove(_menu_func_import)
    except Exception:
        pass
    try:
        while _on_load_post_fail in bpy.app.handlers.load_post_fail:
            bpy.app.handlers.load_post_fail.remove(_on_load_post_fail)
    except Exception:
        pass
    if hasattr(bpy.types.Scene, "rbx_bridge"):
        del bpy.types.Scene.rbx_bridge
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
