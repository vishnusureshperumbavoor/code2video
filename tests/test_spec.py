from pathlib import Path

import yaml

from c2v.spec import Project

ROOT = Path(__file__).resolve().parents[1]


def load_example() -> Project:
    data = yaml.safe_load((ROOT / "scenes" / "seashore.yaml").read_text())
    return Project.model_validate(data)


def test_example_spec_parses():
    project = load_example()
    assert project.scene.name == "seashore"
    assert len(project.scene.models) == 1
    assert project.scene.models[0].animation.kind == "slide_x"


def test_duration_math():
    project = load_example()
    assert project.render.frames / project.render.fps == 5.0


def test_defaults():
    project = Project()
    assert project.scene.camera.path == "static"
    assert project.render.engine == "eevee"
    assert project.render.frames == 120


def test_water_is_opt_in():
    assert Project().scene.water is None
    assert Project().scene.ground is not None


def test_model_grounding_default():
    data = {"scene": {"models": [{"file": "x.glb"}]}}
    project = Project.model_validate(data)
    assert project.scene.models[0].ground is True


def test_clip_loop_and_travel():
    data = {
        "scene": {
            "models": [
                {
                    "file": "x.glb",
                    "animation": {"kind": "clip", "clip": "Walk", "loop": True, "travel": 6},
                }
            ]
        }
    }
    anim = Project.model_validate(data).scene.models[0].animation
    assert anim.kind == "clip"
    assert anim.loop is True
    assert anim.travel == 6.0

