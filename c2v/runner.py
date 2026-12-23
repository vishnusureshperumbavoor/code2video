"""Headless Blender runner.

Launches the generic interpreter (:mod:`c2v.blender_scene`) in a fresh
Blender process, tees logs, validates the status file, and records a
manifest describing the run.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .compiler import build_plan
from .encode import encode_video
from .spec import Project

SCENE_SCRIPT = Path(__file__).with_name("blender_scene.py")
INSPECT_SCRIPT = Path(__file__).with_name("blender_inspect.py")

_BLENDER_CANDIDATES = (
    os.environ.get("C2V_BLENDER", ""),
    "/usr/local/bin/blender",
    "/usr/bin/blender",
    "/opt/blender/blender",
    "/snap/bin/blender",
)


class RenderError(RuntimeError):
    pass


def find_blender(explicit: str | None = None) -> str:
    candidates = [explicit] if explicit else []
    candidates.extend(_BLENDER_CANDIDATES)
    for candidate in candidates:
        if not candidate:
            continue
        found = shutil.which(candidate) if not os.path.isabs(candidate) else candidate
        if found and os.path.isfile(found) and os.access(found, os.X_OK):
            return found
    raise RenderError(
        "Blender not found. Install it or set C2V_BLENDER=/path/to/blender."
    )


def blender_version(blender: str) -> str:
    try:
        out = subprocess.run(
            [blender, "--version"], capture_output=True, text=True, timeout=60
        )
        return out.stdout.splitlines()[0].strip() if out.stdout else "unknown"
    except Exception:
        return "unknown"


def _spec_hash(spec_path: Path) -> str:
    return hashlib.sha256(spec_path.read_bytes()).hexdigest()[:16]


def _tee_run(cmd: list[str], log_path: Path, quiet: bool = False) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            log.write(line)
            if not quiet:
                sys.stdout.write(line)
        return proc.wait()


def inspect_asset(asset: Path, blender: str | None = None, quiet: bool = False) -> dict:
    blender = find_blender(blender)
    asset = asset.expanduser().resolve()
    if not asset.is_file():
        raise RenderError(f"asset not found: {asset}")

    work = asset.parent / ".c2v-inspect"
    work.mkdir(exist_ok=True)
    out_json = work / (asset.stem + ".json")

    cmd = [
        blender, "--background", "--factory-startup",
        "--python", str(INSPECT_SCRIPT), "--", str(asset), str(out_json),
    ]
    code = _tee_run(cmd, work / (asset.stem + ".log"), quiet=quiet)
    if code != 0 or not out_json.is_file():
        raise RenderError(f"inspect failed (exit {code}); see logs in {work}")
    return json.loads(out_json.read_text(encoding="utf-8"))


def render(
    project: Project,
    spec_path: Path,
    *,
    output: Path | None = None,
    work_dir: Path | None = None,
    preview: bool = False,
    photoreal: bool = False,
    keep_frames: bool = False,
    blender: str | None = None,
    quiet: bool = False,
) -> dict:
    spec_path = spec_path.resolve()
    spec_dir = spec_path.parent
    output = (output or (spec_dir / project.render.output)).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_dir = (work_dir or (Path.cwd() / ".c2v" / f"{project.scene.name}-{stamp}")).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)

    plan = build_plan(project, spec_dir, run_dir, preview=preview, photoreal=photoreal)
    plan_path = run_dir / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

    blender = find_blender(blender)
    cmd = [
        blender, "--background", "--factory-startup",
        "--python", str(SCENE_SCRIPT), "--", str(plan_path),
    ]

    if not quiet:
        print(f"[c2v] blender: {blender}")
        print(f"[c2v] spec:    {spec_path}")
        print(f"[c2v] run dir: {run_dir}")

    started = datetime.now(timezone.utc)
    code = _tee_run(cmd, run_dir / "blender.log", quiet=quiet)
    status_path = Path(plan["_paths"]["status"])
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}

    if code != 0 or not status.get("ok"):
        raise RenderError(
            f"Blender render failed (exit {code}). Logs: {run_dir / 'blender.log'}"
        )

    frames_dir = Path(plan["_paths"]["frames_dir"])
    frame_count = len(list(frames_dir.glob("frame_*.png")))
    if frame_count == 0:
        raise RenderError(f"no frames rendered in {frames_dir}")

    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "spec": str(spec_path),
        "spec_hash": _spec_hash(spec_path),
        "scene": project.scene.name,
        "blender": status.get("blender_version", "unknown"),
        "engine": status.get("engine", project.render.engine),
        "fps": int(project.render.fps),
        "frames": frame_count,
        "duration_seconds": round(frame_count / max(1, int(project.render.fps)), 3),
        "resolution": status.get("resolution", list(project.render.resolution)),
        "render_seconds": status.get("duration_seconds"),
        "warnings": status.get("warnings", []),
        "validation": status.get("validation", {}),
        "preview": preview,
        "photoreal": bool(photoreal or project.render.preset == "photoreal"),
        "run_dir": str(run_dir),
        "output": str(output),
        "wall_seconds": round((datetime.now(timezone.utc) - started).total_seconds(), 2),
    }

    if not quiet:
        print(f"[c2v] rendered {frame_count} frames, encoding -> {output}")
    encode_video(
        frames_dir,
        fps=int(project.render.fps),
        output=output,
        crf=int(project.render.crf),
        quiet=quiet,
    )

    manifest_path = run_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if not keep_frames:
        for png in frames_dir.glob("frame_*.png"):
            png.unlink()

    if not quiet:
        print(f"[c2v] manifest: {manifest_path}")
        print(f"[c2v] done: {output}")
    return manifest
