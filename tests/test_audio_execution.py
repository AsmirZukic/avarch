from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from avarch.adapters import execution as execution_module
from avarch.adapters.audio import (
    LOUDNORM_MEASUREMENT_NAME,
    LoudnormMeasurement,
    build_audio_render_command,
    build_loudnorm_measure_command,
    parse_loudnorm_measurement,
)
from avarch.adapters.filesystem.scanner import create_file_snapshot
from avarch.application.planning import build_plan
from avarch.models.execution import InvalidExecutionPlanError, ToolUnavailableError
from avarch.models.plan import AudioRenderSpec
from tests.audio_fixtures import (
    planning_context,
    resolved_audio_profile,
)

FFMPEG_LOUDNORM_STDERR = """
[Parsed_loudnorm_0 @ 0x55d0] 
{
\t"input_i" : "-47.85",
\t"input_tp" : "-46.69",
\t"input_lra" : "0.00",
\t"input_thresh" : "-57.85",
\t"output_i" : "-15.96",
\t"output_tp" : "-14.87",
\t"output_lra" : "0.00",
\t"output_thresh" : "-25.96",
\t"normalization_type" : "dynamic",
\t"target_offset" : "-0.04"
}
size=N/A time=00:00:06.10 bitrate=N/A speed=41.8x
"""


def _render_spec(tmp_path: Path, **profile_options: Any) -> AudioRenderSpec:
    profile = resolved_audio_profile(**profile_options)
    plan = build_plan(
        planning_context(tmp_path, profile=profile),
        data_dir=tmp_path / ".avarch",
    )
    return plan.audio_render


def test_two_pass_measurement_uses_the_profile_targets(tmp_path: Path) -> None:
    command = build_loudnorm_measure_command(_render_spec(tmp_path))

    assert command[0] == "ffmpeg"
    assert command[command.index("-map") + 1] == "0:1"
    assert command[command.index("-af") + 1] == "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json"
    assert command[-2:] == ["null", "-"]


def test_render_applies_measured_values_for_linear_normalization(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path)
    measurement = parse_loudnorm_measurement(FFMPEG_LOUDNORM_STDERR)

    command = build_audio_render_command(spec, "/out/clip.mkv", measurement=measurement)
    audio_filter = command[command.index("-af") + 1]

    assert "measured_I=-47.85" in audio_filter
    assert "measured_TP=-46.69" in audio_filter
    assert "measured_LRA=0.00" in audio_filter
    assert "offset=-0.04" in audio_filter
    assert "linear=true" in audio_filter
    assert command[command.index("-b:a") + 1] == "160k"


def test_two_pass_render_requires_measurements(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path)

    with pytest.raises(InvalidExecutionPlanError, match="measurements"):
        build_audio_render_command(spec, "/out/clip.mkv")


def test_single_pass_render_skips_measurement_parameters(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path, loudness={"mode": "single-pass"})

    command = build_audio_render_command(spec, "/out/clip.mkv")
    audio_filter = command[command.index("-af") + 1]

    assert audio_filter == (
        "loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=-3.5dB:level=false"
    )


def test_two_pass_render_limits_peaks_below_the_true_peak_target(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path)
    measurement = parse_loudnorm_measurement(FFMPEG_LOUDNORM_STDERR)

    command = build_audio_render_command(spec, "/out/clip.mkv", measurement=measurement)
    audio_filter = command[command.index("-af") + 1]

    assert audio_filter.endswith(",alimiter=limit=-3.5dB:level=false")


def test_render_copies_video_track_and_selected_audio_only(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path)
    measurement = parse_loudnorm_measurement(FFMPEG_LOUDNORM_STDERR)

    command = build_audio_render_command(spec, "/out/clip.mkv", measurement=measurement)
    maps = [command[index + 1] for index, token in enumerate(command) if token == "-map"]

    assert maps[:2] == ["0:0", "0:1"]
    assert command[command.index("-c:v") + 1] == "copy"
    assert command[command.index("-map_metadata") + 1] == "0"
    assert command[command.index("-map_chapters") + 1] == "0"
    assert command[-1] == "/out/clip.mkv"


