"""Generic scene interpreter executed *inside* Blender.

This file is deliberately dependency-free (Blender's bundled Python only):
it reads a render plan produced by :mod:`c2v.compiler` and builds/renders
the scene. Keeping interpretation data-driven is what makes the pipeline
deterministic -- the CLI never generates Python source.

Usage:
    blender --background --factory-startup --python blender_scene.py -- plan.json
"""

from __future__ import annotations

import json
import math
import os
import random
import sys
import time
import traceback

import bpy  # noqa: F401  (provided by Blender)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def log(msg: str) -> None:
    print(f"[c2v] {msg}", flush=True)


def set_input(node, names, value) -> bool:
    """Set the first Principled BSDF input that exists for this Blender version."""
    if isinstance(names, str):
        names = [names]
    for name in names:
        socket = node.inputs.get(name)
        if socket is not None:
            socket.default_value = value
            return True
    return False


def make_material(
    name: str,
    spec: dict,
    *,
    bump: float = 0.0,
    variation: float = 0.0,
    noise_scale: float = 8.0,
) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    if bsdf is None:
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        out = nt.nodes.get("Material Output") or nt.nodes.new("ShaderNodeOutputMaterial")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    base = list(spec.get("color", (0.8, 0.8, 0.8)))
    set_input(bsdf, "Base Color", (*base, 1.0))
    set_input(bsdf, "Roughness", float(spec.get("roughness", 0.8)))
    set_input(bsdf, "Metallic", float(spec.get("metallic", 0.0)))
    set_input(bsdf, ["Transmission Weight", "Transmission"], float(spec.get("transmission", 0.0)))
    set_input(bsdf, ["IOR", "Index of Refraction"], float(spec.get("ior", 1.45)))

    def _image_node(path, *, non_color=False):
        node = nt.nodes.new("ShaderNodeTexImage")
        node.image = bpy.data.images.load(path, check_existing=True)
        if non_color:
            try:
                node.image.colorspace_settings.name = "Non-Color"
            except Exception:
                pass
        repeat_spec = spec.get("texture_repeat", 1.0)
        if isinstance(repeat_spec, (list, tuple)):
            repeat = (float(repeat_spec[0]), float(repeat_spec[1]), float(repeat_spec[0]))
        else:
            repeat = (float(repeat_spec),) * 3
        if repeat != (1.0, 1.0, 1.0):
            texcoord = nt.nodes.new("ShaderNodeTexCoord")
            mapping = nt.nodes.new("ShaderNodeMapping")
            mapping.inputs["Scale"].default_value = repeat
            nt.links.new(texcoord.outputs["UV"], mapping.inputs["Vector"])
            nt.links.new(mapping.outputs["Vector"], node.inputs["Vector"])
        return node

    image_path = spec.get("image")
    tex_img = None
    if image_path and os.path.isfile(image_path):
        tex_img = _image_node(image_path)
        nt.links.new(tex_img.outputs["Color"], bsdf.inputs["Base Color"])

    roughness_path = spec.get("roughness_image")
    if roughness_path and os.path.isfile(roughness_path):
        rough_node = _image_node(roughness_path, non_color=True)
        nt.links.new(rough_node.outputs["Color"], bsdf.inputs["Roughness"])

    if tex_img is None and variation > 0.0:
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = float(noise_scale)
        noise.inputs["Detail"].default_value = 8.0
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].color = (*[max(0.0, c * (1.0 - variation)) for c in base], 1.0)
        ramp.color_ramp.elements[1].color = (*[min(1.0, c * (1.0 + variation)) for c in base], 1.0)
        nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
        nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])

    normal_path = spec.get("normal_image")
    if normal_path and os.path.isfile(normal_path):
        normal_node = _image_node(normal_path, non_color=True)
        normal_map = nt.nodes.new("ShaderNodeNormalMap")
        nt.links.new(normal_node.outputs["Color"], normal_map.inputs["Color"])
        nt.links.new(normal_map.outputs["Normal"], bsdf.inputs["Normal"])

    foam_height = float(spec.get("foam_height", 0.0) or 0.0)
    if foam_height > 0.0:
        geo = nt.nodes.new("ShaderNodeNewGeometry")
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(geo.outputs["Position"], sep.inputs["Vector"])
        map_range = nt.nodes.new("ShaderNodeMapRange")
        map_range.inputs["From Min"].default_value = foam_height
        map_range.inputs["From Max"].default_value = foam_height + float(spec.get("wave_height", 0.3) or 0.3)
        if hasattr(map_range, "clamp"):
            map_range.clamp = True
        nt.links.new(sep.outputs["Z"], map_range.inputs["Value"])
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = float(spec.get("foam_noise_scale", spec.get("noise_scale", 24.0)))
        noise.inputs["Detail"].default_value = 6.0
        multiply = nt.nodes.new("ShaderNodeMath")
        multiply.operation = "MULTIPLY"
        nt.links.new(map_range.outputs["Result"], multiply.inputs[0])
        nt.links.new(noise.outputs["Fac"], multiply.inputs[1])
        mix = nt.nodes.new("ShaderNodeMixRGB")
        nt.links.new(multiply.outputs["Value"], mix.inputs["Fac"])
        existing = bsdf.inputs["Base Color"].links
        if existing:
            nt.links.new(existing[0].from_socket, mix.inputs["Color1"])
        else:
            mix.inputs["Color1"].default_value = (*base, 1.0)
        mix.inputs["Color2"].default_value = (*spec.get("foam_color", (0.92, 0.96, 0.96)), 1.0)
        nt.links.new(mix.outputs["Color"], bsdf.inputs["Base Color"])

    if float(spec.get("transmission", 0.0)) > 0.0 and hasattr(mat, "use_screen_refraction"):
        mat.use_screen_refraction = True

    effective_bump = float(spec.get("bump", 0.0)) or bump
    if effective_bump > 0.0:
        if tex_img is not None:
            height_output = tex_img.outputs["Color"]
        else:
            tex = nt.nodes.new("ShaderNodeTexNoise")
            tex.inputs["Scale"].default_value = float(spec.get("bump_scale", 30.0))
            tex.inputs["Detail"].default_value = 6.0
            height_output = tex.outputs["Fac"]
        bump_node = nt.nodes.new("ShaderNodeBump")
        bump_node.inputs["Strength"].default_value = effective_bump
        nt.links.new(height_output, bump_node.inputs["Height"])
        nt.links.new(bump_node.outputs["Normal"], bsdf.inputs["Normal"])
        mat["c2v_bump"] = effective_bump

    return mat


