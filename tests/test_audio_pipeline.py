"""End-to-end audio-only backend checks against real FFmpeg and ffprobe.

These are intentionally few: they are the only tests that prove the user-visible
promise that video is never re-encoded, the audio lands on the loudness target,
and the selected track selection is honored.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from avarch.adapters.audio import parse_loudnorm_measurement
from avarch.adapters.execution import execute_plan
from avarch.adapters.filesystem.plans import write_plan_artifacts
from avarch.adapters.probe import run_ffprobe
from avarch.adapters.validation import validate_output
from avarch.application.planning import build_plan
from avarch.models.plan import TranscodePlan
from tests.audio_fixtures import planning_context_from_media, resolved_audio_profile


@dataclass(frozen=True, slots=True)
class _Job:
    plan_hash: str
    output_path: str
    media_file_id: int


def _require_ffmpeg() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe required for the audio backend end-to-end test")


def _quiet_clip(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x120:rate=10:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-af",
            "volume=0.05",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            str(path),
        ],
        check=True,
        timeout=120,
    )
    return path


def _two_track_clip(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x120:rate=10:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:duration=3",
            "-filter_complex",
            "[1:a]volume=0.9[eng];[2:a]volume=0.2[jpn]",
            "-map",
            "0:v",
            "-map",
            "[eng]",
            "-map",
            "[jpn]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-metadata:s:a:0",
            "language=eng",
            "-metadata:s:a:1",
            "language=jpn",
            "-shortest",
            str(path),
        ],
        check=True,
        timeout=120,
    )
    return path


def _audio_only_clip(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-af",
            "volume=0.05",
            "-c:a",
            "flac",
            str(path),
        ],
        check=True,
        timeout=120,
    )
    return path


def _video_digest(path: Path) -> str:
    completed = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return hashlib.sha256(completed.stdout).hexdigest()


def _audio_digest(path: Path, *, stream: str) -> str:
    completed = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", stream, "-c", "copy", "-f", "md5", "-"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return hashlib.sha256(completed.stdout).hexdigest()


def _measured_loudness(path: Path) -> float:
    completed = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-loglevel",
            "info",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return float(parse_loudnorm_measurement(completed.stderr).input_i)


def _run_plan(tmp_path: Path, media: Path, plan: TranscodePlan) -> None:
    write_plan_artifacts(plan=plan, vapoursynth_script=None)
    assert execute_plan(plan) == "completed"
    report = asyncio.run(
        validate_output(
            job=_Job(
                plan_hash=plan.plan_hash,
                output_path=str(plan.output_path),
                media_file_id=plan.media_file_id,
            ),
            plan=plan,
            policy=plan.validation,
            runtime_paths=plan.runtime,
            clock=lambda: datetime.now(UTC),
        )
    )
    assert report.passed, report.failure_reasons


def _plan_for(tmp_path: Path, media: Path, profile_options: dict[str, object]) -> TranscodePlan:
    profile = resolved_audio_profile(**profile_options)  # pyright: ignore[reportArgumentType]
    context = planning_context_from_media(tmp_path, media, profile=profile)
    return build_plan(context, data_dir=tmp_path / ".avarch")


def test_normalizing_copies_the_video_and_hits_the_loudness_target(tmp_path: Path) -> None:
    _require_ffmpeg()
    media = _quiet_clip(tmp_path / "media" / "quiet.mkv")
    source_video_digest = _video_digest(media)
    plan = _plan_for(tmp_path, media, {})

    _run_plan(tmp_path, media, plan)

    assert plan.output_path.is_file()
    assert _video_digest(plan.output_path) == source_video_digest
    assert abs(_measured_loudness(plan.output_path) - (-16.0)) <= 1.0
    streams = run_ffprobe(plan.output_path)["streams"]
    assert [stream["codec_type"] for stream in streams] == ["video", "audio"]
    assert streams[1]["codec_name"] == "opus"
    # Re-running a completed plan must not re-encode.
    assert execute_plan(plan) == "already_complete"


def test_copy_mode_keeps_only_the_selected_audio_track(tmp_path: Path) -> None:
    _require_ffmpeg()
    media = _two_track_clip(tmp_path / "media" / "multi.mkv")
    english_digest = _audio_digest(media, stream="0:1")
    plan = _plan_for(
        tmp_path,
        media,
        {"codec": "copy", "bitrate": None, "normalize": False, "languages": ["eng"]},
    )

    _run_plan(tmp_path, media, plan)

    streams = run_ffprobe(plan.output_path)["streams"]
    assert [stream["codec_type"] for stream in streams] == ["video", "audio"]
    assert _audio_digest(plan.output_path, stream="0:1") == english_digest


def test_audio_only_source_produces_audio_only_output(tmp_path: Path) -> None:
    _require_ffmpeg()
    media = _audio_only_clip(tmp_path / "media" / "tone.flac")
    plan = _plan_for(tmp_path, media, {})

    _run_plan(tmp_path, media, plan)

    streams = run_ffprobe(plan.output_path)["streams"]
    assert [stream["codec_type"] for stream in streams] == ["audio"]
    assert abs(_measured_loudness(plan.output_path) - (-16.0)) <= 1.0
