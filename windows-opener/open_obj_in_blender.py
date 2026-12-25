"""Smart Windows .obj opener for Roblox Studio -> Blender Hierarchy Exporter.

When you click / double-click a .obj file in Windows Explorer:
  1. If the live Blender bridge (localhost:28847) is currently creating the .blend
     file (or a .blend@ temp write is in progress), waits silently until the .blend
     finishes writing and validates cleanly.
  2. Once the matching .blend file exists and is valid, opens that .blend directly
     in Blender (or focuses the open Blender window if that .blend is already loaded)
     — completely avoiding Blender's "The file is not a valid Blender file." error!
  3. If no .blend exists yet, launches Blender with a startup import script that
     either builds the full Roblox Studio hierarchical .blend (with EdgeSplit +
     WeightedNormal + HD textures + nested Collections) or imports a standard .obj.
"""

from __future__ import annotations

import argparse
import ctypes
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import converter as _conv

BRIDGE_STATUS_URL = "http://localhost:28847/status"
DEFAULT_WAIT_TIMEOUT_S = 180.0


def _query_bridge_status(timeout: float = 0.35) -> Optional[Dict[str, Any]]:
    try:
        req = urllib.request.Request(BRIDGE_STATUS_URL, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _parse_exe_from_command(cmd: str) -> Optional[str]:
    if not cmd:
        return None
    m = re.match(r'^\s*"([^"]+\.exe)"', cmd, flags=re.IGNORECASE)
    if m and os.path.isfile(m.group(1)):
        return m.group(1)
    m2 = re.match(r"^\s*([^\s]+\.exe)", cmd, flags=re.IGNORECASE)
    if m2 and os.path.isfile(m2.group(1)):
        return m2.group(1)
    return None


def find_blender_executables() -> Tuple[Optional[str], Optional[str]]:
    """Returns (blender_exe, blender_launcher_exe) discovered from Registry, Steam, Program Files, or PATH."""
    candidates: List[str] = []

    if os.name == "nt":
        try:
            import winreg

            # Check registered .blend ProgIDs (e.g. blender.5.3, blendfile)
            for root_key, sub in (
                (winreg.HKEY_CLASSES_ROOT, ".blend"),
                (winreg.HKEY_CURRENT_USER, r"Software\Classes\.blend"),
            ):
                try:
                    with winreg.OpenKey(root_key, sub) as k:
                        prog_id, _ = winreg.QueryValueEx(k, "")
                    if prog_id:
                        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command") as ck:
                            cmd, _ = winreg.QueryValueEx(ck, "")
                        exe = _parse_exe_from_command(str(cmd))
                        if exe:
                            candidates.append(exe)
                except OSError:
                    pass

            for root_key, sub in (
                (winreg.HKEY_CURRENT_USER, r"Software\Classes\Applications\blender.exe\shell\open\command"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\Classes\Applications\blender.exe\shell\open\command"),
            ):
                try:
                    with winreg.OpenKey(root_key, sub) as ck:
                        cmd, _ = winreg.QueryValueEx(ck, "")
                    exe = _parse_exe_from_command(str(cmd))
                    if exe:
                        candidates.append(exe)
                except OSError:
                    pass
        except Exception:
            pass

    # Common Steam & Blender Foundation install locations (newest version first)
    steam_dir = r"C:\Program Files (x86)\Steam\steamapps\common\Blender"
    if os.path.isdir(steam_dir):
        candidates.append(os.path.join(steam_dir, "blender.exe"))
        candidates.append(os.path.join(steam_dir, "blender-launcher.exe"))

    for bf_root in (r"C:\Program Files\Blender Foundation", r"C:\Program Files (x86)\Blender Foundation"):
        if os.path.isdir(bf_root):
            for hit in sorted(glob.glob(os.path.join(bf_root, "Blender *", "blender.exe")), reverse=True):
                candidates.append(hit)

    which_bl = shutil.which("blender")
    if which_bl:
        candidates.append(which_bl)

    blender_exe: Optional[str] = None
    launcher_exe: Optional[str] = None
    for cand in candidates:
        if not cand or not os.path.isfile(cand):
            continue
        low = os.path.basename(cand).lower()
        folder = os.path.dirname(cand)
        if low == "blender-launcher.exe":
            launcher_exe = launcher_exe or cand
            sib = os.path.join(folder, "blender.exe")
            if os.path.isfile(sib):
                blender_exe = blender_exe or sib
        elif low == "blender.exe":
            blender_exe = blender_exe or cand
            sib = os.path.join(folder, "blender-launcher.exe")
            if os.path.isfile(sib):
                launcher_exe = launcher_exe or sib
        if blender_exe and launcher_exe:
            break

    return blender_exe, launcher_exe


def _focus_window_by_pid(target_pid: int) -> bool:
    """Brings an existing top-level Blender window for target_pid to the foreground on Windows."""
    if os.name != "nt" or target_pid <= 0:
        return False
    try:
        user32 = ctypes.windll.user32
        matched: List[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == target_pid:
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    matched.append(hwnd)
                    return False
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not matched:
            return False
        hwnd = matched[0]
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _is_blend_stable_and_valid(blend_path: str) -> bool:
    if not _conv.is_valid_blend_file(blend_path):
        return False
    try:
        st1 = os.stat(blend_path)
        if (time.time() - st1.st_mtime) < 2.5:
            time.sleep(0.3)
            if not _conv.is_valid_blend_file(blend_path):
                return False
            st2 = os.stat(blend_path)
            if st1.st_size != st2.st_size or st1.st_mtime != st2.st_mtime:
                return False
        return True
    except OSError:
        return False


def _bridge_is_busy_for_obj(status: Optional[Dict[str, Any]], abs_obj: str) -> bool:
    if not status or not status.get("ok"):
        return False
    state = str(status.get("state") or "")
    if state not in ("staged", "writing", "importing"):
        return False
    det = str(status.get("detected_obj_path") or status.get("last_obj_path") or "")
    if det:
        if os.path.normcase(os.path.abspath(det)) == os.path.normcase(abs_obj):
            return True
        if os.path.normcase(os.path.dirname(os.path.abspath(det))) == os.path.normcase(os.path.dirname(abs_obj)):
            return True
    # If staged/writing/importing and obj is freshly written (within last 120s), assume it belongs to this export
    try:
        if (time.time() - os.path.getmtime(abs_obj)) <= 120.0:
            return True
    except OSError:
        pass
    return False


def _has_pending_blend_write(abs_obj: str) -> bool:
    parent = os.path.dirname(abs_obj)
    stem = re.sub(r"(_Split|_Import)$", "", os.path.splitext(os.path.basename(abs_obj))[0], flags=re.IGNORECASE)
    if os.path.exists(os.path.join(parent, f"{stem}.blend@")):
        return True
    try:
        for entry in os.scandir(parent):
            if entry.name.lower().endswith(".blend@"):
                return True
    except OSError:
        pass
    return False


def resolve_action_for_obj(obj_path: str, timeout_s: float = DEFAULT_WAIT_TIMEOUT_S) -> Dict[str, Any]:
    """Resolves whether to focus an open Blender window, open a matching .blend, or import the .obj."""
    abs_obj = os.path.abspath(obj_path)
    if not os.path.isfile(abs_obj):
        return {"action": "missing", "obj_path": abs_obj}

    started = time.time()
    status = _query_bridge_status()

    # If the .obj was JUST created (< 3s ago) and the live bridge is idle/staged, give it a brief moment
    # to pick up the file and begin converting before deciding no .blend is coming.
    try:
        obj_age = time.time() - os.path.getmtime(abs_obj)
    except OSError:
        obj_age = 999.0

    if status and obj_age < 3.0 and not _conv.find_matching_blend_for_obj(abs_obj):
        for _ in range(4):
            time.sleep(0.45)
            status = _query_bridge_status()
            if _bridge_is_busy_for_obj(status, abs_obj) or _conv.find_matching_blend_for_obj(abs_obj):
                break

    # Wait cleanly while the live bridge (or another Blender save) is creating the .blend file!
    while (time.time() - started) < timeout_s:
        busy = _bridge_is_busy_for_obj(status, abs_obj) or _has_pending_blend_write(abs_obj)
        if not busy:
            break
        time.sleep(0.45)
        status = _query_bridge_status()

    # Look for the finished .blend file (from disk OR reported by the bridge)
    blend_path = _conv.find_matching_blend_for_obj(abs_obj)
    if not blend_path and status:
        cand = str(status.get("blend_path") or "")
        if cand and os.path.normcase(os.path.dirname(os.path.abspath(cand))) == os.path.normcase(os.path.dirname(abs_obj)):
            if _conv.is_valid_blend_file(cand):
                blend_path = os.path.abspath(cand)

    if blend_path and _is_blend_stable_and_valid(blend_path):
        # If the live Blender session already has this exact .blend open, focus it cleanly!
        if status and status.get("ok"):
            active_blend = str(status.get("active_blend_path") or "")
            pid = int(status.get("pid") or 0)
            if active_blend and os.path.normcase(os.path.abspath(active_blend)) == os.path.normcase(blend_path):
                return {"action": "focus_existing", "blend_path": blend_path, "pid": pid, "obj_path": abs_obj}
        return {"action": "open_blend", "blend_path": blend_path, "obj_path": abs_obj}

    # No .blend exists yet -> launch Blender with startup importer (Roblox hierarchy or generic OBJ)
    return {
        "action": "import_in_blender",
        "obj_path": abs_obj,
        "is_roblox_obj": _conv.is_roblox_obj_file(abs_obj),
    }


def _launch_detached(cmd: List[str]) -> None:
    kwargs: Dict[str, Any] = {"close_fds": True}
    if os.name == "nt":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(cmd, **kwargs)


def main() -> int:
    parser = argparse.ArgumentParser(description="Open a .obj file in Blender via its matching .blend (waiting if being created).")
    parser.add_argument("obj_path", help="Path to the clicked .obj file.")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved action JSON without launching Blender.")
    parser.add_argument("--timeout", type=float, default=DEFAULT_WAIT_TIMEOUT_S, help="Max wait seconds for .blend creation.")
    args = parser.parse_args()

    plan = resolve_action_for_obj(args.obj_path, timeout_s=args.timeout)
    blender_exe, launcher_exe = find_blender_executables()
    plan["blender_exe"] = blender_exe
    plan["launcher_exe"] = launcher_exe

    if args.dry_run:
        print(json.dumps(plan, indent=2))
        return 0

    action = plan.get("action")
    if action == "focus_existing":
        if _focus_window_by_pid(int(plan.get("pid") or 0)):
            return 0
        # Fallback if window couldn't be focused
        action = "open_blend"

    if action == "open_blend":
        exe = launcher_exe or blender_exe
        if exe:
            _launch_detached([exe, plan["blend_path"]])
        return 0

    if action == "import_in_blender":
        exe = blender_exe or launcher_exe
        startup_py = os.path.join(SCRIPT_DIR, "blender_startup_open_obj.py")
        if exe and os.path.isfile(startup_py):
            _launch_detached([exe, "--python", startup_py, "--", plan["obj_path"]])
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
