from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from avarch.adapters.filesystem.plans import write_plan_artifacts
from avarch.application.planning import ProfileNotApplicableError, build_plan
from avarch.config import AppConfig
from avarch.models.plan import TranscodePlan
from avarch.profiles.models import ProfileDocument
from avarch.profiles.registry import ProfileRegistry
from tests.audio_fixtures import (
    audio_profile_document_data,
    planning_context,
    probe_without_video_stream,
    resolved_audio_profile,
)
from tests.probe_fixtures import representative_probe_payload


def test_builtin_audio_profile_needs_no_video_encoder() -> None:
    config = AppConfig.model_validate({"profile_registry": {"search_paths": []}})
    resolved = ProfileRegistry.from_config(config).get("audio_normalize")

    assert resolved.profile.backend == "audio"
    assert resolved.profile.video is None
    assert resolved.profile.av1an is None
    assert resolved.profile.nvenc is None
    assert resolved.profile.audio.normalize is True
    assert resolved.profile.audio.loudness.i == -16.0
    assert resolved.profile.audio.loudness.tp == -2.0
    assert resolved.profile.audio.channels == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"video": {"max_width": 1920}},
        {"av1an": {"encoder": "svt-av1", "video_args": "--crf 28"}},
    ],
)
def test_audio_backend_rejects_video_settings(overrides: dict[str, object]) -> None:
    data = audio_profile_document_data()
    data.update(overrides)

    with pytest.raises(ValidationError):
        ProfileDocument.model_validate(data)


def test_audio_backend_rejects_copy_with_normalization() -> None:
    data = audio_profile_document_data(codec="copy", bitrate=None)

    with pytest.raises(ValidationError):
        ProfileDocument.model_validate(data)


def test_video_backend_rejects_audio_normalization() -> None:
    data = audio_profile_document_data()
    data.update(
        {
            "backend": "av1an",
            "video": {"max_width": 1920},
            "av1an": {
                "encoder": "svt-av1",
                "workers": 1,
                "video_args": "--crf 28",
            },
            "audio": {
                "codec": "libopus",
                "bitrate": "128k",
                "channels": 2,
                "languages": ["eng"],
                "normalize": True,
            },
        }
    )

    with pytest.raises(ValidationError):
        ProfileDocument.model_validate(data)


def test_audio_plan_copies_video_and_normalizes_the_main_track(tmp_path: Path) -> None:
    plan = build_plan(planning_context(tmp_path), data_dir=tmp_path / ".avarch")

    assert plan.schema_version == 7
    assert plan.encoding_backend == "audio"
    assert plan.output_path.name == "clip.avarch-audio.mkv"
    render = plan.audio_render
    assert render.video_stream_index == 0
    assert render.audio_stream_index == 1
    assert render.audio_action == "normalize"
    assert render.normalize_mode == "two-pass"
    assert render.audio_codec == "libopus"
    assert render.loudness is not None
    assert render.loudness.i == -16.0
    assert plan.audio is not None
    assert plan.audio.source_commentary is False
    assert "vapoursynth" not in plan.model_dump(mode="json")


def test_audio_plan_expects_the_copied_video_and_source_channels(tmp_path: Path) -> None:
    plan = build_plan(planning_context(tmp_path), data_dir=tmp_path / ".avarch")
    policy = plan.validation

    assert policy.expected_video_stream_count == 1
    assert policy.expected_video_codec == "hevc"
    assert policy.expected_width == 3840
    assert policy.expected_height == 2160
    assert policy.expected_audio_stream_count == 1
    assert policy.expected_audio_codec == "opus"
    assert policy.expected_audio_channels == 6
    assert policy.expected_audio_language == "eng"


def test_builtin_profile_downmixes_to_stereo_mkv(tmp_path: Path) -> None:
    plan = build_plan(
        planning_context(tmp_path, profile=_builtin_audio_profile()),
        data_dir=tmp_path / ".avarch",
    )

    assert plan.output_container == "mkv"
    assert plan.output_path.suffix == ".mkv"
    assert plan.audio is not None
    assert plan.audio.target_channels == 2
    assert plan.audio.target_codec == "libopus"
    assert plan.audio.target_bitrate == "160k"
    assert plan.audio_render.audio_channels == 2
    assert plan.validation.expected_audio_channels == 2


def _builtin_audio_profile():
    from avarch.config import AppConfig
    from avarch.profiles.registry import ProfileRegistry

    config = AppConfig.model_validate({"profile_registry": {"search_paths": []}})
    return ProfileRegistry.from_config(config).get("audio_normalize")


def test_audio_plan_allows_in_place_promotion(tmp_path: Path) -> None:
    plan = build_plan(planning_context(tmp_path), data_dir=tmp_path / ".avarch")

    assert plan.promotion.allowed_modes == (
        "keep-original",
        "move-original-to-backup",
        "replace-atomic",
    )
    assert plan.promotion.keep_original_name_suffix == ".avarch-audio"


def test_audio_plan_supports_audio_only_sources(tmp_path: Path) -> None:
    plan = build_plan(
        planning_context(
            tmp_path,
            profile=None,
            probe_payload=probe_without_video_stream(),
        ),
        data_dir=tmp_path / ".avarch",
    )

    assert plan.audio_render.video_stream_index is None
    assert plan.validation.expected_video_stream_count == 0
    assert plan.validation.expected_video_codec is None
    assert plan.validation.expected_width is None


def test_audio_profile_is_not_applicable_without_audio_streams(tmp_path: Path) -> None:
    payload = probe_without_video_stream()
    payload["streams"] = [
        stream
        for stream in payload["streams"]
        if stream.get("codec_type") != "audio"
    ]

    with pytest.raises(ProfileNotApplicableError, match="no audio stream"):
        build_plan(
            planning_context(tmp_path, probe_payload=payload),
            data_dir=tmp_path / ".avarch",
        )


