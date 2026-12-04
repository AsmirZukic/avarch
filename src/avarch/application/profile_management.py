from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from avarch.config import AppConfig
from avarch.profiles.models import ProfileDocument
from avarch.profiles.registry import (
    ProfileOrigin,
    ProfileRegistry,
    ProfileRegistryError,
    ResolvedProfile,
    UnknownProfileError,
)


class ProfileManagementError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ProfileListItem:
    name: str
    origin: str
    source: str


@dataclass(frozen=True, slots=True)
class ProfileCopyResult:
    destination: Path


def list_available_profiles(config: AppConfig) -> list[ProfileListItem]:
    try:
        profiles = ProfileRegistry.from_config(config).list_profiles()
    except ProfileRegistryError as exc:
        raise ProfileManagementError(str(exc)) from exc
    return [
        ProfileListItem(name=profile.name, origin=profile.origin.value, source=profile.source)
        for profile in profiles
    ]


def copy_builtin_profile(
    config: AppConfig,
    *,
    source_name: str,
    name: str,
) -> ProfileCopyResult:
    try:
        registry = ProfileRegistry.from_config(config)
        source = registry.get(source_name)
    except (ProfileRegistryError, UnknownProfileError) as exc:
        raise ProfileManagementError(str(exc)) from exc

    if source.origin != ProfileOrigin.BUILTIN:
        raise ProfileManagementError(f"Can only copy built-in profiles: {source_name}")
    if name in {profile.name for profile in registry.list_profiles()}:
        raise ProfileManagementError(f"Profile name is already in use or reserved: {name}")

    destination_dir = _primary_profile_search_path(config)
    if destination_dir is None:
        raise ProfileManagementError("No profile search path is configured.")
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / f"{name}.toml"
    if destination.exists():
        raise ProfileManagementError(f"Profile already exists: {destination}")

    document = source.document.model_copy(update={"name": name})
    destination.write_text(render_profile_document(document), encoding="utf-8")
    return ProfileCopyResult(destination=destination)


def profile_registry(config: AppConfig) -> ProfileRegistry:
    try:
        return ProfileRegistry.from_config(config)
    except ProfileRegistryError as exc:
        raise ProfileManagementError(str(exc)) from exc


def resolve_profile(config: AppConfig, name: str) -> ResolvedProfile:
    try:
        return profile_registry(config).get(name)
    except UnknownProfileError as exc:
        raise ProfileManagementError(str(exc)) from exc


def render_profile_document(document: ProfileDocument) -> str:
    lines: list[str] = [
        f"schema_version = {document.schema_version}",
        f"name = {_toml_escape(document.name)}",
    ]
    if document.description is not None:
        lines.append(f"description = {_toml_escape(document.description)}")
    lines.extend(
        [
            f"tags = {_toml_string_list(document.tags)}",
            f"known_limitations = {_toml_string_list(document.known_limitations)}",
            "",
            f"backend = {_toml_escape(document.backend)}",
            f"container = {_toml_escape(document.container)}",
            "",
        ]
    )
    if document.backend == "audio":
        _append_audio_sections(lines, document)
        return "\n".join(lines)

    video = document.video
    if video is None:
        raise ProfileManagementError("Video profiles require [video] settings.")
    lines.extend(
        [
            "[match]",
            f"video_codec_not = {_toml_string_list(document.match.video_codec_not)}",
            "",
            "[video]",
            f"max_width = {video.max_width}",
            f"hdr_to_sdr = {_toml_bool(video.hdr_to_sdr)}",
            f"source = {_toml_escape(video.source)}",
            "",
        ]
    )
    if document.backend == "av1an":
        av1an = document.av1an
        lines.extend(
            [
                "[av1an]",
                f"encoder = {_toml_escape(av1an.encoder)}",
                f"workers = {_toml_scalar(av1an.workers)}",
                f"video_args = {_toml_escape(av1an.video_args)}",
                "",
            ]
        )
    else:
        nvenc = document.nvenc
        lines.extend(
            [
                "[nvenc]",
                f"encoder = {_toml_escape(nvenc.encoder)}",
                f"preset = {_toml_escape(nvenc.preset)}",
                f"tune = {_toml_escape(nvenc.tune)}",
                f"cq = {nvenc.cq:g}",
                f"multipass = {_toml_escape(nvenc.multipass)}",
                f"lookahead = {nvenc.lookahead}",
                f"spatial_aq = {_toml_bool(nvenc.spatial_aq)}",
                f"temporal_aq = {_toml_bool(nvenc.temporal_aq)}",
                f"aq_strength = {nvenc.aq_strength}",
                f"gpu = {nvenc.gpu}",
                f"pixel_format = {_toml_escape(nvenc.pixel_format)}",
                f"tone_mapping_processor = {_toml_escape(nvenc.tone_mapping_processor)}",
                f"tone_mapping_algorithm = {_toml_escape(nvenc.tone_mapping_algorithm)}",
                f"tone_mapping_peak = {nvenc.tone_mapping_peak:g}",
                f"tone_mapping_param = {nvenc.tone_mapping_param:g}",
                f"tone_mapping_desaturation = {nvenc.tone_mapping_desaturation:g}",
                f"tone_mapping_scene_threshold = {nvenc.tone_mapping_scene_threshold:g}",
                "",
            ]
        )
    lines.extend(
        [
            "[audio]",
            f"codec = {_toml_escape(document.audio.codec)}",
            f"bitrate = {_toml_escape(_required_text(document.audio.bitrate, 'audio bitrate'))}",
            f"channels = {document.audio.channels}",
            f"languages = {_toml_string_list(document.audio.languages)}",
            "",
        ]
    )
    _append_common_sections(lines, document)
    _append_vapoursynth_section(lines, document)
    return "\n".join(lines)


