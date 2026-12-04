"""FFmpeg command construction for the audio-only backend.

The audio backend never re-encodes video. It runs at most two FFmpeg passes
over the source:

1. a loudness measurement pass when normalization is requested;
2. the render pass that copies video/subtitles and writes the audio stream.

Both passes are pure functions of the plan spec (plus the measurement output),
so the rendered commands are reproducible and testable without FFmpeg.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import cast

from avarch.models.execution import InvalidExecutionPlanError
from avarch.models.plan import AudioLoudnessTargets, AudioRenderSpec

LOUDNORM_FILTER = "loudnorm"
AUDIO_LIMITER_HEADROOM_DB = 2.0
CHANNEL_LAYOUT_NAMES: dict[int, str] = {
    1: "mono",
    2: "stereo",
    6: "5.1",
    8: "7.1",
}
LOUDNORM_MEASUREMENT_NAME = "loudnorm-measurement-v1"

_MEASUREMENT_FIELDS = (
    "input_i",
    "input_tp",
    "input_lra",
    "input_thresh",
    "output_i",
    "output_tp",
    "output_lra",
    "output_thresh",
    "normalization_type",
    "target_offset",
)

_NUMERIC_MEASUREMENT_FIELDS = frozenset(
    {
        "input_i",
        "input_tp",
        "input_lra",
        "input_thresh",
        "output_i",
        "output_tp",
        "output_lra",
        "output_thresh",
        "target_offset",
    }
)

_SAFE_CODEC = re.compile(r"[A-Za-z0-9_.-]+")
_SAFE_BITRATE = re.compile(r"[0-9]+[kKmM]?")


@dataclass(frozen=True, slots=True)
class LoudnormMeasurement:
    """First-pass statistics required by linear second-pass normalization."""

    input_i: str
    input_tp: str
    input_lra: str
    input_thresh: str
    target_offset: str

    def as_payload(self) -> dict[str, str]:
        return {
            "name": LOUDNORM_MEASUREMENT_NAME,
            "input_i": self.input_i,
            "input_tp": self.input_tp,
            "input_lra": self.input_lra,
            "input_thresh": self.input_thresh,
            "target_offset": self.target_offset,
        }


def _loudnorm_targets(loudness: AudioLoudnessTargets) -> str:
    return f"I={loudness.i:g}:TP={loudness.tp:g}:LRA={loudness.lra:g}"


def peak_limiter_filter(loudness: AudioLoudnessTargets) -> str:
    """Clamp sample peaks below the true-peak target.

    Lossy encoders overshoot the loudnorm true-peak target by roughly 2 to 3 dB
    on dense material, so the limiter leaves that much extra headroom before
    encoding.
    """

    ceiling = loudness.tp - AUDIO_LIMITER_HEADROOM_DB
    return f"alimiter=limit={ceiling:g}dB:level=false"


def loudnorm_measure_filter(loudness: AudioLoudnessTargets) -> str:
    return f"{LOUDNORM_FILTER}={_loudnorm_targets(loudness)}:print_format=json"


def channel_layout_filter(spec: AudioRenderSpec) -> str | None:
    """Force the target channel layout before normalization.

    Downmixing after ``loudnorm`` would invalidate the measured gain and can
    raise peaks above the limiter ceiling, so the layout conversion runs first
    and normalization measures the downmixed signal.
    """

    if spec.audio_channels is None:
        return None
    layout = CHANNEL_LAYOUT_NAMES.get(spec.audio_channels)
    if layout is None:
        raise InvalidExecutionPlanError(
            f"Unsupported audio channel count: {spec.audio_channels}"
        )
    return f"aformat=channel_layouts={layout}"


def _join_filters(*parts: str | None) -> str:
    return ",".join(part for part in parts if part)


def loudnorm_apply_filter(
    loudness: AudioLoudnessTargets,
    measurement: LoudnormMeasurement,
) -> str:
    return (
        f"{LOUDNORM_FILTER}={_loudnorm_targets(loudness)}"
        f":measured_I={measurement.input_i}"
        f":measured_TP={measurement.input_tp}"
        f":measured_LRA={measurement.input_lra}"
        f":measured_thresh={measurement.input_thresh}"
        f":offset={measurement.target_offset}"
        ":linear=true"
        ":print_format=summary,"
        f"{peak_limiter_filter(loudness)}"
    )


def build_loudnorm_measure_command(spec: AudioRenderSpec) -> list[str]:
    loudness = spec.loudness
    if loudness is None:
        raise InvalidExecutionPlanError("Audio normalization requires loudness targets.")
    return [
        spec.executable,
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-loglevel",
        "info",
        "-i",
        str(spec.input_path),
        "-map",
        f"0:{spec.audio_stream_index}",
        "-af",
        _join_filters(channel_layout_filter(spec), loudnorm_measure_filter(loudness)),
        "-f",
        "null",
        "-",
    ]


def _audio_codec_arguments(spec: AudioRenderSpec) -> list[str]:
    if spec.audio_action == "copy":
        return ["-c:a", "copy"]
    codec = spec.audio_codec
    bitrate = spec.audio_bitrate
    if codec is None or bitrate is None:
        raise InvalidExecutionPlanError("Audio render settings are incomplete.")
    if _SAFE_CODEC.fullmatch(codec) is None:
        raise InvalidExecutionPlanError(f"Invalid audio codec name: {codec!r}")
    if _SAFE_BITRATE.fullmatch(bitrate) is None:
        raise InvalidExecutionPlanError(f"Invalid audio bitrate: {bitrate!r}")
    arguments = ["-c:a", codec, "-b:a", bitrate]
    if spec.audio_channels is not None:
        arguments.extend(["-ac:a:0", str(spec.audio_channels)])
    return arguments


def build_audio_render_command(
    spec: AudioRenderSpec,
    output_path: str,
    *,
    measurement: LoudnormMeasurement | None = None,
) -> list[str]:
    """Build the single render pass that writes ``output_path``.

    ``measurement`` is required for two-pass normalization and ignored for
    single-pass normalization, transcoding, and stream copy.
    """

    command = [
        spec.executable,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "info",
        "-n",
        "-i",
        str(spec.input_path),
    ]
    if spec.video_stream_index is not None:
        command.extend(["-map", f"0:{spec.video_stream_index}"])
    command.extend(["-map", f"0:{spec.audio_stream_index}"])
    for stream_index in spec.subtitle_stream_indexes:
        command.extend(["-map", f"0:{stream_index}"])
    command.extend(["-map_metadata", "0", "-map_chapters", "0"])
    if spec.video_stream_index is not None:
        command.extend(["-c:v", "copy"])

    audio_arguments = _audio_codec_arguments(spec)
    if spec.audio_action == "normalize":
        loudness = spec.loudness
        if loudness is None:
            raise InvalidExecutionPlanError("Audio normalization requires loudness targets.")
        if spec.normalize_mode == "two-pass":
            if measurement is None:
                raise InvalidExecutionPlanError(
                    "Two-pass audio normalization requires loudness measurements."
                )
            audio_filter = loudnorm_apply_filter(loudness, measurement)
        else:
            audio_filter = (
                f"{LOUDNORM_FILTER}={_loudnorm_targets(loudness)},"
                f"{peak_limiter_filter(loudness)}"
            )
        command.extend(["-af", _join_filters(channel_layout_filter(spec), audio_filter)])
    elif spec.audio_action == "transcode":
        layout_filter = channel_layout_filter(spec)
        if layout_filter is not None:
            command.extend(["-af", layout_filter])
    command.extend(audio_arguments)
    if spec.subtitle_stream_indexes:
        command.extend(["-c:s", "copy"])
    command.extend(
        [
            "-progress",
            "pipe:1",
            "-nostats",
            "-f",
            "matroska" if spec.container == "mkv" else "mp4",
            output_path,
        ]
    )
    return command


def parse_loudnorm_measurement(stderr_text: str) -> LoudnormMeasurement:
    """Extract the loudnorm JSON block FFmpeg writes to stderr."""

    start = stderr_text.rfind("{")
    while start != -1:
        candidate = stderr_text[start:]
        end = candidate.find("}")
        if end != -1:
            raw = candidate[: end + 1]
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, dict) and "input_i" in payload:
                return _measurement_from_payload(cast(dict[str, object], payload))
        start = stderr_text.rfind("{", 0, start)
    raise InvalidExecutionPlanError("Loudness measurement output was not found.")


def _measurement_from_payload(payload: dict[str, object]) -> LoudnormMeasurement:
    missing = [field for field in _MEASUREMENT_FIELDS if field not in payload]
    if missing:
        raise InvalidExecutionPlanError(
            f"Loudness measurement is missing fields: {', '.join(missing)}"
        )

    def required_text(field: str) -> str:
        value = payload[field]
        text = str(value).strip()
        if not text:
            raise InvalidExecutionPlanError(f"Loudness measurement field is empty: {field}")
        if field in _NUMERIC_MEASUREMENT_FIELDS:
            try:
                float(text)
            except ValueError as exc:
                raise InvalidExecutionPlanError(
                    f"Loudness measurement field is not numeric: {field}={text}"
                ) from exc
            if field.startswith("input_") and text.lower() in {"-inf", "inf", "nan"}:
                raise InvalidExecutionPlanError(
                    "Audio stream is silent; loudness normalization has no target."
                )
        return text

    return LoudnormMeasurement(
        input_i=required_text("input_i"),
        input_tp=required_text("input_tp"),
        input_lra=required_text("input_lra"),
        input_thresh=required_text("input_thresh"),
        target_offset=required_text("target_offset"),
    )
