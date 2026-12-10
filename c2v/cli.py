"""Command line interface: ``c2v render | validate | inspect | doctor``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
import yaml

from . import __version__
from .runner import RenderError, blender_version, find_blender, inspect_asset, render
from .spec import Project

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Compile a declarative scene spec into a rendered video using headless Blender.",
)


def _load_spec(path: Path) -> Project:
    if not path.is_file():
        raise typer.BadParameter(f"spec not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        return Project.model_validate(data)
    except Exception as exc:  # pydantic ValidationError
        raise typer.BadParameter(f"invalid spec: {exc}") from exc


def _check_paths(project: Project, spec_dir: Path) -> list[str]:
    problems = []
    for model in project.scene.models:
        p = Path(model.file).expanduser()
        p = p if p.is_absolute() else spec_dir / p
        if not p.is_file():
            problems.append(f"missing model: {p}")
    hdri = project.scene.environment.hdri
    if hdri:
        p = Path(hdri).expanduser()
        p = p if p.is_absolute() else spec_dir / p
        if not p.is_file():
            problems.append(f"missing HDRI: {p}")
    return problems


@app.command(name="render")
def render_cmd(
    spec: Path = typer.Argument(..., help="Path to the YAML scene spec."),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output video (mp4/webm)."),
    preview: bool = typer.Option(False, "--preview", help="Half resolution, low samples."),
    work_dir: Optional[Path] = typer.Option(None, "--work-dir", help="Where frames/logs are written."),
    keep_frames: bool = typer.Option(False, "--keep-frames", help="Keep rendered PNG frames."),
    blender: Optional[str] = typer.Option(None, "--blender", envvar="C2V_BLENDER", help="Blender executable."),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Only print errors."),
) -> None:
    """Render a spec to video."""
    project = _load_spec(spec)
    problems = _check_paths(project, spec.parent)
    if problems:
        for problem in problems:
            typer.echo(f"error: {problem}", err=True)
        raise typer.Exit(1)

    try:
        manifest = render(
            project,
            spec,
            output=output,
            work_dir=work_dir,
            preview=preview,
            keep_frames=keep_frames,
            blender=blender,
            quiet=quiet,
        )
    except RenderError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc

    typer.echo(json.dumps(manifest, indent=2))


@app.command()
def validate(spec: Path = typer.Argument(..., help="Path to the YAML scene spec.")) -> None:
    """Validate a spec and check that referenced assets exist."""
    project = _load_spec(spec)
    problems = _check_paths(project, spec.parent)
    for problem in problems:
        typer.echo(f"missing: {problem}", err=True)
    if problems:
        raise typer.Exit(1)

    r = project.render
    typer.echo(f"ok: scene '{project.scene.name}'")
    typer.echo(f"  models : {len(project.scene.models)}")
    typer.echo(f"  frames : {r.frames} @ {r.fps} fps = {r.frames / r.fps:.2f}s")
    typer.echo(f"  output : {r.resolution[0]}x{r.resolution[1]} {r.engine}")


@app.command()
def inspect(
    asset: Path = typer.Argument(..., help="GLB/GLTF/FBX asset to inspect."),
    blender: Optional[str] = typer.Option(None, "--blender", envvar="C2V_BLENDER"),
    quiet: bool = typer.Option(False, "--quiet", "-q"),
) -> None:
    """Report armatures and animation actions in a 3D asset."""
    try:
        report = inspect_asset(asset, blender=blender, quiet=quiet)
    except RenderError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(report, indent=2))
    if not report.get("has_animation"):
        typer.echo(
            "note: no actions found -- this asset can only be transformed statically "
            "(it cannot show a walk cycle without a rigged/animated source).",
            err=True,
        )


@app.command()
def doctor() -> None:
    """Check Blender/ffmpeg availability and versions."""
    import shutil

    ok = True
    try:
        blender = find_blender()
        typer.echo(f"blender : {blender} ({blender_version(blender)})")
    except RenderError as exc:
        ok = False
        typer.echo(f"blender : MISSING ({exc})", err=True)

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        import subprocess
        version = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True)
        first = (version.stdout or "").splitlines()[0] if version.stdout else "unknown"
        typer.echo(f"ffmpeg  : {ffmpeg} ({first})")
    else:
        ok = False
        typer.echo("ffmpeg  : MISSING", err=True)

    typer.echo(f"c2v     : {__version__}")
    if not ok:
        raise typer.Exit(1)


@app.command()
def version() -> None:
    """Print version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
