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

    if variation > 0.0:
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = float(noise_scale)
        noise.inputs["Detail"].default_value = 8.0
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].color = (*[max(0.0, c * (1.0 - variation)) for c in base], 1.0)
        ramp.color_ramp.elements[1].color = (*[min(1.0, c * (1.0 + variation)) for c in base], 1.0)
        nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
        nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])

    if float(spec.get("transmission", 0.0)) > 0.0 and hasattr(mat, "use_screen_refraction"):
        mat.use_screen_refraction = True

    if bump > 0.0:
        tex = nt.nodes.new("ShaderNodeTexNoise")
        tex.inputs["Scale"].default_value = 30.0
        tex.inputs["Detail"].default_value = 6.0
        bump_node = nt.nodes.new("ShaderNodeBump")
        bump_node.inputs["Strength"].default_value = bump
        nt.links.new(tex.outputs["Fac"], bump_node.inputs["Height"])
        nt.links.new(bump_node.outputs["Normal"], bsdf.inputs["Normal"])
        mat["c2v_bump"] = bump

    return mat


def pick_engine(requested: str) -> str:
    r = bpy.context.scene.render
    items = {item.identifier for item in r.bl_rna.properties["engine"].enum_items}
    if requested == "cycles":
        return "CYCLES" if "CYCLES" in items else "BLENDER_EEVEE"
    for candidate in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
        if candidate in items:
            return candidate
    return "CYCLES"


def aim_at(obj, target) -> None:
    direction = target - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def keyframe_linear(obj, data_path: str, frame: int, value) -> None:
    if "." in data_path:
        head, tail = data_path.split(".", 1)
        setattr(getattr(obj, head), tail, value)
    else:
        setattr(obj, data_path, value)
    obj.keyframe_insert(data_path=data_path, frame=frame)
    ad = obj.animation_data
    if ad and ad.action:
        for fc in ad.action.fcurves:
            if fc.data_path == data_path:
                for kp in fc.keyframe_points:
                    kp.interpolation = "LINEAR"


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


def apply_clip(entry: dict, frames: int) -> None:
    model = entry["model"]
    anim = model.get("animation") or {}
    if anim.get("kind") != "clip":
        return

    armature = find_armature(entry["objects"])
    if armature is None:
        log("WARNING: animation kind='clip' requested but model has no armature -- skipping")
        return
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
        for frame, value in ((1, x0), (frames, x0 + travel)):
            root.location.x = value
            root.keyframe_insert(data_path="location", index=0, frame=frame)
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
    cam = bpy.data.objects.new("c2v_camera", cam_data)
    bpy.context.collection.objects.link(cam)
    cam.location = tuple(cam_spec.get("position", (0, -14, 7)))
    bpy.context.scene.camera = cam

    from mathutils import Vector

    follow = cam_spec.get("path") == "follow"
    target_loc = Vector(track or cam_spec.get("look_at", (0, 0, 1)))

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
        scene.cycles.samples = samples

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


def cleanup_orphans() -> None:
    bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)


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

    ground = scene_spec.get("ground")
    if ground:
        bump = 0.05 if ground["material"].get("roughness", 0.8) > 0.5 else 0.0
        add_plane("ground", ground, ground["material"], bump=bump)
    water = scene_spec.get("water")
    if water:
        add_plane("water", water, water["material"], bump=0.05)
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

    scene.frame_set(1)
    out_dir = plan["_paths"]["frames_dir"]
    os.makedirs(out_dir, exist_ok=True)

    log(f"rendering {frames} frames with {scene.render.engine} "
        f"at {scene.render.resolution_x}x{scene.render.resolution_y}")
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
