"""Decoded audio coverage summaries independent of codecs and packet sizes."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class AudioCoverage:
    first_timestamp: float
    end_timestamp: float
    decoded_seconds: float
    frames: int


def audio_coverage_matches(
    source: AudioCoverage,
    output: AudioCoverage,
    *,
    source_video_start: float,
    output_video_start: float,
    tolerance: float = 0.1,
    tail_padding_tolerance: float = 0.5,
) -> bool:
    """Compare decoded audio coverage before replacing a source.

    Lossy encoders pad the final frame, so the output may end later than the
    source. Truncation is still rejected: the output must never end earlier than
    the source beyond ``tolerance``, and tail padding beyond
    ``tail_padding_tolerance`` is suspicious enough to fail.
    """

    values = (
        source.first_timestamp,
        source.end_timestamp,
        source.decoded_seconds,
        output.first_timestamp,
        output.end_timestamp,
        output.decoded_seconds,
    )
    if source.frames <= 0 or output.frames <= 0 or not all(map(math.isfinite, values)):
        return False

    source_start = source.first_timestamp - source_video_start
    output_start = output.first_timestamp - output_video_start
    source_end = source.end_timestamp - source_video_start
    output_end = output.end_timestamp - output_video_start
    return (
        abs(source_start - output_start) <= tolerance
        and source_end - tolerance <= output_end <= source_end + tail_padding_tolerance
        and source.decoded_seconds - tolerance
        <= output.decoded_seconds
        <= source.decoded_seconds + tail_padding_tolerance
    )
