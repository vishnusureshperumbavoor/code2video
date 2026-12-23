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


def _resolve_material(material: dict | None, base: Path) -> None:
    if not material:
        return
    for key in ("image", "roughness_image", "normal_image"):
        if material.get(key):
            material[key] = _resolve(material[key], base)


def build_plan(
    project: Project,
    spec_dir: Path,
    work_dir: Path,
    *,
    preview: bool = False,
    photoreal: bool = False,
) -> dict:
    plan = project.model_dump()

    for model in plan["scene"]["models"]:
        model["file"] = _resolve(model["file"], spec_dir)

    hdri = plan["scene"]["environment"].get("hdri")
    if hdri:
        plan["scene"]["environment"]["hdri"] = _resolve(hdri, spec_dir)

    scene = plan["scene"]
    for section in ("ground", "water"):
        if scene.get(section):
            _resolve_material(scene[section].get("material"), spec_dir)
    if scene.get("ground") and scene["ground"].get("wet_image"):
        scene["ground"]["wet_image"] = _resolve(scene["ground"]["wet_image"], spec_dir)
    for prop in scene.get("props", []):
        _resolve_material(prop.get("material"), spec_dir)
    for scatter in scene.get("scatters", []):
        _resolve_material(scatter.get("material"), spec_dir)

    render = plan["render"]
    if photoreal or render.get("preset") == "photoreal":
        render["engine"] = "cycles"
        render["samples"] = max(int(render["samples"]), 128)
        render["adaptive_sampling"] = True
        render["adaptive_threshold"] = 0.01
        render["denoising"] = True
        render["denoiser"] = "OPENIMAGEDENOISE"
        render["motion_blur"] = True

    if preview:
        w, h = render["resolution"]
        render["resolution"] = [max(1, w // 2), max(1, h // 2)]
        render["samples"] = min(int(render["samples"]), 16)
        full_frames = int(render["frames"])
        render["frames"] = min(full_frames, max(1, int(render["fps"]) * 2))
        # Keep speeds (m/s) identical in preview: scale root travel/slide
        # distances by the truncated fraction, otherwise the character
        # races at ~frames ratio x speed and feet visibly slide.
        if full_frames > 0 and render["frames"] < full_frames:
            scale = render["frames"] / full_frames
            for model in plan["scene"]["models"]:
                anim = model.get("animation") or {}
                if anim.get("travel"):
                    anim["travel"] = float(anim["travel"]) * scale
                if anim.get("kind") == "slide_x" and anim.get("distance"):
                    anim["distance"] = float(anim["distance"]) * scale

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
