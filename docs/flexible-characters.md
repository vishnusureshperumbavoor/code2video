# Flexible characters (rigging & animation sources)

`c2v` renders whatever skeleton/clip the GLB already contains. Turning a
*static* mesh into a *walking* character is an asset-prep step, done once,
offline. This page lists the open-source tools and asset packs that do it.

## 0. Check the asset first

```bash
c2v inspect assets/models/character.glb
```

| Output | Meaning |
|---|---|
| `has_armature: false` | Static mesh. It can only be moved as a whole (`slide_x`). |
| `has_armature: true`, `has_animation: false` | Rigged but no clips. Retarget a clip or animate it. |
| `has_animation: true` | Ready to render: pick an action with `animation.kind: clip`. |

`c2v inspect` prints every action name and frame range, so you can point
`animation.clip` at the right one.

## 1. Pre-rigged characters (fastest)

| Source | License | What you get |
|---|---|---|
| [Quaternius Universal Animation Library](https://quaternius.com/packs/universalanimationlibrary.html) | CC0 | 65-bone mannequin + 43 clips (`Walk_Loop`, `Jog_Fwd_Loop`, `Idle_Loop`, dance, jump, swim, …) |
| [Quaternius Universal Base Characters](https://quaternius.com/packs/universalbasecharacters.html) | CC0 | Rigged male/female base bodies + hairstyles |
| [Ready Player Me](https://docs.readyplayer.me/) | free | URL-addressable rigged avatars (GLB), Mixamo-compatible |
| [Mixamo](https://www.mixamo.com/) | free account | Auto-rigger + thousands of clips (web UI) |

`UAL1_Standard.glb` is already in `assets/models/` and is what
`scenes/ual_walk.yaml` renders. The UAL also ships a root-motion variant
(`UAL1_Standard_RM.glb`) if you prefer baked root motion over `travel`.

## 2. Auto-rig a static mesh

### Make-It-Animatable (CPU, recommended)

[jasongzy/Make-It-Animatable](https://github.com/jasongzy/Make-It-Animatable)
predicts a Mixamo skeleton, skin weights and a pose reset from a single
humanoid mesh. The [`mia-rig`](https://github.com/htdt/godogen_assets/tree/master/rig)
CLI wraps it for headless use:

```bash
# one-time, from the godogen_assets checkout
./setup.sh blender rig
./setup.sh link

# rig only -> hero_rigged.glb (Mixamo bone names, T-pose, grounded)
mia-rig hero.glb --fingers --anim none -o out/rig/

# rig + a Mixamo clip (download the FBX "Without Skin" from mixamo.com)
mia-rig hero.glb --anim Walking.fbx -o out/rig/
```

Then render with:

```yaml
animation: {kind: clip, clip: "mixamorig:Walk", loop: true, travel: 6}
```

Notes: CPU-only, ~1 min and ~5 GB RAM per character; ~2.5 GB of model
weights; Python 3.11 + `bpy` 4.3 environment. Works best on a T/A-pose;
hands welded to the hips can confuse the weights.

### UniRig (GPU, state of the art)

[44178/UniRig](https://github.com/44178/UniRig) — SIGGRAPH'25 skeleton +
skinning for diverse meshes. Heavier setup (GPU, model weights), better on
non-humanoids and unusual proportions.

### Blender-native

[EL4CTEO/blender-skills](https://github.com/EL4CTEO/blender-skills) has
headless scripts for Rigify, binding, retargeting and baking:

- `rigify_build.py` — add/fit a metarig, generate the control rig, build a game skeleton
- `bind_mesh.py` — bind a mesh to a skeleton
- `retarget.py` — retarget an action between skeletons
- `bake_action.py` — bake constraints/IK to keyframes, per clip
- `loop_check.py` — verify a cycle loops

They target Blender 5.2+, which the repo's Dockerfile pins.

## 3. Get more clips

- [grumpydev/mixamo-bulk-downloader](https://github.com/grumpydev/mixamo-bulk-downloader) —
  search and export Mixamo animations by keyword to FBX. Needs an access
  token copied from a signed-in Mixamo browser tab.
- UAL already includes walk/run/jog/idle/dance/jump/swim clips; check
  `c2v inspect assets/models/UAL1_Standard.glb`.

## 4. Generate a character

- [Meshy MCP server](https://github.com/meshy-dev/meshy-mcp-server) —
  text/image → rigged character + animations (API key, paid).
- Tripo / Rodin / Hunyuan3D — image-to-3D; most output static meshes, so
  they still need MIA/UniRig for animation.

## 5. Retarget a clip onto your rig

If both skeletons use Mixamo bone names, the retarget is mostly a rename.
For different skeletons, use `retarget.py` from blender-skills or Blender's
constraint-based retargeting, then bake the result into a new action and
export the GLB. Keep the clip in-place, then use `animation.travel` for
forward motion.

### UAL → Mixamo, offline (`scripts/retarget_ual_walk.py`)

Once `mia-rig` has produced a Mixamo-named rig, this repo's script copies a
UAL clip onto it and writes a single-clip GLB:

```bash
blender -b --factory-startup --python scripts/retarget_ual_walk.py -- \
  --target assets/models/mia/hero_rigged.glb \
  --source assets/models/UAL1_Standard.glb \
  --action Walk_Loop_Armature --name Walk \
  --out assets/models/mia/hero_walk.glb
```

It works entirely in **world space**: the source and target armatures may use
different axes, units and scales (MIA rigs are metres, some Mixamo exports are
centimetres with a 90° object rotation). Each bone gets the source's world
rotation delta applied to the target's rest orientation; only the hips carry a
translation (the walk's bob/sway). That keeps every bone attached to its
parent.

Two Blender gotchas the script handles, and that bite anyone hand-rolling this:

- **NLA tracks win over the active action.** Imported GLBs often carry clips as
  NLA tracks (`TPose`, `SambaDance`, …). They evaluate on top of the action you
  assign, so the bake/export silently records the rest pose. Remove the tracks
  and set `animation_data.use_nla = False` before baking.
- **Export with `export_animation_mode='ACTIONS'`.** `ACTIVE_ACTIONS` samples the
  live pose and produced a static clip here; `ACTIONS` binds the action
  explicitly (this is also what MIA's own `merge_anim.py` does). Delete the
  imported source armature/actions first so only the baked clip is exported.

After exporting, `c2v inspect` shows the action name to put in the spec. When a
single action is imported back into Blender it is renamed to
`<clip>_<armature>` (for example `Walk_Character`), so reference that name in
`animation.clip` when rendering locally.
