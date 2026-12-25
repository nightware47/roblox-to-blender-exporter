"""Standalone CLI wrapper around roblox_studio_bridge.converter.

Examples:
    # Split/fix a Studio OBJ without Blender (pure Python):
    python cli/convert.py --split-only --obj car.obj --manifest car.rbxexport.json

    # Build .blend + _Split.obj headlessly inside Blender:
    blender -b --python cli/convert.py -- --obj car.obj
    blender -b --python cli/convert.py -- --batch-dir ./my_exports
"""

from __future__ import annotations

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_PARENT = os.path.join(REPO_ROOT, "blender-addon")
if PKG_PARENT not in sys.path:
    sys.path.insert(0, PKG_PARENT)

from roblox_studio_bridge.converter import main

if __name__ == "__main__":
    raise SystemExit(main())
