# code2video

Declarative **spec → headless Blender → MP4** render engine.

Write a YAML scene once; `c2v` compiles it into a render plan, builds the
scene inside Blender with no GUI, renders PNG frames, and encodes a video
with ffmpeg. Every run produces a manifest with the spec hash, Blender
version, frame count, and timings.

```
spec.yaml ──► compiler ──► plan.json ──► Blender (background) ──► frames ──► ffmpeg ──► out.mp4
```

## Quickstart

```bash
# 1. install (editable)
python3 -m venv .venv
.venv/bin/pip install -e .

# 2. check the environment
.venv/bin/c2v doctor

# 3. validate the example spec
.venv/bin/c2v validate scenes/seashore.yaml

# 4. render (preview = half res, low samples, 2-second clip)
.venv/bin/c2v render scenes/seashore.yaml --preview

# 5. full quality
.venv/bin/c2v render scenes/seashore.yaml
```

Output defaults to the `render.output` path next to the spec
(`scenes/seashore_walk.mp4`). Use `-o out.mp4` to override.

Two examples ship with the repo:

| Spec | Shows |
|------|-------|
| `scenes/seashore.yaml` | Procedural beach + unrigged character with `slide_x` (dolly, not a walk cycle) |
| `scenes/michelle_dance.yaml` | `clip` mode: a Mixamo-rigged GLB playing its baked `SambaDance_Character` action |
| `scenes/ual_walk.yaml` | Real walk cycle: looped `Walk_Loop` clip + root travel, camera following |
| `scenes/bikini_walk.yaml` | The bikini scan auto-rigged with MIA, UAL walk retargeted onto it, on the seashore |
| `scenes/beach_party.yaml` | Multi-character static shot: two UAL mannequins (dance + idle), Michelle samba, and the rigged scan walking across behind them |

Blender is discovered on `PATH` or via `C2V_BLENDER=/path/to/blender`.

## Model assets

Character `.glb` models are **not included** in this repo: they are
third-party assets under their own licenses. The example specs reference
files under `assets/models/` (e.g. `UAL1_Standard.glb`, `Michelle.glb`) —
place your own rigged GLB characters there, or point a spec's
`models[].file` at any GLB you have the rights to use. Run
`c2v inspect <model>.glb` to check its armatures and actions.

## CLI

| Command | Purpose |
|---------|---------|
| `c2v render SPEC [-o OUT] [--preview] [--keep-frames]` | Render the spec to video |
| `c2v validate SPEC` | Parse spec, check referenced assets exist |
| `c2v inspect MODEL.glb` | Report armatures and actions in an asset |
| `c2v doctor` | Check Blender + ffmpeg versions |

`inspect` is the fastest way to answer "can this model actually walk?"
A GLB with no armature and no actions cannot — it can only be transformed
statically (the `slide_x` animation kind).

## Spec reference

```yaml
scene:
  name: seashore
  environment:
    background_color: [0.55, 0.75, 0.95]   # linear RGB
    strength: 1.4
    hdri: assets/hdri/sunset.hdr           # optional, overrides color

  ground:                                  # optional
    size: 400
    position: [0, 0, 0]
    material:
      color: [0.76, 0.65, 0.45]
      roughness: 0.95
      variation: 0.18      # procedural colour variation (0 = flat)
      noise_scale: 4

  water:                                   # optional
    size: 200
    position: [0, 105, 0.02]
    foam_width: 1.6        # 0 disables the shoreline foam strip
    foam_color: [0.9, 0.96, 0.96]
    material: {color: [0.02, 0.22, 0.35], roughness: 0.08, transmission: 0.55, ior: 1.33}

  models:
    - file: assets/models/character.glb    # resolved relative to the spec
      name: walker
      position: [-4, 0, 0]
      rotation: [0, 0, 0]
      scale: [1, 1, 1]
      ground: true         # lift the mesh so its lowest vertex sits at position.z
      animation:
        kind: none | slide_x | clip
        distance: 8        # slide_x: units travelled over the whole timeline
        clip: Walk         # clip: action name inside the GLB (requires a rig)
        loop: true         # clip: repeat a short cycle across the timeline
        travel: 6          # clip: move the root +X over the timeline (metres)

  camera:
    position: [0, -9, 3.2]
    look_at: [0, 0, 1.1]
    path: static | follow    # follow tracks the first model
    lens: 50

  lights:
    - {type: sun, energy: 4.0, rotation: [0.9, 0.15, 0.6]}
    - {type: area, energy: 500, position: [-6, -4, 7], size: 8}

render:
  engine: eevee | cycles
  resolution: [1280, 720]
  fps: 24
  frames: 120          # 120 / 24 = 5 seconds
  samples: 32
  output: seashore_walk.mp4
  crf: 18
  keep_frames: false
```

Vector components: Blender world space, Z-up, metres.

### Animation kinds

- **`none`** — static model.
- **`slide_x`** — translate the model root along +X at constant speed. Use
  this for unrigged meshes. It is a dolly, *not* a walk cycle.
- **`clip`** — play a named action baked into the GLB. Requires an armature.
  Check with `c2v inspect model.glb`; if `has_animation` is `false`, there
  is no clip to play. Set `loop: true` for short cycles and `travel` to move
  the model forward while the clip plays.

