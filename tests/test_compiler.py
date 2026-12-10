from pathlib import Path

import yaml

from c2v.compiler import build_plan
from c2v.spec import Project

ROOT = Path(__file__).resolve().parents[1]


def load_project() -> Project:
    data = yaml.safe_load((ROOT / "scenes" / "seashore.yaml").read_text())
    return Project.model_validate(data)


def test_model_path_is_absolute(tmp_path):
    project = load_project()
    plan = build_plan(project, ROOT / "scenes", tmp_path)
    model = plan["scene"]["models"][0]["file"]
    assert Path(model).is_absolute()
    assert Path(model).is_file()


def test_preview_halves_resolution(tmp_path):
    project = load_project()
    plan = build_plan(project, ROOT / "scenes", tmp_path, preview=True)
    assert plan["render"]["resolution"] == [640, 360]
    assert plan["render"]["samples"] <= 16
    assert plan["render"]["frames"] == 48


def test_paths_are_created(tmp_path):
    project = load_project()
    plan = build_plan(project, ROOT / "scenes", tmp_path)
    assert Path(plan["_paths"]["frames_dir"]).is_dir()
    assert plan["_paths"]["status"].endswith("status.json")


def test_stale_frames_are_cleared(tmp_path):
    project = load_project()
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "frame_0001.png").write_bytes(b"old")
    (tmp_path / "status.json").write_text("{}")
    build_plan(project, ROOT / "scenes", tmp_path)
    assert list(frames.glob("frame_*.png")) == []
    assert not (tmp_path / "status.json").exists()


def test_spec_is_not_mutated(tmp_path):
    project = load_project()
    before = project.model_dump()
    build_plan(project, ROOT / "scenes", tmp_path, preview=True)
    assert project.model_dump() == before
