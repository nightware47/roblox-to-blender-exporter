# Roblox Studio -> Blender Hierarchy Exporter

1-click Roblox Studio plugin + Blender 4.0+/5.x add-on that exports vehicles and complex Models from Roblox Studio into Blender **as separate, welded meshes inside their exact original nested Collections** — fixing every limitation of Studio's built-in OBJ export.

---

## Why This Exists

Roblox Studio's default `Export Selection...` (`.obj`) breaks complex models like vehicles:
- Writes zero `o` (object) headers, so Blender merges the entire car into **1 joined object**.
- Flattens the entire Explorer hierarchy (`Body`, `Glass`, `Lights -> Brake / Headlights / Indicators`, `Wheels -> FL / FR / RL / RR`).
- Dumps every part's origin at world `(0, 0, 0)` and leaves vertices unwelded along UV/smoothing seams.
- Downsamples textures to blurry `32x32`–`64x64` mipmaps, exports disabled `Transparency = 1` decals as extra sliced geometry, and writes broken `.mtl` glow (`Ke 1 1 1`) and `128x2048` plastic strips.

## What This Toolset Does Automatically

- **1-Click Studio Toolbar Button (`Export Selected`)** — select 1 car, Shift-select multiple cars, or select an entire Folder (works straight from `Workspace`, `ServerStorage`, or `ReplicatedStorage`).
- **Exact 1:1 Nested Blender Collections** — recreates every Roblox `Model`, `Folder`, and nested wheel container (including empty models and UTF-8 / Cyrillic names).
- **Separate Welded Meshes + Edge Split & Weighted Normals** — every Roblox `BasePart` imports as its own object with coincident seam vertices welded (`0.15 mm`), UVs preserved, zero cyan `sharp_edge` artifacts, clean `Shade Smooth`, and non-destructive **EdgeSplit (`30°`) + WeightedNormal (`Face Area`, `Weight 50`)** modifiers attached to every mesh object.
- **True Per-Part Pivots (`CFrame`) & Grounding** — centers each vehicle at `(0, 0, 0)` flush on `Z = 0` facing `+Y` forward (`0.28 m/stud` real-world meters or `1:1` studs), with every object's Origin set to its real Roblox part `CFrame`.
- **Crisp 700px Official Roblox Textures + Clean PBR Materials** — automatically strips disabled `Transparency = 1` decals (preventing split tires and dark livery blotches), upgrades `TextureID` / visible `Decal` / `SurfaceAppearance` textures to crisp 700px PNGs packed inside the `.blend`, replaces `128x2048` procedural plastic strips with clean Principled BSDF paint/metal/neon/blended glass shaders.
- **Zero-Friction Auto-Import From Any Save Folder** — detects the saved `.obj` anywhere on Windows via Recent shortcuts + watched folders, waits non-blockingly for large Studio writes (40–100 MB+), imports automatically, saves both `<Name>.blend` and universal multi-object `<Name>_Split.obj` (with `/` collection paths), and cleans up Studio's temporary staging copy when done.
- **Smart `.obj` Click / Drag-and-Drop Opener (Zero "Not a valid Blender file" Error)** — clicking/double-clicking an exported `.obj` in Windows Explorer (or dragging it onto Blender's 3D Viewport / trying `File > Open`) waits automatically if the `.blend` is still being created and opens the matching `.blend` cleanly (or converts & opens it if no `.blend` exists yet).
- **Multi-Car Batch Mode** — select multiple cars (or a Vehicles folder), click **Export Selected** once, save 1 `.obj`, and Blender splits each car into its own centered `<CarName>/<CarName>.blend` + `<CarName>_Split.obj` folder plus an optional combined `Fleet_<N>_Cars.blend`.

---

## Quick Install (Windows — 1 Click)

1. Download or clone this repo and **double-click `Install.bat`** (or run PowerShell):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   ```
   This automatically installs all three components in the right per-user folders (no admin required):
   - **Roblox Studio plugin** -> `%LOCALAPPDATA%\Roblox\Plugins\RobloxBlenderExporter.rbxmx`
   - **Blender 4.x / 5.x add-on** -> `%APPDATA%\Blender Foundation\Blender\<ver>\scripts\addons\roblox_studio_bridge\`
   - **Windows Smart `.obj` Opener** -> `%LOCALAPPDATA%\RobloxBlenderExporter\RobloxObjOpener.exe` (compiled automatically via Windows's built-in `.NET` compiler and registered under `HKCU` + right-click Explorer menu; pass `-SkipObjAssociation` to `install.ps1` to skip)
2. **In Blender (4.0+ / 5.x):** `Edit > Preferences > Add-ons` -> search **Roblox Studio Hierarchy Exporter Bridge** -> enable it. *(Or install manually via `Install from Disk...` -> `dist/roblox_studio_bridge.zip`.)*
3. **In Roblox Studio:** Open or reopen Studio -> go to the **Plugins** tab -> you'll see the **Export to Blender** toolbar (**Export Selected** + **Options**).
4. **Windows 10/11 Smart `.obj` Double-Click (1-time, if `.obj` was already pinned to another app):**
   - If your PC already pinned `.obj` to raw `blender.exe` or 3D Viewer, the installer will let you know. Do this **once**:
     **Right-click any `.obj` -> Open with -> Choose another app -> `Blender (Roblox Smart OBJ Opener)` -> Always**.
   - *(On fresh PCs without an existing `.obj` override, double-clicking `.obj` works automatically; you also get a right-click **`Open in Blender (.blend / Roblox Hierarchy)`** menu item immediately.)*

### Manual Install (Any OS)
- **Roblox Studio Plugin:** Copy `studio-plugin/RobloxBlenderExporter.rbxmx` into `%LOCALAPPDATA%\Roblox\Plugins\` (Windows) or `~/Documents/Roblox/Plugins/` (macOS).
- **Blender Add-on:** In Blender, `Edit > Preferences > Add-ons > Install from Disk...` and select `dist/roblox_studio_bridge.zip`, then enable **Roblox Studio Hierarchy Exporter Bridge**. *(Includes built-in `.obj` drag-and-drop and `File > Open` auto-recovery on all operating systems.)*

---

## Usage

1. Keep **Blender** open (check **3D Viewport Sidebar (`N`) -> Roblox Export** — bridge shows **ONLINE** on `localhost:28847`).
2. In **Roblox Studio**, select any car/model (or multiple cars / a folder) and click **Plugins -> Export to Blender -> Export Selected**.
   - Click **Allow** once if Roblox Studio prompts for HTTP access to `http://localhost:28847`.
3. Choose any save location & filename in Studio's Save dialog and click **Save**.
4. Wait while Studio finishes writing the `.obj` — **do not manually import**; Blender automatically detects it, builds the full hierarchical `.blend` + `_Split.obj`, frames the viewport, and Studio removes the temporary staging clone automatically.

> **Opening saved files later:** Double-click the generated **`.blend`** file — or double-click the **`.obj`** file directly! With `install.ps1` installed (and the Blender add-on enabled), clicking a `.obj` automatically waits for its `.blend` to finish creating (if still converting) and opens the `.blend` cleanly with zero `"not a valid Blender file"` error. *(Pass `-SkipObjAssociation` to `install.ps1` if you prefer not to register the Windows `.obj` handler.)*

---

## Standalone CLI

You can also run the converter headlessly without the live bridge:

```powershell
# Pure Python: rewrite any Studio .obj into a multi-object *_Split.obj (no Blender required)
python cli/convert.py --split-only --obj car.obj --manifest car.rbxexport.json

# Headless Blender: build .blend + _Split.obj (EdgeSplit 30° + WeightedNormal on every object by default)
blender -b --python cli/convert.py -- --obj car.obj --edge-split-angle 30

# Headless Blender: batch convert an entire folder of .obj files
blender -b --python cli/convert.py -- --batch-dir .\my_exports
```

---

## Repository Structure

```text
├── Install.bat                                 # Double-click Windows installer launcher
├── install.ps1                                 # 1-click Windows installer (plugin + add-on + smart .obj opener)
├── studio-plugin/
│   ├── RobloxBlenderExporter.rbxmx             # Ready-to-use Studio local plugin
│   ├── RobloxBlenderExporter.lua               # Plugin Luau source
│   └── build_rbxmx.py                          # Rebuilds .rbxmx from .lua
├── blender-addon/
│   ├── roblox_studio_bridge/
│   │   ├── __init__.py                         # Blender add-on UI, localhost bridge, FileHandler & load_post_fail recovery
│   │   └── converter.py                        # Hierarchy, pivots, HD textures, welding, EdgeSplit+WeightedNormal, batch engine
│   └── build_addon_zip.py                      # Builds dist/roblox_studio_bridge.zip
├── windows-opener/
│   ├── RobloxObjOpener.cs                      # Native zero-console WinExe launcher (compiled by install.ps1 via built-in csc.exe)
│   ├── open_obj_in_blender.vbs                 # Fallback silent VBS launcher
│   ├── open_obj_in_blender.py                  # Waits for .blend creation, focuses/opens .blend or launches startup importer
│   └── blender_startup_open_obj.py             # Blender startup fallback importer for raw .obj files
├── dist/
│   └── roblox_studio_bridge.zip                # Ready-to-install Blender add-on zip
└── cli/
    └── convert.py                              # Standalone CLI entry point
```

## License

MIT — see [LICENSE](LICENSE).