def _configure_cycles_gpu(scene) -> None:
    """Enable GPU devices for Cycles when available; else stay on CPU.

    Headless Blender defaults to CPU even on GPU machines. Probe the
    compute backends, enable every non-CPU device found, and only then
    switch the render device to GPU. Any failure leaves the CPU path.
    """
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
    except Exception as exc:
        log(f"WARNING: Cycles GPU probe unavailable ({exc!r}); using CPU")
        return
    for backend in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL", "OPTIMAL"):
        try:
            prefs.compute_device_type = backend
            prefs.get_devices()
        except Exception:
            continue
        gpu_devices = [d for d in prefs.devices if d.type != "CPU"]
        if gpu_devices:
            for device in gpu_devices:
                device.use = True
            try:
                scene.cycles.device = "GPU"
            except Exception:
                pass
            names = ", ".join(f"{d.name} ({d.type})" for d in gpu_devices)
            log(f"Cycles GPU enabled via {backend}: {names}")
            return
    log("WARNING: no Cycles GPU devices found; rendering on CPU")


def pick_engine(requested: str) -> str:
    # NOTE: render.engine enum_items is dynamic and only lists EEVEE on some
    # builds (e.g. 4.0.2), even though assigning "CYCLES" works. Probe by
    # assignment instead of trusting the enum list.
    render = bpy.context.scene.render
    if requested == "cycles":
        candidates = ("CYCLES", "BLENDER_EEVEE_NEXT", "BLENDER_EEVEE")
    else:
        candidates = ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "CYCLES")
    for candidate in candidates:
        try:
            render.engine = candidate
        except TypeError:
            continue
        return candidate
    return candidates[-1]


def aim_at(obj, target) -> None:
    direction = target - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def set_fcurve_interpolation(obj, data_path: str, mode: str, index: int | None = None) -> None:
    ad = obj.animation_data
    if not (ad and ad.action):
        return
    # action_fcurves() handles legacy (<=4.0) and slotted (4.4+/5.x) actions;
    # Blender 5.2 removed Action.fcurves entirely.
    for fc in action_fcurves(ad.action):
        if fc.data_path == data_path and (index is None or fc.array_index == index):
            for kp in fc.keyframe_points:
                kp.interpolation = mode


def keyframe_linear(obj, data_path: str, frame: int, value) -> None:
    if "." in data_path:
        head, tail = data_path.split(".", 1)
        setattr(getattr(obj, head), tail, value)
    else:
        setattr(obj, data_path, value)
    obj.keyframe_insert(data_path=data_path, frame=frame)
    set_fcurve_interpolation(obj, data_path, "LINEAR")


# --------------------------------------------------------------------------
# scene building
# --------------------------------------------------------------------------

def reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def build_environment(env: dict) -> None:
    scene = bpy.context.scene
    world = bpy.data.worlds.new("c2v_world")
    scene.world = world
    world.use_nodes = True
    nt = world.node_tree
    bg = nt.nodes.get("Background")
    if bg is None:
        bg = nt.nodes.new("ShaderNodeBackground")
        out = nt.nodes.get("World Output") or nt.nodes.new("ShaderNodeOutputWorld")
        nt.links.new(bg.outputs["Background"], out.inputs["Surface"])

    hdri = env.get("hdri")
    if hdri and os.path.isfile(hdri):
        tex = nt.nodes.new("ShaderNodeTexEnvironment")
        tex.image = bpy.data.images.load(hdri, check_existing=True)
        rotation = float(env.get("hdri_rotation_degrees", 0.0) or 0.0)
        if rotation:
            texcoord = nt.nodes.new("ShaderNodeTexCoord")
            mapping = nt.nodes.new("ShaderNodeMapping")
            mapping.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(rotation))
            nt.links.new(texcoord.outputs["Generated"], mapping.inputs["Vector"])
            nt.links.new(mapping.outputs["Vector"], tex.inputs["Vector"])
        nt.links.new(tex.outputs["Color"], bg.inputs["Color"])
    else:
        bg.inputs["Color"].default_value = (*env.get("background_color", (0.4, 0.7, 0.9)), 1.0)
    bg.inputs["Strength"].default_value = float(env.get("strength", 1.5))


def add_plane(name: str, spec: dict, material: dict, *, bump: float = 0.0) -> bpy.types.Object:
    bpy.ops.mesh.primitive_plane_add(size=float(spec.get("size", 200.0)), location=spec.get("position", (0, 0, 0)))
    obj = bpy.context.object
    obj.name = name
    obj.data.materials.append(
        make_material(
            f"{name}_mat",
            material,
            bump=bump,
            variation=float(material.get("variation", 0.0)),
            noise_scale=float(material.get("noise_scale", 8.0)),
        )
    )
    return obj