## Flexible characters

A static scan (most image-to-3D / photogrammetry GLBs) has no skeleton, so
it cannot walk. Use one of these open-source sources/tools to get a rigged,
animatable character:

| Tool / repo | What it gives you | Notes |
|---|---|---|
| [Quaternius Universal Animation Library](https://quaternius.com/packs/universalanimationlibrary.html) (`UAL1_Standard.glb`) | 65-bone rig, 43 CC0 clips (`Walk_Loop`, `Jog_Fwd_Loop`, `Idle_Loop`, dance, jump, swim, …) | Already wired up in `scenes/ual_walk.yaml` |
| [Make-It-Animatable](https://github.com/jasongzy/Make-It-Animatable) + [`mia-rig`](https://github.com/htdt/godogen_assets/tree/master/rig) | Auto-rig any humanoid GLB to a Mixamo skeleton + retarget a clip, CPU-only | Best path for rigging the bikini scan; ~2.5 GB weights, Python 3.11 env |
| [UniRig](https://github.com/44178/UniRig) | Skeleton + skin weights for diverse meshes (SIGGRAPH'25) | GPU, heavier setup |
| [mixamo-bulk-downloader](https://github.com/grumpydev/mixamo-bulk-downloader) | CLI to search + export Mixamo clips to FBX | Needs a Mixamo access token from a signed-in browser |
| [Meshy MCP server](https://github.com/meshy-dev/meshy-mcp-server) | Text/image → rigged character + animations via API | Paid API key; MCP for agent workflows |
| [Ready Player Me](https://docs.readyplayer.me/) | URL-addressable rigged avatars (GLB) | Free; Mixamo-compatible skeleton |
| [blender-skills](https://github.com/EL4CTEO/blender-skills) | Rigify build, bind, retarget, bake scripts | Requires Blender 5.2+ |

The renderer stays asset-agnostic: rig/retarget offline, then point a `clip`
at the resulting GLB. `c2v inspect` tells you immediately whether an asset
is animatable. Full tool-by-tool notes, licenses and setup commands are in
[`docs/flexible-characters.md`](docs/flexible-characters.md).

### End-to-end: static scan → walking character

`scenes/bikini_walk.yaml` is produced by this chain (run outside the
renderer, once per character):

```bash
# 1. auto-rig the static scan (godogen_assets checkout)
bin/mia-rig assets/models/girl_model_bikini.glb \
  --fingers --normal --anim none -o assets/models/mia

# 2. retarget a UAL walk onto the new Mixamo rig (this repo)
blender -b --factory-startup --python scripts/retarget_ual_walk.py -- \
  --target assets/models/mia/girl_model_bikini_rigged.glb \
  --source assets/models/UAL1_Standard.glb \
  --action Walk_Loop_Armature --name Walk \
  --out assets/models/mia/girl_model_bikini_walk.glb

# 3. render
.venv/bin/c2v render scenes/bikini_walk.yaml
```

The retarget is world-space and rotation-only, so it copes with the source
and target armatures having different axes, units and object scale. See
[`docs/flexible-characters.md`](docs/flexible-characters.md#ual--mixamo-offline-scriptsretarget_ual_walkpy)
for the two Blender export gotchas it works around.

## Architecture

```
c2v/
├── cli.py            # typer app: render / validate / inspect / doctor
├── spec.py           # pydantic models (the schema)
├── compiler.py       # spec -> render plan (defaults, asset resolution)
├── runner.py         # Blender subprocess, logs, manifest
├── encode.py         # ffmpeg wrapper
├── blender_scene.py  # generic interpreter (runs inside Blender)
└── blender_inspect.py# asset armature/action reporter (runs inside Blender)
```

The Blender side is a **single data-driven interpreter**, not generated
Python. That keeps runs reproducible and makes failures debuggable: the
exact plan and full Blender log are kept in `.c2v/<scene>-<timestamp>/`.

## Assets

- **Characters:** use a rigged GLB with a baked walk cycle (Mixamo,
  Quaternius, Sketchfab). Image-to-3D and text-to-3D outputs are static
  meshes with no skeleton, so they cannot walk.
- **Environments:** Poly Haven HDRIs work via `environment.hdri`.

## Scope

v1 renders imported GLBs — static, transform-animated, or playing a baked
skeletal clip — plus procedural ground and water, PBR materials, sun/point/area
lights, static or tracking cameras, and linear keyframed motion. Rigging,
retargeting, cloth/fur sim, distributed rendering, and LLM code generation
are handled outside the render core (see “Flexible characters”).

## Docker

The image pins Blender 5.2 LTS + ffmpeg so output does not depend on the
host distro's (often ancient) Blender package:

```bash
docker build -t code2video .
docker run --rm -v "$PWD:/work" code2video render scenes/seashore.yaml
```

Override the Blender build with `--build-arg BLENDER_VERSION=5.2.5`.

## Roadmap

- [ ] Model/scene instancing and hierarchical transforms
- [ ] Camera keyframe paths (bezier) beyond `follow`
- [ ] Area-light shadows and HDRI strength per shot
- [ ] Shot list / multi-clip timeline
- [ ] Contact and foot-slide validation
- [ ] Job queue + parallel frame rendering
