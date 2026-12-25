"""Package blender-addon/roblox_studio_bridge/ into dist/roblox_studio_bridge.zip for Blender."""

from __future__ import annotations

import os
import zipfile


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(here)
    pkg_dir = os.path.join(here, "roblox_studio_bridge")
    dist_dir = os.path.join(repo_root, "dist")
    os.makedirs(dist_dir, exist_ok=True)
    zip_path = os.path.join(dist_dir, "roblox_studio_bridge.zip")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(pkg_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in sorted(files):
                if fn.endswith(".pyc"):
                    continue
                full = os.path.join(root, fn)
                arc = os.path.relpath(full, here).replace("\\", "/")
                zf.write(full, arc)

    print(f"Built {zip_path} ({os.path.getsize(zip_path)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