def add_prop(spec: dict) -> bpy.types.Object:
    ptype = spec.get("type", "box")
    position = tuple(spec.get("position", (0, 0, 0)))
    rotation = tuple(spec.get("rotation", (0, 0, 0)))
    if ptype == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(
            radius=0.5, depth=1.0, vertices=24, location=position, rotation=rotation
        )
    elif ptype == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(
            radius=0.5, segments=32, ring_count=16, location=position, rotation=rotation
        )
    elif ptype == "cone":
        bpy.ops.mesh.primitive_cone_add(
            radius1=0.5, radius2=0.0, depth=1.0, vertices=24,
            location=position, rotation=rotation,
        )
    else:
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=position, rotation=rotation)
    obj = bpy.context.object
    obj.name = spec.get("name") or f"prop_{ptype}"
    obj.dimensions = tuple(spec.get("size", (1.0, 1.0, 1.0)))
    obj.data.materials.append(
        make_material(
            f"{obj.name}_mat",
            spec.get("material") or {},
            variation=float((spec.get("material") or {}).get("variation", 0.0)),
            noise_scale=float((spec.get("material") or {}).get("noise_scale", 8.0)),
        )
    )
    return obj


def add_scatter(spec: dict, base_z: float = 0.0) -> None:
    rng = random.Random(int(spec.get("seed", 0)))
    x0, y0 = spec.get("area_min", (-10.0, -10.0))
    x1, y1 = spec.get("area_max", (10.0, 10.0))
    lo = float(spec.get("size_min", 0.2))
    hi = float(spec.get("size_max", 1.0))
    for i in range(int(spec.get("count", 0))):
        sx, sy, sz = (rng.uniform(lo, hi) for _ in range(3))
        add_prop({
            "type": spec.get("type", "box"),
            "name": f"scatter_{i}",
            "position": (rng.uniform(x0, x1), rng.uniform(y0, y1), base_z + sz / 2.0),
            "rotation": (0.0, 0.0, rng.uniform(0.0, 2.0 * math.pi)),
            "size": (sx, sy, sz),
            "material": spec.get("material") or {},
        })


def add_water_plane(spec: dict, frames: int, fps: int):
    """Water surface: subdivided grid with per-frame shape-key waves.

    Deterministic and bake-free: each frame gets its own shape key holding
    the wave heightfield at that time, keyframed as a hard step.
    """
    size = float(spec.get("size", 200.0))
    subdiv = int(spec.get("subdivisions", 128))
    bpy.ops.mesh.primitive_grid_add(
        x_subdivisions=subdiv, y_subdivisions=subdiv, size=size,
        location=spec.get("position", (0, 0, 0)),
    )
    obj = bpy.context.object
    obj.name = "water"
    mat_spec = dict(spec.get("material") or {})
    mat_spec["foam_height"] = float(spec.get("foam_height", 0.0) or 0.0)
    mat_spec["foam_color"] = spec.get("foam_color", (0.92, 0.96, 0.96))
    mat_spec["wave_height"] = float(spec.get("wave_height", 0.0) or 0.0)
    obj.data.materials.append(
        make_material(
            "water_mat", mat_spec, bump=0.05,
            variation=float(mat_spec.get("variation", 0.0)),
            noise_scale=float(mat_spec.get("noise_scale", 8.0)),
        )
    )

    wave_h = float(spec.get("wave_height", 0.0) or 0.0)
    if wave_h > 0.0 and frames > 1:
        length = float(spec.get("wave_length", 16.0))
        speed = float(spec.get("wave_speed", 1.0))
        mesh = obj.data
        coords = [(v.co.x, v.co.y) for v in mesh.vertices]
        two_pi = 2.0 * math.pi
        for frame in range(1, frames + 1):
            t = (frame - 1) / max(1, fps)
            key = obj.shape_key_add(name=f"wave_{frame:03d}", from_mix=False)
            phase = two_pi * speed * t / length
            for i, (x, y) in enumerate(coords):
                h = (
                    0.62 * math.sin(two_pi * (y + 0.35 * x) / length + phase)
                    + 0.26 * math.sin(two_pi * (0.7 * x + y) / (length * 0.35) + 1.7 * phase)
                    + 0.12 * math.sin(two_pi * (0.3 * x - y) / (length * 0.18) + 0.6 * phase)
                )
                key.data[i].co.z = wave_h * h
        # Keyframe each block only around its own frame (3 inserts/block)
        # instead of every block on every frame (frames**2 inserts, which
        # dominates build time for long renders).
        blocks = obj.data.shape_keys.key_blocks
        for j, block in enumerate(blocks[1:], start=1):
            points = {max(1, j - 1): 0.0, min(frames, j + 1): 0.0, j: 1.0}
            for frame, value in sorted(points.items()):
                block.value = value
                block.keyframe_insert("value", frame=frame)
        for j, block in enumerate(blocks[1:], start=1):
            block.value = 1.0 if j == 1 else 0.0
        log(f"water: {frames} shape-key wave frames, height={wave_h}")

    surge = float(spec.get("surge_amplitude", 0.0) or 0.0)
    if surge > 0.0 and frames > 1:
        period = max(0.5, float(spec.get("surge_period_seconds", 6.0)))
        base_y = float(obj.location.y)
        for frame in range(1, frames + 1):
            phase = 2.0 * math.pi * (frame - 1) / (fps * period)
            obj.location.y = base_y - surge * (0.5 - 0.5 * math.cos(phase))
            obj.keyframe_insert(data_path="location", index=1, frame=frame)
        set_fcurve_interpolation(obj, "location", "LINEAR", index=1)
        log(f"water: surge amplitude={surge:.2f} m period={period:.1f} s")
    return obj


def import_model(model: dict, imported_registry: list) -> tuple[list, bpy.types.Object | None]:
    path = model["file"]
    if not os.path.isfile(path):
        raise FileNotFoundError(f"model not found: {path}")

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    new_objects = [o for o in bpy.data.objects if o not in before]

    root = bpy.data.objects.new(f"root_{model.get('name') or os.path.basename(path)}", None)
    bpy.context.collection.objects.link(root)
    root.empty_display_size = 0.5
    root.location = tuple(model.get("position", (0, 0, 0)))
    root.rotation_euler = tuple(model.get("rotation", (0, 0, 0)))
    root.scale = tuple(model.get("scale", (1, 1, 1)))

    bpy.context.view_layer.update()
    for obj in new_objects:
        if obj.parent is None:
            obj.parent = root
            # Identity inverse (not root.matrix_world.inverted()) so the
            # spec's position/rotation/scale actually affect the model.
            obj.matrix_parent_inverse.identity()

    imported_registry.append({"root": root, "objects": new_objects, "model": model})
    return new_objects, root