def test_copy_action_stream_copies_the_audio_track(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path, codec="copy", bitrate=None, normalize=False)

    command = build_audio_render_command(spec, "/out/clip.mkv")

    assert "-af" not in command
    assert command[command.index("-c:a") + 1] == "copy"
    assert "-b:a" not in command


def test_render_maps_selected_subtitles_and_target_channels(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path, channels=2)
    measurement = parse_loudnorm_measurement(FFMPEG_LOUDNORM_STDERR)

    command = build_audio_render_command(spec, "/out/clip.mkv", measurement=measurement)

    assert command[command.index("-ac:a:0") + 1] == "2"
    assert command[command.index("-c:s") + 1] == "copy"
    subtitle_maps = [
        command[index + 1]
        for index, token in enumerate(command)
        if token == "-map" and command[index + 1] not in {"0:0", "0:1"}
    ]
    assert subtitle_maps == ["0:3"]


def test_downmix_runs_before_normalization_and_limiting(tmp_path: Path) -> None:
    spec = _render_spec(tmp_path, channels=2)
    measurement = parse_loudnorm_measurement(FFMPEG_LOUDNORM_STDERR)

    measure_command = build_loudnorm_measure_command(spec)
    render_command = build_audio_render_command(
        spec, "/out/clip.mkv", measurement=measurement
    )

    assert measure_command[measure_command.index("-af") + 1].startswith(
        "aformat=channel_layouts=stereo,loudnorm="
    )
    render_filter = render_command[render_command.index("-af") + 1]
    assert render_filter.startswith("aformat=channel_layouts=stereo,loudnorm=")
    assert render_filter.endswith(",alimiter=limit=-3.5dB:level=false")


def test_measurement_parser_reads_the_ffmpeg_json_block() -> None:
    measurement = parse_loudnorm_measurement(FFMPEG_LOUDNORM_STDERR)

    assert measurement == LoudnormMeasurement(
        input_i="-47.85",
        input_tp="-46.69",
        input_lra="0.00",
        input_thresh="-57.85",
        target_offset="-0.04",
    )
    assert measurement.as_payload()["name"] == LOUDNORM_MEASUREMENT_NAME


def test_measurement_parser_rejects_silent_audio() -> None:
    stderr = FFMPEG_LOUDNORM_STDERR.replace('"-47.85"', '"-inf"')

    with pytest.raises(InvalidExecutionPlanError, match="silent"):
        parse_loudnorm_measurement(stderr)


def test_measurement_parser_reports_missing_output() -> None:
    with pytest.raises(InvalidExecutionPlanError, match="not found"):
        parse_loudnorm_measurement("Conversion failed.")


def test_preflight_requires_the_loudnorm_filter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = build_plan(planning_context(tmp_path), data_dir=tmp_path / ".avarch")
    plan = plan.model_copy(
        update={"source_fs_fingerprint": create_file_snapshot(plan.input_path).fs_fingerprint}
    )

    def codec_names(*args: object) -> set[str]:
        del args
        return {"aac", "eac3", "libopus"}

    def filter_names(*args: object) -> set[str]:
        del args
        return {"amix"}

    def tool_output(*args: object, **kwargs: object) -> str:
        del args, kwargs
        return "ok"

    def which(executable: str) -> str:
        return f"/usr/bin/{executable}"

    monkeypatch.setattr(execution_module, "_ffmpeg_codec_names", codec_names)
    monkeypatch.setattr(execution_module, "_ffmpeg_filter_names", filter_names)
    monkeypatch.setattr(execution_module, "_tool_version_output", tool_output)
    monkeypatch.setattr(execution_module.shutil, "which", which)

    with pytest.raises(ToolUnavailableError, match="loudnorm"):
        execution_module.preflight_execution(plan)
