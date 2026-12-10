"""Retarget the Quaternius UAL walk cycle onto a Mixamo-named rig, headless.

The UAL skeleton is UE-style (pelvis, spine_01, thigh_l, ...).  Mixamo rigs
use mixamorig:Hips, mixamorig:Spine, mixamorig:LeftUpLeg, ... .  This script
copies the source's *world-space rotation delta* onto the target's rest pose,
which is robust to different bone rolls, then bakes the result into one
action and exports a GLB.

Only rotations are transferred (plus the pelvis bob/sway as a hips
translation), so bones stay attached to their parents.  Imported NLA tracks
are removed before baking, and the GLB is exported with ACTIONS mode; both
are required for the result to actually animate.

Usage:
  blender -b -P scripts/retarget_ual_walk.py -- \
      --target assets/models/character_rigged.glb \
      --source assets/models/UAL1_Standard.glb \
      --out    assets/models/character_walk.glb \
      [--action Walk_Loop_Armature] [--name Walk] [--frames 32]

The target must be a T/A-pose rig (e.g. an MIA ``mia-rig --anim none``
output).  The source clip is expected to be in place; use the renderer's
``animation.travel`` to move the character forward.
"""

from __future__ import annotations

import argparse
import os
import sys

import bpy
from mathutils import Quaternion, Vector


# UAL / UE bone -> Mixamo bone (prefix added later).
BONE_MAP = {
    "pelvis": "Hips",
    "spine_01": "Spine",
    "spine_02": "Spine1",
    "spine_03": "Spine2",
    "neck_01": "Neck",
    "Head": "Head",
    "clavicle_l": "LeftShoulder",
    "upperarm_l": "LeftArm",
    "lowerarm_l": "LeftForeArm",
    "hand_l": "LeftHand",
    "clavicle_r": "RightShoulder",
    "upperarm_r": "RightArm",
    "lowerarm_r": "RightForeArm",
    "hand_r": "RightHand",
    "thigh_l": "LeftUpLeg",
    "calf_l": "LeftLeg",
    "foot_l": "LeftFoot",
    "ball_l": "LeftToeBase",
    "thigh_r": "RightUpLeg",
    "calf_r": "RightLeg",
    "foot_r": "RightFoot",
    "ball_r": "RightToeBase",
}

for side, prefix in (("l", "Left"), ("r", "Right")):
    for finger, mix in (
        ("thumb", "Thumb"),
        ("index", "Index"),
        ("middle", "Middle"),
        ("ring", "Ring"),
        ("pinky", "Pinky"),
    ):
        for i in range(1, 4):
            BONE_MAP[f"{finger}_0{i}_{side}"] = f"{prefix}Hand{mix}{i}"


def find_armature(objects):
    for obj in objects:
        if obj.type == "ARMATURE":
            return obj
    return None


def import_glb(path: str) -> tuple[list, bpy.types.Object | None]:
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    return new, find_armature(new)