def is_rendered_mesh(obj) -> bool:
    if obj.type != "MESH" or obj.hide_render:
        return False
    return not any(col.hide_render for col in obj.users_collection)


def evaluated_min_z(objects) -> float | None:
    """Lowest world-space Z of the *evaluated* (posed/skinned) meshes."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    lowest = None
    for obj in objects:
        if not is_rendered_mesh(obj):
            continue
        eval_obj = obj.evaluated_get(depsgraph)
        try:
            mesh = eval_obj.to_mesh()
        except RuntimeError:
            continue
        if mesh is None:
            continue
        try:
            matrix = eval_obj.matrix_world
            for vert in mesh.vertices:
                z = (matrix @ vert.co).z
                if lowest is None or z < lowest:
                    lowest = z
        finally:
            eval_obj.to_mesh_clear()
    return lowest


def find_armature(objects) -> bpy.types.Object | None:
    for obj in objects:
        if obj.type == "ARMATURE":
            return obj
    return None


def action_fcurves(action) -> list:
    """Return the fcurves of an action across Blender's legacy and slotted APIs."""
    fcurves = list(getattr(action, "fcurves", []) or [])
    if fcurves:
        return fcurves
    # Blender 4.4+ / 5.x: layers -> strips -> channelbags -> fcurves
    for layer in getattr(action, "layers", []):
        for strip in getattr(layer, "strips", []):
            for bag in getattr(strip, "channelbags", []):
                fcurves.extend(bag.fcurves)
    return fcurves



def _action_base_name(name: str) -> str:
    """Strip Blender's trailing ``.001`` / ``.002`` duplicate suffix."""
    stem, dot, suffix = name.rpartition(".")
    if dot and suffix.isdigit():
        return stem
    return name


def find_action(wanted: str):
    """Resolve an imported action by name, tolerating duplicate suffixes.

    Importing several GLBs into one session can rename an action to
    ``Name.001`` / ``Name.002`` even when only one asset defines it, so fall
    back to matching on the name with any trailing numeric suffix removed.
    """
    action = bpy.data.actions.get(wanted)
    if action is not None:
        return action
    base = _action_base_name(wanted)
    for candidate in bpy.data.actions:
        if _action_base_name(candidate.name) == base:
            return candidate
    return None


def rig_warnings(entry: dict, armature) -> list[str]:
    """Cheap rig sanity checks (Moltbook walk-cycle postmortems).

    Two classic silent failures: a non-unit armature scale (double-transform
    on export) and COPY_* constraints on pose bones, which silently override
    keyframed channels on those bones while you edit them.
    """
    warnings: list[str] = []
    name = entry["model"].get("name") or armature.name
    scale = tuple(float(v) for v in armature.scale)
    if any(abs(v - 1.0) > 0.01 for v in scale):
        warnings.append(
            f"{name}: armature '{armature.name}' has non-unit scale "
            f"{tuple(round(v, 3) for v in scale)} (likely double-transform on export)"
        )
    for pb in armature.pose.bones:
        for con in pb.constraints:
            if con.type in ("COPY_LOCATION", "COPY_ROTATION", "COPY_SCALE"):
                warnings.append(
                    f"{name}: pose bone '{pb.name}' has a {con.type} constraint; "
                    "keyframed channels on this bone may be silently overridden"
                )
    entry.setdefault("warnings", []).extend(warnings)
    for warning in warnings:
        log(f"WARNING: rig check: {warning}")
    return warnings


def apply_clip(entry: dict, frames: int) -> None:
    model = entry["model"]
    anim = model.get("animation") or {}
    if anim.get("kind") != "clip":
        return

    armature = find_armature(entry["objects"])
    if armature is None:
        log("WARNING: animation kind='clip' requested but model has no armature -- skipping")
        return
    rig_warnings(entry, armature)
    wanted = anim.get("clip")
    action = None
    if wanted:
        action = find_action(wanted)
        if action is None:
            available = ", ".join(a.name for a in bpy.data.actions) or "<none>"
            log(f"WARNING: action '{wanted}' not found; available: {available}")
        else:
            log(f"clip: resolved '{wanted}' -> action '{action.name}'")
            armature.animation_data_create()
            ad = armature.animation_data
            ad.action = action
            # Blender 4.4+ actions are slotted; bind the first slot so the
            # clip actually evaluates.
            slots = getattr(action, "slots", None)
            if slots and hasattr(ad, "action_slot"):
                ad.action_slot = slots[0]
            log(f"clip: playing action '{wanted}' ({action.frame_range[0]:.0f}-{action.frame_range[1]:.0f})")
    else:
        ad = armature.animation_data
        if ad and ad.action:
            action = ad.action
            log(f"clip: playing imported action '{action.name}'")

    if action is not None and bool(anim.get("loop", False)):
        # A looped walk/run is authored as a single short cycle.  Repeating
        # it with a Cycles modifier keeps one action while filling the
        # whole render (Blender 4.0 exposes action.fcurves directly).
        looped = 0
        for fc in action_fcurves(action):
            if not any(mod.type == "CYCLES" for mod in fc.modifiers):
                fc.modifiers.new("CYCLES")
                looped += 1
        log(f"clip: looping action '{action.name}' ({looped} fcurves)")

    travel = float(anim.get("travel", 0.0))
    if travel:
        root = entry["root"]
        x0 = root.location.x
        # Only the X channel is keyed so auto-grounding can still adjust Z.
        # LINEAR is load-bearing: Blender's default BEZIER interpolation on
        # two keys eases the root in/out, so travel speed peaks mid-clip and
        # the feet slide against a constant-speed looped cycle.
        for frame, value in ((1, x0), (frames, x0 + travel)):
            root.location.x = value
            root.keyframe_insert(data_path="location", index=0, frame=frame)
        set_fcurve_interpolation(root, "location", "LINEAR", index=0)
        log(f"clip: root travel {travel:.2f} units over {frames} frames")


