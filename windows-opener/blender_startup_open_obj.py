"""Blender startup helper invoked by open_obj_in_blender.py when clicking a raw .obj
that does not have a companion .blend file yet.

Runs cleanly on a short timer after UI initialization so Blender opens with zero
'The file is not a valid Blender file.' popup.
"""

from __future__ import annotations

import os
import sys

import bpy

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)


def _get_target_obj() -> str:
    argv = sys.argv
    if "--" in argv:
        tail = argv[argv.index("--") + 1 :]
        if tail:
            return os.path.abspath(tail[0])
    return ""


def _run_import() -> None:
    obj_path = _get_target_obj()
    if not obj_path or not os.path.isfile(obj_path):
        return None

    import converter as conv

    # Re-check in case a companion .blend finished creating while Blender was launching
    existing_blend = conv.find_matching_blend_for_obj(obj_path)
    if existing_blend and conv.is_valid_blend_file(existing_blend):
        bpy.ops.wm.open_mainfile(filepath=existing_blend)
        return None

    if conv.is_roblox_obj_file(obj_path):
        base, _ = os.path.splitext(obj_path)
        conv.import_roblox_export_into_scene(
            obj_path=obj_path,
            clear_scene=True,
            save_blend_path=f"{base}.blend",
            write_split_obj_path=f"{base}_Split.obj",
            out_root_dir=os.path.dirname(obj_path),
            add_shading_modifiers=True,
            edge_split_angle_deg=30.0,
        )
    else:
        conv._clear_current_scene_data()
        bpy.ops.wm.obj_import(filepath=obj_path)
        conv._frame_3d_viewports([o for o in bpy.data.objects if o.type == "MESH"])

    # Switch 3D viewports to Material Preview so colors, textures, glass, and lightbars display immediately
    if bpy.context.window_manager is not None:
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    for sp in area.spaces:
                        if sp.type == "VIEW_3D":
                            try:
                                sp.shading.type = "MATERIAL"
                            except Exception:
                                pass
    return None


bpy.app.timers.register(_run_import, first_interval=0.15)
