from __future__ import annotations

from avarch.domain.media_coverage import AudioCoverage, audio_coverage_matches


def _coverage(
    *,
    first: float = 0.0,
    end: float = 100.0,
    decoded: float = 100.0,
    frames: int = 100,
) -> AudioCoverage:
    return AudioCoverage(
        first_timestamp=first,
        end_timestamp=end,
        decoded_seconds=decoded,
        frames=frames,
    )


def _matches(source: AudioCoverage, output: AudioCoverage) -> bool:
    return audio_coverage_matches(
        source,
        output,
        source_video_start=0.0,
        output_video_start=0.0,
    )


def test_identical_coverage_matches() -> None:
    assert _matches(_coverage(), _coverage())


def test_encoder_tail_padding_still_matches() -> None:
    # A real Opus re-encode ended 104 ms later than its AAC source.
    assert _matches(
        _coverage(end=1347.115, decoded=1347.11),
        _coverage(end=1347.219, decoded=1347.14, frames=67357),
    )


def test_excessive_tail_padding_is_rejected() -> None:
    assert not _matches(_coverage(), _coverage(end=100.7, decoded=100.7))


def test_truncated_output_is_rejected() -> None:
    assert not _matches(_coverage(), _coverage(end=99.0, decoded=99.0))


def test_late_audio_start_is_rejected() -> None:
    assert not _matches(_coverage(), _coverage(first=1.0, end=101.0))


def test_output_without_audio_frames_is_rejected() -> None:
    assert not _matches(_coverage(), _coverage(frames=0))