def apply_slide(entry: dict, frames: int) -> None:
    model = entry["model"]
    anim = model.get("animation") or {}
    if anim.get("kind") != "slide_x":
        return
    distance = float(anim.get("distance", 12.0))
    root = entry["root"]
    x0, y0, z0 = root.location
    keyframe_linear(root, "location", 1, (x0, y0, z0))
    keyframe_linear(root, "location", frames, (x0 + distance, y0, z0))
    log(f"slide_x: {model.get('file')} moves {distance} units over {frames} frames")


def add_lights(lights: list) -> None:
    for i, light in enumerate(lights):
        ltype = light.get("type", "sun")
        data = bpy.data.lights.new(f"light_{i}_{ltype}", type=ltype.upper())
        data.energy = float(light.get("energy", 3.0))
        if ltype == "area":
            data.size = float(light.get("size", 5.0))
        obj = bpy.data.objects.new(f"light_{i}_{ltype}", data)
        bpy.context.collection.objects.link(obj)
        obj.location = tuple(light.get("position", (5, 5, 10)))
        obj.rotation_euler = tuple(light.get("rotation", (0.8, 0.4, 0.2)))
        if ltype == "sun":
            data.angle = math.radians(float(light.get("angle_degrees", 2.0)))


def build_camera(
    cam_spec: dict,
    frames: int,
    track: tuple[float, float, float] | None,
    travel: float,
) -> None:
    cam_data = bpy.data.cameras.new("c2v_camera")
    cam_data.lens = float(cam_spec.get("lens", 50.0))
    cam_data.clip_end = 1000.0
    if cam_spec.get("focus_distance"):
        cam_data.dof.use_dof = True
        cam_data.dof.focus_distance = float(cam_spec["focus_distance"])
        if cam_spec.get("aperture_fstop"):
            cam_data.dof.aperture_fstop = float(cam_spec["aperture_fstop"])
    cam = bpy.data.objects.new("c2v_camera", cam_data)
    bpy.context.collection.objects.link(cam)
    cam.location = tuple(cam_spec.get("position", (0, -14, 7)))
    bpy.context.scene.camera = cam

    from mathutils import Vector

    follow = cam_spec.get("path") == "follow"
    target_loc = Vector(track or cam_spec.get("look_at", (0, 0, 1)))
    cam_start = Vector(cam.location)

    if follow and track is not None:
        target = bpy.data.objects.new("c2v_follow_target", None)
        bpy.context.collection.objects.link(target)
        target.location = target_loc
        keyframe_linear(target, "location", 1, tuple(target_loc))
        keyframe_linear(target, "location", frames, (target_loc.x + travel, target_loc.y, target_loc.z))
        con = cam.constraints.new("TRACK_TO")
        con.target = target
        con.track_axis = "TRACK_NEGATIVE_Z"
        con.up_axis = "UP_Y"
        cam_x0, cam_y0, cam_z0 = cam.location
        keyframe_linear(cam, "location", 1, (cam_x0, cam_y0, cam_z0))
        keyframe_linear(cam, "location", frames, (cam_x0 + travel, cam_y0, cam_z0))
    else:
        aim_at(cam, target_loc)

    noise_amp = float(cam_spec.get("noise_amplitude", 0.0) or 0.0)
    if noise_amp > 0.0:
        # Deterministic handheld drift: sum of sines at incommensurate
        # frequencies, keyframed per frame on top of the base path.
        def _drift(frame: int, phase: float) -> float:
            return noise_amp * (
                0.65 * math.sin(0.13 * frame + phase)
                + 0.35 * math.sin(0.041 * frame + phase * 1.7)
            )

        span = max(1, frames - 1)
        for frame in range(1, frames + 1):
            t = (frame - 1) / span
            base = cam_start.lerp(
                Vector((cam_start.x + travel, cam_start.y, cam_start.z)), t
            ) if (follow and track is not None) else cam_start
            cam.location = (
                base.x + _drift(frame, 0.0),
                base.y + _drift(frame, 2.1),
                base.z + 0.5 * _drift(frame, 4.2),
            )
            cam.keyframe_insert(data_path="location", frame=frame)
        set_fcurve_interpolation(cam, "location", "LINEAR")
        log(f"camera: handheld noise amplitude={noise_amp:.3f} m over {frames} frames")


