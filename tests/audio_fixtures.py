"""Shared fixtures for the audio-only backend tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from avarch.adapters.filesystem.scanner import create_file_snapshot
from avarch.adapters.probe import build_probe_hash, normalize_probe
from avarch.adapters.sqlite.models import MediaFile, MediaFileStatus, ProbeResult
from avarch.application.planning import PlanningContext
from avarch.profiles.models import ProfileDocument
from avarch.profiles.registry import ProfileOrigin, ResolvedProfile
from avarch.serialization import canonical_json
from tests.probe_fixtures import representative_probe_payload


def audio_profile_document_data(
    *,
    name: str = "audio_normalize",
    codec: str = "libopus",
    bitrate: str | None = "160k",
    channels: int | None = None,
    languages: list[str] | None = None,
    normalize: bool = True,
    container: str = "mkv",
    **audio_overrides: Any,
) -> dict[str, Any]:
    audio: dict[str, Any] = {
        "codec": codec,
        "normalize": normalize,
        "languages": ["eng"] if languages is None else languages,
    }
    if bitrate is not None:
        audio["bitrate"] = bitrate
    if channels is not None:
        audio["channels"] = channels
    audio.update(audio_overrides)
    return {
        "schema_version": 1,
        "name": name,
        "backend": "audio",
        "container": container,
        "audio": audio,
    }


def resolved_audio_profile(
    *,
    name: str = "audio_normalize",
    **audio_options: Any,
) -> ResolvedProfile:
    document = ProfileDocument.model_validate(
        audio_profile_document_data(name=name, **audio_options)
    )
    return ResolvedProfile(
        name=document.name,
        document=document,
        profile=document.encoding_profile(),
        origin=ProfileOrigin.BUILTIN,
        source="test",
    )


def probe_without_video_stream(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    source = payload or representative_probe_payload()
    streams = [
        stream
        for stream in cast(list[dict[str, Any]], source["streams"])
        if stream.get("codec_type") != "video"
    ]
    return {**source, "streams": streams}


def planning_context_from_media(
    tmp_path: Path,
    media_path: Path,
    *,
    profile: ResolvedProfile | None = None,
) -> PlanningContext:
    from avarch.adapters.probe import run_ffprobe

    return planning_context(
        tmp_path,
        profile=profile,
        probe_payload=run_ffprobe(media_path),
        media_path=media_path,
    )


def planning_context(
    tmp_path: Path,
    *,
    profile: ResolvedProfile | None = None,
    probe_payload: dict[str, Any] | None = None,
    file_name: str = "clip.mkv",
    media_path: Path | None = None,
) -> PlanningContext:
    path = media_path or (tmp_path / file_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(b"media")
    snapshot = create_file_snapshot(path)
    normalized = normalize_probe(probe_payload or representative_probe_payload())
    probe_hash = build_probe_hash(normalized)
    now = datetime(2026, 12, 4, tzinfo=UTC)
    media_file = MediaFile(
        id=1,
        path=str(path.resolve()),
        size_bytes=snapshot.size_bytes,
        mtime_ns=snapshot.mtime_ns,
        device_id=snapshot.device_id,
        inode=snapshot.inode,
        fs_fingerprint=snapshot.fs_fingerprint,
        discovered_at=now,
        last_seen_at=now,
        status=MediaFileStatus.PRESENT,
        latest_probe_id=1,
    )
    probe_result = ProbeResult(
        id=1,
        media_file_id=1,
        ffprobe_json="{}",
        normalized_json=canonical_json(normalized),
        probe_hash=probe_hash,
        source_fs_fingerprint=snapshot.fs_fingerprint,
        created_at=now,
    )
    resolved = profile or resolved_audio_profile()
    return PlanningContext(
        media_file=media_file,
        probe_result=probe_result,
        normalized_probe=normalized,
        profile_name=resolved.name,
        profile=resolved.profile,
    )
