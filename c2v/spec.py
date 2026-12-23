"""Declarative scene/render spec (Pydantic models).

A YAML file is validated into a :class:`Project`, then lowered into a
render plan by :mod:`c2v.compiler` and executed by the generic Blender
script in :mod:`c2v.blender.scene`.
"""

from __future__ import annotations

from typing import Literal, Optional, Union

from pydantic import BaseModel, Field

Vec3 = tuple[float, float, float]
Vec2 = tuple[int, int]


class Material(BaseModel):
    color: Vec3 = (0.8, 0.8, 0.8)
    roughness: float = 0.8
    metallic: float = 0.0
    transmission: float = 0.0
    ior: float = 1.45
    variation: float = 0.0
    noise_scale: float = 8.0
    # Optional image textures (resolved relative to the spec file).
    # `image` overrides `color`; `roughness_image` overrides `roughness`.
    image: Optional[str] = None
    roughness_image: Optional[str] = None
    normal_image: Optional[str] = None
    texture_repeat: Union[float, tuple[float, float]] = 1.0
    bump: float = 0.0
    bump_scale: float = 30.0


class Environment(BaseModel):
    hdri: Optional[str] = None
    hdri_rotation_degrees: float = 0.0
    background_color: Vec3 = (0.4, 0.7, 0.9)
    strength: float = 1.5
    mist_start: Optional[float] = None
    mist_depth: Optional[float] = None
    haze_color: Vec3 = (0.78, 0.84, 0.9)


class Ground(BaseModel):
    size: float = 200.0
    position: Vec3 = (0.0, 0.0, 0.0)
    wet_band_width: float = 0.0
    wet_image: Optional[str] = None
    material: Material = Field(default_factory=Material)


class Water(BaseModel):
    size: float = 200.0
    position: Vec3 = (0.0, 15.0, 0.05)
    foam_width: float = 0.0
    foam_color: Vec3 = (0.92, 0.96, 0.96)
    wave_height: float = 0.0
    wave_length: float = 16.0
    wave_speed: float = 1.0
    foam_height: float = 0.0
    # Shoreline surge: oscillate the water plane toward/away from the sand
    # (metres + period seconds) so the edge washes in and out.
    surge_amplitude: float = 0.0
    surge_period_seconds: float = 6.0
    subdivisions: int = 128
    material: Material = Field(
        default_factory=lambda: Material(
            color=(0.05, 0.25, 0.45), roughness=0.1, transmission=0.6, ior=1.33
        )
    )


class Animation(BaseModel):
    kind: Literal["none", "slide_x", "clip"] = "none"
    distance: float = 12.0
    clip: Optional[str] = None
    # clip only: repeat the action to fill the render, and optionally
    # translate the model root along +X (metres over the whole clip).
    loop: bool = False
    travel: float = 0.0


class Model(BaseModel):
    file: str
    name: Optional[str] = None
    position: Vec3 = (0.0, 0.0, 0.0)
    rotation: Vec3 = (0.0, 0.0, 0.0)
    scale: Vec3 = (1.0, 1.0, 1.0)
    ground: bool = True
    animation: Animation = Field(default_factory=Animation)


PrimitiveType = Literal["box", "cylinder", "sphere", "cone"]


class Prop(BaseModel):
    """A primitive mesh (box/cylinder/sphere/cone) placed explicitly."""

    type: PrimitiveType = "box"
    name: Optional[str] = None
    position: Vec3 = (0.0, 0.0, 0.0)
    rotation: Vec3 = (0.0, 0.0, 0.0)
    size: Vec3 = (1.0, 1.0, 1.0)  # full dimensions in metres
    material: Material = Field(default_factory=Material)


class Scatter(BaseModel):
    """Randomly placed primitives over a ground rectangle (deterministic seed)."""

    type: PrimitiveType = "box"
    count: int = 20
    area_min: tuple[float, float] = (-10.0, -10.0)
    area_max: tuple[float, float] = (10.0, 10.0)
    size_min: float = 0.2
    size_max: float = 1.0
    seed: int = 0
    material: Material = Field(default_factory=Material)


class Camera(BaseModel):
    position: Vec3 = (0.0, -14.0, 7.0)
    look_at: Vec3 = (0.0, 0.0, 1.0)
    path: Literal["static", "follow"] = "static"
    lens: float = 50.0
    focus_distance: Optional[float] = None
    aperture_fstop: Optional[float] = None
    # Handheld micro-motion amplitude in metres (0 = locked-off camera).
    # Subtle deterministic drift so shots feel filmed, not placed.
    noise_amplitude: float = Field(default=0.0, ge=0.0)


class Light(BaseModel):
    type: Literal["sun", "point", "area"] = "sun"
    energy: float = 3.0
    position: Vec3 = (5.0, 5.0, 10.0)
    rotation: Vec3 = (0.8, 0.4, 0.2)
    size: float = 5.0


class Scene(BaseModel):
    name: str = "scene"
    environment: Environment = Field(default_factory=Environment)
    ground: Optional[Ground] = Field(default_factory=Ground)
    water: Optional[Water] = None
    models: list[Model] = Field(default_factory=list)
    props: list[Prop] = Field(default_factory=list)
    scatters: list[Scatter] = Field(default_factory=list)
    camera: Camera = Field(default_factory=Camera)
    lights: list[Light] = Field(default_factory=lambda: [Light()])


class Render(BaseModel):
    engine: Literal["eevee", "cycles"] = "eevee"
    # "photoreal" preset: Cycles, >=128 samples, adaptive sampling,
    # OpenImageDenoise, motion blur (applied by the compiler; --preview
    # still caps resolution/samples/frames afterwards).
    preset: Optional[Literal["photoreal"]] = None
    adaptive_sampling: bool = False
    adaptive_threshold: float = 0.01
    denoising: bool = False
    denoiser: str = "OPENIMAGEDENOISE"
    motion_blur: bool = False
    resolution: Vec2 = (1920, 1080)
    fps: int = 24
    frames: int = 120
    samples: int = 64
    output: str = "out.mp4"
    crf: int = 18
    keep_frames: bool = False


class Project(BaseModel):
    scene: Scene = Field(default_factory=Scene)
    render: Render = Field(default_factory=Render)
