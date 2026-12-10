"""ffmpeg encoding wrapper."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class EncodeError(RuntimeError):
    pass


def count_frames(frames_dir: Path) -> int:
    return len(list(frames_dir.glob("frame_*.png")))


def encode_video(
    frames_dir: Path,
    *,
    fps: int,
    output: Path,
    crf: int = 18,
    quiet: bool = False,
) -> Path:
    if not shutil.which("ffmpeg"):
        raise EncodeError("ffmpeg not found on PATH")
    if count_frames(frames_dir) == 0:
        raise EncodeError(f"no PNG frames found in {frames_dir}")

    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    pattern = str(frames_dir / "frame_%04d.png")
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", str(int(fps)),
        "-start_number", "1",
        "-i", pattern,
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
    ]

    if output.suffix.lower() == ".webm":
        cmd += ["-c:v", "libvpx-vp9", "-crf", str(int(crf)), "-b:v", "0"]
    else:
        cmd += [
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", str(int(crf)),
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
        ]
    cmd.append(str(output))

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-8:]
        raise EncodeError("ffmpeg failed:\n" + "\n".join(tail))
    if not quiet:
        size_mb = output.stat().st_size / (1024 * 1024)
        print(f"[c2v] encoded {output.name} ({size_mb:.1f} MB)")
    return output