def strip_mixamo(name: str) -> str:
    for prefix in ("mixamorig:", "mixamorig_"):
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--target", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--action", default="Walk_Loop_Armature")
    p.add_argument("--name", default="Walk")
    p.add_argument("--frames", type=int, default=0, help="0 = full source action")
    p.add_argument("--no-fingers", action="store_true")
    args = p.parse_args(argv)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    target_objects, target_arm = import_glb(args.target)
    if target_arm is None:
        raise SystemExit(f"target has no armature: {args.target}")

    source_objects, source_arm = import_glb(args.source)
    if source_arm is None:
        raise SystemExit(f"source has no armature: {args.source}")

    source_action = bpy.data.actions.get(args.action)
    if source_action is None:
        # Importing a second armature named "Armature" renames the object and
        # its actions to "<name>.001"; accept that too.
        source_action = next(
            (
                a
                for a in bpy.data.actions
                if a.name.startswith(args.action + ".")
            ),
            None,
        )
    if source_action is None:
        names = ", ".join(a.name for a in bpy.data.actions)
        raise SystemExit(f"source action '{args.action}' not found; available: {names}")
    source_arm.animation_data_create()
    source_arm.animation_data.action = source_action
    slots = getattr(source_action, "slots", None)
    if slots and hasattr(source_arm.animation_data, "action_slot"):
        source_arm.animation_data.action_slot = slots[0]

    start = int(source_action.frame_range[0])
    end = int(source_action.frame_range[1])
    if args.frames:
        end = start + args.frames - 1

    target_rest = {b.name: b.matrix_local.copy() for b in target_arm.data.bones}
    source_rest = {b.name: b.matrix_local.copy() for b in source_arm.data.bones}
    target_world = target_arm.matrix_world.copy()
    source_world = source_arm.matrix_world.copy()

    # Mixamo names may carry a prefix (mixamorig: or mixamorig_).
    tgt_by_stripped = {strip_mixamo(n): n for n in target_rest}
    pairs: list[tuple[str, str]] = []
    for src_name, mix_name in BONE_MAP.items():
        if args.no_fingers and any(
            k in src_name for k in ("thumb_", "index_", "middle_", "ring_", "pinky_")
        ):
            continue
        if src_name in source_rest and mix_name in tgt_by_stripped:
            pairs.append((src_name, tgt_by_stripped[mix_name]))
    if not pairs:
        raise SystemExit("no matching bones between source and target")

    print(f"[retarget] {len(pairs)} bone pairs, frames {start}-{end}")
    for src, tgt in pairs:
        print(f"  {src} -> {tgt}")

    # Hierarchy order, parents first.
    order: list[str] = []
    seen: set[str] = set()

    def visit(name: str) -> None:
        if name in seen:
            return
        bone = target_arm.data.bones[name]
        if bone.parent:
            visit(bone.parent.name)
        seen.add(name)
        order.append(name)

    for _, tgt in pairs:
        visit(tgt)

    # The imported GLB may carry NLA tracks (Mixamo clips); they evaluate over
    # the active action and would make the bake/export read the wrong pose.
    target_arm.animation_data_create()
    for track in list(target_arm.animation_data.nla_tracks):
        target_arm.animation_data.nla_tracks.remove(track)
    target_arm.animation_data.use_nla = False

    # Bind the source's action to the target.
    action = bpy.data.actions.new(args.name)
    target_arm.animation_data.action = action
    slots = getattr(action, "slots", None)
    if slots and hasattr(target_arm.animation_data, "action_slot"):
        target_arm.animation_data.action_slot = slots[0]

    for pb in target_arm.pose.bones:
        pb.rotation_mode = "QUATERNION"

    hips_tgt = tgt_by_stripped.get("Hips")
    debug = bool(os.environ.get("RETARGET_DEBUG"))
    probe = tgt_by_stripped.get("LeftUpLeg")

    # Rest orientation of each target bone in world space, and the 3x3 that
    # maps a bone's local translation to world units (includes armature scale).
    rest_world_q = {
        name: (target_world @ m).to_quaternion() for name, m in target_rest.items()
    }
    rest_world_3x3 = {
        name: (target_world @ m).to_3x3() for name, m in target_rest.items()
    }

    for frame in range(start, end + 1):
        scene.frame_set(frame)
        world_q: dict[str, Quaternion] = {}
        pelvis_delta = Vector((0.0, 0.0, 0.0))
        for src_name, tgt_name in pairs:
            sp = source_arm.pose.bones[src_name]
            s_rest = source_rest[src_name]

            # Rotation deltas must be measured in world space: the two
            # armatures may use different axes, scales and units.
            s_pose_world = source_world @ sp.matrix
            s_rest_world = source_world @ s_rest
            delta = s_pose_world.to_quaternion() @ s_rest_world.to_quaternion().inverted()
            world_q[tgt_name] = delta @ rest_world_q[tgt_name]

            if tgt_name == hips_tgt:
                pelvis_delta = s_pose_world.translation - s_rest_world.translation

        # Rotation-only basis keeps every bone attached to its parent; only the
        # hips get a translation (the source's bob/sway/step).
        bake_frame = frame - start + 1
        for tgt_name in order:
            if tgt_name not in world_q:
                continue
            bone = target_arm.data.bones[tgt_name]
            if bone.parent is None:
                basis_q = rest_world_q[tgt_name].inverted() @ world_q[tgt_name]
            else:
                pname = bone.parent.name
                parent_world = world_q.get(pname, rest_world_q[pname])
                basis_q = (
                    parent_world
                    @ rest_world_q[pname].inverted()
                    @ rest_world_q[tgt_name]
                ).inverted() @ world_q[tgt_name]

            pb = target_arm.pose.bones[tgt_name]
            pb.rotation_quaternion = basis_q.normalized()
            if tgt_name == hips_tgt:
                pb.location = rest_world_3x3[tgt_name].inverted() @ pelvis_delta
            else:
                pb.location = (0.0, 0.0, 0.0)
            pb.scale = (1.0, 1.0, 1.0)
            pb.keyframe_insert("location", frame=bake_frame)
            pb.keyframe_insert("rotation_quaternion", frame=bake_frame)
            pb.keyframe_insert("scale", frame=bake_frame)

    for fc in action.fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"

    scene.frame_start = 1
    scene.frame_end = end - start + 1
    print(f"[retarget] baked {scene.frame_end} frames into action '{action.name}'")

    if debug and probe:
        for f in (1, 9, 17):
            scene.frame_set(f)
            pb = target_arm.pose.bones[probe]
            w = target_arm.matrix_world @ pb.head
            print(f"[debug] eval f{f} {probe} world={tuple(round(v, 3) for v in w)}")

    # Export only the target rig + its meshes.  ACTIONS (what MIA's own
    # merge_anim.py uses) binds the action explicitly; ACTIVE_ACTIONS samples
    # the live pose and came out static here.
    bpy.ops.object.select_all(action="DESELECT")
    for obj in target_objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = target_arm

    # Drop the source armature/meshes and every imported action so the
    # exporter cannot pick up a leftover clip.
    for obj in source_objects:
        bpy.data.objects.remove(obj, do_unlink=True)
    for act in list(bpy.data.actions):
        if act is not action:
            bpy.data.actions.remove(act)

    target_arm.animation_data.action = action
    slots = getattr(action, "slots", None)
    if slots and hasattr(target_arm.animation_data, "action_slot"):
        target_arm.animation_data.action_slot = slots[0]

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    kwargs = dict(
        filepath=os.path.abspath(args.out),
        export_format="GLB",
        use_selection=True,
        export_animations=True,
        export_frame_range=True,
    )
    props = bpy.ops.export_scene.gltf.get_rna_type().properties.keys()
    if "export_animation_mode" in props:
        mode = bpy.ops.export_scene.gltf.get_rna_type().properties[
            "export_animation_mode"
        ].enum_items.keys()
        kwargs["export_animation_mode"] = "ACTIONS" if "ACTIONS" in mode else "SCENE"
    if "export_nla_strips" in props:
        kwargs["export_nla_strips"] = False
    bpy.ops.export_scene.gltf(**kwargs)
    print(f"[retarget] wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
