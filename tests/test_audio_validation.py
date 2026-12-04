from __future__ import annotations

from pathlib import Path

from avarch.adapters.validation import validate_audio_streams, validate_video_streams
from avarch.application.planning import build_plan
from avarch.domain.validation import ValidationCheckStatus, checks_pass
from avarch.models.probe import AudioStream, VideoStream
from avarch.models.validation import ObservedValidationMedia
from tests.audio_fixtures import planning_context, probe_without_video_stream


def _plan(tmp_path: Path):
    return build_plan(planning_context(tmp_path), data_dir=tmp_path / ".avarch")


def _observed(
    *,
    video: list[VideoStream],
    audio: list[AudioStream],
) -> ObservedValidationMedia:
    return ObservedValidationMedia(
        output_size_bytes=1024,
        container="matroska,webm",
        duration_seconds=600.0,
        video_streams=video,
        audio_streams=audio,
        subtitle_streams=[],
    )


def test_copied_video_and_normalized_audio_pass_validation(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    observed = _observed(
        video=[VideoStream(index=0, codec="hevc", width=3840, height=2160)],
        audio=[AudioStream(index=1, codec="opus", channels=6, language="eng")],
    )

    checks = validate_video_streams(plan.validation, observed) + validate_audio_streams(
        plan.validation, observed
    )

    assert {check.status for check in checks} == {ValidationCheckStatus.PASS}


def test_transcoded_video_is_rejected_for_audio_plans(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    observed = _observed(
        video=[VideoStream(index=0, codec="av1", width=1920, height=1080)],
        audio=[AudioStream(index=1, codec="opus", channels=6, language="eng")],
    )

    checks = validate_video_streams(plan.validation, observed)

    failures = {check.name for check in checks if check.status == ValidationCheckStatus.FAIL}
    assert failures == {"video_codec", "resolution"}


def test_audio_only_output_passes_without_video_streams(tmp_path: Path) -> None:
    plan = build_plan(
        planning_context(tmp_path, probe_payload=probe_without_video_stream()),
        data_dir=tmp_path / ".avarch",
    )
    observed = _observed(
        video=[],
        audio=[AudioStream(index=0, codec="opus", channels=2, language="eng")],
    )

    checks = validate_video_streams(plan.validation, observed)

    assert checks_pass(checks)


def test_missing_audio_stream_fails_validation(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    observed = _observed(
        video=[VideoStream(index=0, codec="hevc", width=3840, height=2160)],
        audio=[],
    )

    checks = validate_audio_streams(plan.validation, observed)

    failures = {check.name for check in checks if check.status == ValidationCheckStatus.FAIL}
    assert failures == {"audio_stream_count", "audio_codec", "audio_channels", "audio_language"}
