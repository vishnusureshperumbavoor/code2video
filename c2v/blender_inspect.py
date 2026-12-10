"""Inspect a GLB/FBX inside Blender and report skeletons/actions as JSON.

Usage:
    blender --background --factory-startup --python blender_inspect.py -- asset.glb out.json
"""

from __future__ import annotations

import json
import os
import sys
import traceback

import bpy


def main() -> int:
    argv = sys.argv
    if "--" not in argv:
        print("expected: -- <asset> <out.json>", file=sys.stderr)
        return 2
    args = argv[argv.index("--") + 1:]
    asset, out_path = args[0], args[1]

    ext = os.path.splitext(asset)[1].lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=asset)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=asset)
    else:
        raise ValueError(f"unsupported asset type: {ext}")

    armatures = []
    for obj in bpy.data.objects:
        if obj.type != "ARMATURE":
            continue
        armatures.append({
            "name": obj.name,
            "bones": len(obj.data.bones),
            "bone_names": [b.name for b in obj.data.bones][:40],
        })

    actions = []
    for action in bpy.data.actions:
        actions.append({
            "name": action.name,
            "frame_range": [float(action.frame_range[0]), float(action.frame_range[1])],
            "fcurves": len(action.fcurves),
        })

    report = {
        "asset": os.path.abspath(asset),
        "blender_version": bpy.app.version_string,
        "objects": len(bpy.data.objects),
        "meshes": [o.name for o in bpy.data.objects if o.type == "MESH"],
        "armatures": armatures,
        "actions": actions,
        "has_armature": bool(armatures),
        "has_animation": bool(actions),
    }

    from mathutils import Vector

    mins = [float("inf")] * 3
    maxs = [float("-inf")] * 3
    for obj in bpy.data.objects:
        if obj.type != "MESH" or not obj.data.vertices:
            continue
        matrix = obj.matrix_world
        for vert in obj.data.vertices:
            world = matrix @ vert.co
            for i in range(3):
                mins[i] = min(mins[i], world[i])
                maxs[i] = max(maxs[i], world[i])
    if mins[0] != float("inf"):
        report["bounds"] = {
            "min": [round(v, 3) for v in mins],
            "max": [round(v, 3) for v in maxs],
            "size": [round(maxs[i] - mins[i], 3) for i in range(3)],
        }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