def configure_render(plan: dict) -> None:
    scene = bpy.context.scene
    render = plan["render"]
    r = scene.render
    r.engine = pick_engine(render.get("engine", "eevee"))
    r.resolution_x, r.resolution_y = [int(v) for v in render.get("resolution", (1920, 1080))]
    r.resolution_percentage = 100
    r.fps = int(render.get("fps", 24))
    r.film_transparent = False
    scene.frame_start = 1
    scene.frame_end = int(render.get("frames", 120))

    samples = int(render.get("samples", 64))
    if r.engine.startswith("BLENDER_EEVEE"):
        eevee = scene.eevee
        for attr in ("taa_render_samples", "samples"):
            if hasattr(eevee, attr):
                setattr(eevee, attr, samples)
                break
        if hasattr(eevee, "use_soft_shadows"):
            eevee.use_soft_shadows = True
        for attr, value in (
            ("use_ssr", True),
            ("use_ssr_halfres", False),
            ("use_ssr_refraction", True),
            ("use_raytracing", True),
        ):
            if hasattr(eevee, attr):
                setattr(eevee, attr, value)
    elif r.engine == "CYCLES":
        _configure_cycles_gpu(scene)
        scene.cycles.samples = samples
        cycles = scene.cycles
        if hasattr(cycles, "use_adaptive_sampling"):
            cycles.use_adaptive_sampling = bool(render.get("adaptive_sampling", False))
        if hasattr(cycles, "adaptive_threshold"):
            cycles.adaptive_threshold = float(render.get("adaptive_threshold", 0.01))
        if hasattr(cycles, "use_denoising"):
            cycles.use_denoising = bool(render.get("denoising", False))
        denoiser = render.get("denoiser", "OPENIMAGEDENOISE")
        if denoiser and hasattr(cycles, "denoiser"):
            try:
                cycles.denoiser = denoiser
            except TypeError:
                pass

    if render.get("motion_blur"):
        r.use_motion_blur = True

    try:
        scene.view_settings.view_transform = "AgX"
        for look in ("AgX - Medium High Contrast", "Medium High Contrast", "None"):
            try:
                scene.view_settings.look = look
                break
            except TypeError:
                continue
    except TypeError:
        pass

    r.image_settings.file_format = "PNG"
    r.image_settings.color_mode = "RGB"
    r.image_settings.compression = 15
    r.filepath = plan["_paths"]["frame_pattern"] + "####"
    r.use_file_extension = True
    configure_haze(plan)


def configure_haze(plan: dict) -> None:
    """Distance haze via the mist pass (cheap atmospheric perspective)."""
    env = plan["scene"]["environment"]
    if env.get("mist_start") is None:
        return
    scene = bpy.context.scene
    scene.view_layers[0].use_pass_mist = True
    mist = scene.world.mist_settings
    mist.start = float(env["mist_start"])
    mist.depth = float(env.get("mist_depth") or 100.0)
    try:
        mist.falloff = "QUADRATIC"
    except TypeError:
        pass
    try:
        scene.use_nodes = True
    except Exception:
        pass
    # Blender 5.x removed Scene.node_tree (compositor is a node group there);
    # mist settings above are harmless, but the composite mix is skipped.
    tree = getattr(scene, "node_tree", None)
    if tree is None:
        log("WARNING: haze: no scene node_tree on this Blender build; skipping mist composite")
        return
    tree.nodes.clear()
    rl = tree.nodes.new("CompositorNodeRLayers")
    mix = tree.nodes.new("CompositorNodeMixRGB")
    mix.inputs[2].default_value = (*env.get("haze_color", (0.78, 0.84, 0.9)), 1.0)
    comp = tree.nodes.new("CompositorNodeComposite")
    tree.links.new(rl.outputs["Image"], mix.inputs[1])
    tree.links.new(rl.outputs["Mist"], mix.inputs[0])
    tree.links.new(mix.outputs[0], comp.inputs["Image"])
    log(f"haze: mist start={mist.start} depth={mist.depth}")


def cleanup_orphans() -> None:
    bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)


def _sample_frames(frames: int, count: int = 9) -> list[int]:
    if frames <= 1:
        return [1]
    n = min(count, frames)
    return sorted({1 + round(i * (frames - 1) / max(1, n - 1)) for i in range(n)})


