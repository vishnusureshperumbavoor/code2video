"""Lower a validated :class:`Project` into a concrete render plan (JSON).

The compiler fills in defaults, resolves every external asset to an
absolute path, and adds the internal bookkeeping paths the Blender
runner script needs. The Blender side is a single generic interpreter,
so nothing here generates Python code -- that keeps runs deterministic.
"""

from __future__ import annotations

from pathlib import Path

from .spec import Project


def _resolve(path_str: str, base: Path) -> str:
    p = Path(path_str).expanduser()
    if not p.is_absolute():
        p = base / p
    return str(p.resolve())


def build_plan(
    project: Project,
    spec_dir: Path,
    work_dir: Path,
    *,
    preview: bool = False,
) -> dict:
    plan = project.model_dump()

    for model in plan["scene"]["models"]:
        model["file"] = _resolve(model["file"], spec_dir)

    hdri = plan["scene"]["environment"].get("hdri")
    if hdri:
        plan["scene"]["environment"]["hdri"] = _resolve(hdri, spec_dir)

    render = plan["render"]
    if preview:
        w, h = render["resolution"]
        render["resolution"] = [max(1, w // 2), max(1, h // 2)]
        render["samples"] = min(int(render["samples"]), 16)
        render["frames"] = min(int(render["frames"]), max(1, int(render["fps"]) * 2))

    frames_dir = work_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for stale in frames_dir.glob("frame_*.png"):
        stale.unlink()

    status_path = work_dir / "status.json"
    if status_path.is_file():
        status_path.unlink()

    plan["_paths"] = {
        "work_dir": str(work_dir),
        "frames_dir": str(frames_dir),
        "frame_pattern": str(frames_dir / "frame_"),
        "status": str(status_path),
    }
    return plan