def test_audio_copy_profile_keeps_selected_track_without_transcoding(tmp_path: Path) -> None:
    from tests.audio_fixtures import resolved_audio_profile

    profile = resolved_audio_profile(codec="copy", bitrate=None, normalize=False)
    plan = build_plan(
        planning_context(tmp_path, profile=profile),
        data_dir=tmp_path / ".avarch",
    )

    assert plan.audio_render.audio_action == "copy"
    assert plan.audio_render.audio_codec is None
    assert plan.audio_render.loudness is None
    assert plan.validation.expected_audio_codec == "eac3"


def test_audio_plan_hash_changes_with_loudness_targets(tmp_path: Path) -> None:
    from tests.audio_fixtures import resolved_audio_profile

    quiet = build_plan(
        planning_context(
            tmp_path, profile=resolved_audio_profile(loudness={"i": -16.0})
        ),
        data_dir=tmp_path / ".avarch",
    )
    loud = build_plan(
        planning_context(
            tmp_path, profile=resolved_audio_profile(loudness={"i": -23.0})
        ),
        data_dir=tmp_path / ".avarch",
    )

    assert quiet.plan_hash != loud.plan_hash
    assert quiet.artifacts.artifact_dir != loud.artifacts.artifact_dir


def test_audio_plan_artifact_bundle_contains_no_vapoursynth_script(tmp_path: Path) -> None:
    plan = build_plan(planning_context(tmp_path), data_dir=tmp_path / ".avarch")

    write_plan_artifacts(plan=plan, vapoursynth_script=None)

    artifact_dir = plan.artifacts.artifact_dir
    assert sorted(path.name for path in artifact_dir.iterdir()) == [
        "audio.command.json",
        "plan.json",
        "validation-policy.json",
    ]
    assert plan.artifacts.audio_command_json.is_file()


def test_audio_plan_rejects_a_video_encoder_command() -> None:
    plan_payload = _video_plan_payload_for_audio_backend()

    with pytest.raises(ValidationError, match="video encoder"):
        TranscodePlan.model_validate(plan_payload)


def test_auto_output_keeps_mp4_container_and_source_audio_quality(tmp_path: Path) -> None:
    payload = representative_probe_payload()
    payload["format"]["format_name"] = "mov,mp4,m4a,3gp,3g2,mj2"
    audio = payload["streams"][1]
    audio["codec_name"] = "aac"
    audio["bit_rate"] = "224000"
    profile = resolved_audio_profile(codec="auto", bitrate="auto", container="auto")

    plan = build_plan(
        planning_context(tmp_path, profile=profile, probe_payload=payload),
        data_dir=tmp_path / ".avarch",
    )

    assert plan.output_container == "mp4"
    assert plan.output_path.name.endswith(".avarch-audio.mp4")
    assert plan.audio_render.container == "mp4"
    assert plan.audio_render.audio_codec == "aac"
    assert plan.audio_render.audio_bitrate == "320k"
    assert plan.validation.accepted_container_names == ["mov,mp4,m4a,3gp,3g2,mj2"]
    assert plan.validation.expected_audio_codec == "aac"


def test_auto_output_keeps_matroska_and_caps_source_bitrate(tmp_path: Path) -> None:
    payload = representative_probe_payload()
    audio = payload["streams"][1]
    audio["codec_name"] = "eac3"
    audio["bit_rate"] = "640000"
    profile = resolved_audio_profile(codec="auto", bitrate="auto")

    plan = build_plan(
        planning_context(tmp_path, profile=profile, probe_payload=payload),
        data_dir=tmp_path / ".avarch",
    )

    assert plan.output_container == "mkv"
    assert plan.audio_render.audio_codec == "libopus"
    assert plan.audio_render.audio_bitrate == "512k"


def test_auto_bitrate_falls_back_to_a_multichannel_default(tmp_path: Path) -> None:
    profile = resolved_audio_profile(codec="auto", bitrate="auto")
    plan = build_plan(
        planning_context(tmp_path, profile=profile),
        data_dir=tmp_path / ".avarch",
    )

    assert plan.audio_render.audio_codec == "libopus"
    assert plan.audio_render.audio_bitrate == "256k"


def test_auto_audio_settings_are_rejected_for_video_backends() -> None:
    for override in ({"codec": "auto"}, {"bitrate": "auto"}):
        audio_settings: dict[str, object] = {
            "codec": "libopus",
            "bitrate": "128k",
            "channels": 2,
        }
        audio_settings.update(override)
        data = audio_profile_document_data()
        data.update(
            {
                "backend": "av1an",
                "video": {"max_width": 1920},
                "av1an": {"encoder": "svt-av1", "workers": 1, "video_args": "--crf 28"},
                "audio": audio_settings,
            }
        )
        with pytest.raises(ValidationError):
            ProfileDocument.model_validate(data)

    mp4 = audio_profile_document_data(container="mp4")
    mp4.update(
        {
            "backend": "av1an",
            "video": {"max_width": 1920},
            "av1an": {"encoder": "svt-av1", "workers": 1, "video_args": "--crf 28"},
        }
    )
    with pytest.raises(ValidationError, match="container"):
        ProfileDocument.model_validate(mp4)


def _video_plan_payload_for_audio_backend() -> dict[str, object]:
    from tests.test_execution import _sample_plan  # pyright: ignore[reportPrivateUsage]

    tmp_path = Path("/tmp/avarch-audio-plan-validator")
    tmp_path.mkdir(parents=True, exist_ok=True)
    plan = _sample_plan(tmp_path)
    payload = plan.model_dump(mode="json")
    payload["schema_version"] = 7
    payload["backend"] = "audio"
    return payload