def _projected_bounds(entry: dict, cam, scene) -> tuple[float, bool] | None:
    """(height fraction of frame, clipped?) for a model at the current frame."""
    from bpy_extras.object_utils import world_to_camera_view

    if cam is None:
        return None
    depsgraph = bpy.context.evaluated_depsgraph_get()
    xs: list[float] = []
    ys: list[float] = []
    for obj in entry["objects"]:
        if not is_rendered_mesh(obj):
            continue
        eval_obj = obj.evaluated_get(depsgraph)
        try:
            mesh = eval_obj.to_mesh()
        except RuntimeError:
            continue
        if mesh is None:
            continue
        try:
            verts = mesh.vertices
            step = max(1, len(verts) // 4000)
            matrix = eval_obj.matrix_world
            for i in range(0, len(verts), step):
                ndc = world_to_camera_view(scene, cam, matrix @ verts[i].co)
                if ndc.z > 0:
                    xs.append(float(ndc.x))
                    ys.append(float(ndc.y))
        finally:
            eval_obj.to_mesh_clear()
    if not xs or not ys:
        return None
    clipped = min(xs) < 0.0 or max(xs) > 1.0 or min(ys) < 0.0 or max(ys) > 1.0
    return (max(ys) - min(ys)), clipped


def flat_materials(entry: dict) -> list[str]:
    """Material names with neither an image base color nor a normal map.

    Detail that reads is light-response: a mesh shaded only by flat
    procedural colors reads plastic/CGI regardless of poly count or engine.
    """
    names: list[str] = []
    for obj in entry["objects"]:
        if not is_rendered_mesh(obj):
            continue
        for mat in obj.data.materials:
            if mat is None or not mat.use_nodes:
                continue
            bsdf = mat.node_tree.nodes.get("Principled BSDF")
            if bsdf is None:
                continue

            def _linked_from_image(socket_name: str) -> bool:
                socket = bsdf.inputs.get(socket_name)
                return bool(
                    socket and socket.links
                    and socket.links[0].from_node.type in ("TEX_IMAGE", "NORMAL_MAP")
                )

            if not _linked_from_image("Base Color") and not _linked_from_image("Normal"):
                names.append(mat.name)
    return sorted(set(names))


def validate_models(registry: list, frames: int, fps: int, ground_z: float) -> dict:
    """Pre-render checks borrowed from Moltbook Blender postmortems.

    Samples the posed scene before the expensive render and reports (never
    fails on): ground clearance per sample (floating/sunk), subject framing
    (too small or clipped by the lens), and foot-slide during contact for
    travelling clips. Warnings are logged and returned for the manifest.
    """
    scene = bpy.context.scene
    cam = scene.camera
    warnings: list[str] = [w for e in registry for w in e.get("warnings", [])]
    report: dict = {"warnings": warnings, "models": {}}
    samples = _sample_frames(frames)
    fps = max(1, int(fps))

    for entry in registry:
        name = entry["model"].get("name") or entry["root"].name
        info: dict = {}

        flat = flat_materials(entry)
        if flat:
            info["flat_materials"] = flat
            warnings.append(
                f"{name}: flat materials with no image/normal maps "
                f"({', '.join(flat[:4])}) read plastic/CGI; engine choice cannot fix surfaces"
            )

        if entry["model"].get("ground", True):
            clearances: dict[int, float] = {}
            for frame in samples:
                scene.frame_set(frame)
                bpy.context.view_layer.update()
                lowest = evaluated_min_z(entry["objects"])
                if lowest is not None:
                    clearances[frame] = round(float(lowest - ground_z), 4)
            if clearances:
                info["ground_clearance_m"] = clearances
                floating = [f for f, c in clearances.items() if c > 0.05]
                sunk = [f for f, c in clearances.items() if c < -0.02]
                if floating:
                    warnings.append(
                        f"{name}: floating above ground at frames {floating} "
                        f"(clearance up to {max(clearances.values()):.2f} m; grounding only fixes frame 1)"
                    )
                if sunk:
                    warnings.append(
                        f"{name}: below ground at frames {sunk} "
                        f"(min clearance {min(clearances.values()):.2f} m)"
                    )

        heights: list[float] = []
        clipped_count = 0
        for frame in samples:
            scene.frame_set(frame)
            bpy.context.view_layer.update()
            projected = _projected_bounds(entry, cam, scene)
            if projected is not None:
                height, clipped = projected
                heights.append(round(float(height), 3))
                clipped_count += int(clipped)
        if heights:
            heights_sorted = sorted(heights)
            median_height = heights_sorted[len(heights_sorted) // 2]
            info["frame_height_fraction"] = heights
            info["clipped_samples"] = clipped_count
            if median_height < 0.25:
                warnings.append(
                    f"{name}: subject fills only ~{median_height:.0%} of frame height "
                    "(median over samples); move the camera closer or widen the lens"
                )
            if clipped_count > len(heights) // 2:
                warnings.append(
                    f"{name}: subject clipped by frame edge in {clipped_count}/{len(heights)} samples"
                )

        anim = entry["model"].get("animation") or {}
        travel = float(anim.get("travel", 0.0))
        if anim.get("kind") == "clip" and travel:
            armature = find_armature(entry["objects"])
            action = None
            if armature and armature.animation_data:
                action = armature.animation_data.action
            cycle = frames
            if action is not None:
                cycle = int(round(action.frame_range[1] - action.frame_range[0])) or frames
            foot_bones = [
                pb for pb in armature.pose.bones
                if "foot" in pb.name.lower() and "toe" not in pb.name.lower()
            ] if armature else []
            speeds: list[float] = []
            signed_speeds: list[float] = []
            for pb in foot_bones:
                # Contact is relative to this foot's lowest point in the
                # cycle (ankle-head height varies by rig), not absolute Z.
                series = []
                for frame in range(1, min(frames, cycle) + 1):
                    scene.frame_set(frame)
                    bpy.context.view_layer.update()
                    series.append(armature.matrix_world @ pb.head)
                if not series:
                    continue
                floor_z = min(w.z for w in series)
                for prev_w, world in zip(series, series[1:]):
                    if prev_w.z <= floor_z + 0.04 and world.z <= floor_z + 0.04:
                        speeds.append(
                            math.hypot(world.x - prev_w.x, world.y - prev_w.y) * fps
                        )
                        signed_speeds.append((world.x - prev_w.x) * fps)
            if speeds:
                mean_speed = sum(speeds) / len(speeds)
                travel_speed = travel * fps / max(1, frames)
                # Signed X residual: ideal travel speed = current - residual
                # (contact foot should be stationary in world X while planted).
                mean_signed = (
                    sum(signed_speeds) / len(signed_speeds) if signed_speeds else 0.0
                )
                suggested = max(0.1, travel_speed - mean_signed)
                info["foot_contact_speed_mps"] = {
                    "mean": round(mean_speed, 3),
                    "max": round(max(speeds), 3),
                    "mean_signed_x": round(mean_signed, 3),
                    "travel_speed_mps": round(travel_speed, 3),
                    "suggested_travel_speed_mps": round(suggested, 3),
                }
                if mean_speed > 0.20:
                    warnings.append(
                        f"{name}: foot slide detected (mean contact-foot speed "
                        f"{mean_speed:.2f} m/s vs travel {travel_speed:.2f} m/s); "
                        f"try animation.travel for ~{suggested:.2f} m/s"
                    )

        report["models"][name] = info

    scene.frame_set(1)
    bpy.context.view_layer.update()
    # Rig-check warnings were already logged in apply_clip; log only new ones.
    rig_count = sum(len(e.get("warnings", [])) for e in registry)
    for warning in warnings[rig_count:]:
        log(f"WARNING: validate: {warning}")
    log(f"validate: {len(warnings)} warning(s), models={len(report['models'])}")
    return report


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main() -> int:
    argv = sys.argv
    if "--" not in argv:
        log("ERROR: expected plan path after '--'")
        return 2
    plan_path = argv[argv.index("--") + 1]
    with open(plan_path, "r", encoding="utf-8") as fh:
        plan = json.load(fh)

    started = time.time()
    reset_scene()
    scene_spec = plan["scene"]

    build_environment(scene_spec["environment"])

    frames = int(plan["render"].get("frames", 120))

    ground = scene_spec.get("ground")
    if ground:
        bump = 0.05 if ground["material"].get("roughness", 0.8) > 0.5 else 0.0
        add_plane("ground", ground, ground["material"], bump=bump)
    water = scene_spec.get("water")
    if water:
        add_water_plane(water, frames, int(plan["render"].get("fps", 24)))
        foam_width = float(water.get("foam_width", 0.0))
        if foam_width > 0.0:
            size = float(water.get("size", 200.0))
            wx, wy, wz = water.get("position", (0, 0, 0))
            foam = {
                "size": size,
                "position": (wx, wy - size / 2.0 + foam_width / 2.0, wz + 0.004),
            }
            foam_mat = {
                "color": water.get("foam_color", (0.92, 0.96, 0.96)),
                "roughness": 0.7,
                "variation": 0.15,
                "noise_scale": 10.0,
            }
            obj = add_plane("foam", foam, foam_mat)
            obj.scale[1] = foam_width / size

    if ground and water:
        wet_width = float(ground.get("wet_band_width", 0.0) or 0.0)
        if wet_width > 0.0:
            wsize = float(water.get("size", 200.0))
            wx, wy, _wz = water.get("position", (0, 0, 0))
            shore_y = wy - wsize / 2.0
            gz = float(ground.get("position", (0, 0, 0))[2])
            wet_mat = {
                "color": [0.30, 0.25, 0.16],
                "roughness": 0.55,
                "variation": 0.25,
                "noise_scale": 3.0,
            }
            if ground.get("wet_image"):
                wet_mat["image"] = ground["wet_image"]
            ground_mat = ground.get("material") or {}
            for key in ("normal_image", "texture_repeat"):
                if ground_mat.get(key):
                    wet_mat[key] = ground_mat[key]
            rep = ground_mat.get("texture_repeat", 1.0)
            rep_x = float(rep[0]) if isinstance(rep, (list, tuple)) else float(rep)
            wet_mat["texture_repeat"] = (rep_x, rep_x * (wet_width + 0.5) / wsize)
            strip = {
                "size": wsize,
                "position": (wx, shore_y - wet_width / 2.0 + 0.5, gz + 0.01),
            }
            wet_obj = add_plane("wet_sand", strip, wet_mat, bump=0.05)
            wet_obj.scale[1] = (wet_width + 0.5) / wsize
            log(f"wet sand band: width={wet_width} at shore y={shore_y}")

    ground_z = float(ground.get("position", (0, 0, 0))[2]) if ground else 0.0
    for prop in scene_spec.get("props", []) or []:
        add_prop(prop)
    for scatter in scene_spec.get("scatters", []) or []:
        add_scatter(scatter, ground_z)

    registry: list[dict] = []
    for model in scene_spec.get("models", []):
        import_model(model, registry)

    frames = int(plan["render"].get("frames", 120))
    track = None
    travel = 0.0
    if registry:
        follow = scene_spec["camera"].get("path") == "follow"
        if follow:
            model = registry[0]["model"]
            animation = model.get("animation") or {}
            if animation.get("kind") == "slide_x":
                travel = float(animation.get("distance", 0.0))
            elif animation.get("kind") == "clip":
                travel = float(animation.get("travel", 0.0))
            track = tuple(scene_spec["camera"].get("look_at", (0, 0, 1)))
        for entry in registry:
            apply_clip(entry, frames)

    scene = bpy.context.scene
    scene.frame_set(1)
    for entry in registry:
        if not entry["model"].get("ground", True):
            continue
        lowest = evaluated_min_z(entry["objects"])
        if lowest is not None:
            entry["root"].location.z += entry["root"].location.z - lowest
            log(f"ground {entry['root'].name}: lowest={lowest:.3f} -> root_z={entry['root'].location.z:.3f}")
    bpy.context.view_layer.update()

    for entry in registry:
        apply_slide(entry, frames)

    build_camera(scene_spec["camera"], frames, track, travel)
    add_lights(scene_spec.get("lights", []))
    configure_render(plan)

    # Closed-loop pre-render validation (contact-strip lesson): sample the
    # posed scene and surface floating/sunk grounding, framing and
    # foot-slide problems in the log + status, before spending the render.
    validation: dict = {"warnings": [], "models": {}}
    try:
        validation = validate_models(
            registry, frames, int(plan["render"].get("fps", 24)), ground_z
        )
    except Exception as exc:  # validation must never break a render
        log(f"WARNING: validate: skipped ({exc!r})")

    scene.frame_set(1)
    out_dir = plan["_paths"]["frames_dir"]
    os.makedirs(out_dir, exist_ok=True)

    log(f"rendering {frames} frames with {scene.render.engine} "
        f"at {scene.render.resolution_x}x{scene.render.resolution_y}")
    try:
        bpy.ops.render.render(animation=True)
    except RuntimeError as exc:
        # Some Blender builds ship without OpenImageDenoise; enabling it
        # then fails the whole render. Fall back to no denoising and retry.
        cycles = scene.cycles
        if "denois" not in str(exc).lower() or not getattr(cycles, "use_denoising", False):
            raise
        log("WARNING: denoiser unavailable in this Blender build; disabling denoising and retrying")
        cycles.use_denoising = False
        bpy.ops.render.render(animation=True)

    status = {
        "ok": True,
        "blender_version": bpy.app.version_string,
        "engine": scene.render.engine,
        "frames": frames,
        "fps": scene.render.fps,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "frames_dir": out_dir,
        "frame_pattern": plan["_paths"]["frame_pattern"] + "####.png",
        "validation": validation,
        "warnings": validation.get("warnings", []),
        "duration_seconds": round(time.time() - started, 2),
    }
    with open(plan["_paths"]["status"], "w", encoding="utf-8") as fh:
        json.dump(status, fh, indent=2)
    log(f"done in {status['duration_seconds']}s")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        # Best effort: signal failure so the runner can surface logs.
        try:
            argv = sys.argv
            if "--" in argv:
                with open(argv[argv.index("--") + 1], "r", encoding="utf-8") as fh:
                    plan = json.load(fh)
                with open(plan["_paths"]["status"], "w", encoding="utf-8") as fh:
                    json.dump({"ok": False, "error": traceback.format_exc()}, fh, indent=2)
        except Exception:
            pass
        sys.exit(1)