def _append_audio_sections(lines: list[str], document: ProfileDocument) -> None:
    audio = document.audio
    lines.extend(
        [
            "[audio]",
            f"codec = {_toml_escape(audio.codec)}",
        ]
    )
    if audio.bitrate is not None:
        lines.append(f"bitrate = {_toml_escape(audio.bitrate)}")
    if audio.channels is not None:
        lines.append(f"channels = {audio.channels}")
    lines.extend(
        [
            f"languages = {_toml_string_list(audio.languages)}",
            f"normalize = {_toml_bool(audio.normalize)}",
            "",
        ]
    )
    if audio.normalize:
        lines.extend(
            [
                "[audio.loudness]",
                f"i = {audio.loudness.i:g}",
                f"tp = {audio.loudness.tp:g}",
                f"lra = {audio.loudness.lra:g}",
                f"mode = {_toml_escape(audio.loudness.mode)}",
                "",
            ]
        )
    _append_common_sections(lines, document)


def _append_common_sections(lines: list[str], document: ProfileDocument) -> None:
    lines.extend(
        [
            "[subtitles]",
            f"languages = {_toml_string_list(document.subtitles.languages)}",
            f"keep_forced = {_toml_bool(document.subtitles.keep_forced)}",
            "",
            "[validation]",
            f"duration_tolerance_seconds = {document.validation.duration_tolerance_seconds:g}",
            f"minimum_output_bytes = {document.validation.minimum_output_bytes}",
            f"minimum_output_source_ratio = {document.validation.minimum_output_source_ratio:g}",
            f"decode_sample = {_toml_bool(document.validation.decode_sample)}",
            f"decode_sample_seconds = {document.validation.decode_sample_seconds:g}",
        ]
    )
    if document.validation.minimum_size_reduction_percent is not None:
        lines.append(
            "minimum_size_reduction_percent = "
            f"{document.validation.minimum_size_reduction_percent:g}"
        )
    lines.extend(
        [
            "",
            "[promotion]",
            f"require_smaller = {_toml_bool(document.promotion.require_smaller)}",
        ]
    )
    if document.promotion.minimum_savings_percent is not None:
        lines.append(
            f"minimum_savings_percent = {document.promotion.minimum_savings_percent:g}"
        )
    lines.extend(
        [
            f"delete_rejected_output = {_toml_bool(document.promotion.delete_rejected_output)}",
            "",
        ]
    )


def _append_vapoursynth_section(lines: list[str], document: ProfileDocument) -> None:
    lines.extend(
        [
            "[vapoursynth]",
            f"mode = {_toml_escape(document.vapoursynth.mode)}",
        ]
    )
    if document.vapoursynth.template is not None:
        lines.append(f"template = {_toml_escape(str(document.vapoursynth.template))}")
    if document.vapoursynth.script is not None:
        lines.append(f"script = {_toml_escape(str(document.vapoursynth.script))}")
    lines.append(f"entrypoint = {_toml_escape(document.vapoursynth.entrypoint)}")
    lines.append("")


def _required_text(value: str | None, label: str) -> str:
    if value is None:
        raise ProfileManagementError(f"Profile is missing {label}.")
    return value


def _primary_profile_search_path(config: AppConfig) -> Path | None:
    if not config.profile_registry.search_paths:
        return None
    return config.profile_registry.search_paths[0]


def _toml_string_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_escape(value) for value in values) + "]"


def _toml_escape(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _toml_scalar(value: int | str) -> str:
    if isinstance(value, int):
        return str(value)
    return _toml_escape(value)
