from __future__ import annotations

import hashlib
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from avarch.application.resources import auto_av1an_worker_count
from avarch.application.vapoursynth_identity import (
    GENERATOR_VERSION,
    ResolvedVapourSynthFilter,
    ResolvedVapourSynthTemplate,
    build_vapoursynth_identity_hash,
    resolve_vapoursynth_filter,
)
from avarch.contracts import (
    EXECUTION_IDENTITY_HASH_CONTRACT,
    PLAN_HASH_CONTRACT,
    PROFILE_HASH_CONTRACT,
    PROMOTION_POLICY_HASH_CONTRACT,
    TRANSCODE_PLAN_SCHEMA_VERSION,
    VALIDATION_POLICY_HASH_CONTRACT,
    WORK_KEY_CONTRACT,
)
from avarch.domain.planning import (
    TargetDimensionError,
    TargetDimensions,
)
from avarch.domain.planning import (
    calculate_target_dimensions as calculate_domain_target_dimensions,
)
from avarch.domain.profiles import (
    ProfileMatchFacts,
    ProfileMatchPolicy,
    ProfileMatchResult,
    evaluate_profile_match,
)
from avarch.models.plan import (
    AUDIO_RENDER_CONTRACT_VERSION,
    AV1AN_COMMAND_CONTRACT_VERSION,
    FFMPEG_MUX_CONTRACT_VERSION,
    NVENC_COMMAND_CONTRACT_VERSION,
    AudioLoudnessTargets,
    AudioPlan,
    AudioRenderSpec,
    Av1anCommandSpec,
    ExecutionIdentity,
    ExecutionRuntimePaths,
    FfmpegMuxSpec,
    NvencCommandSpec,
    NvencToneMappingSpec,
    PlanArtifactPaths,
    SubtitlePlan,
    SubtitleStreamPlan,
    TranscodePlan,
    VapourSynthMode,
    VapourSynthPlan,
    VideoPlan,
)
from avarch.models.probe import NormalizedProbe, SubtitleStream, VideoStream
from avarch.models.promotion import PromotionPolicy
from avarch.models.validation import (
    DecodeSamplePolicy,
    ExpectedSubtitlePolicy,
    ValidationPolicy,
)
from avarch.profiles.models import EncodingProfile, ProfileVideoSettings
from avarch.serialization import canonical_json


class PlanningError(RuntimeError):
    pass


class ProfileNotApplicableError(PlanningError):
    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = tuple(reasons)
        reason_text = ", ".join(self.reasons)
        super().__init__(f"Profile does not apply to this file: {reason_text}")


@dataclass(frozen=True, slots=True)
class PlanningRuntimeIdentity:
    manifest_hash: str
    avarch_image_digest: str
    python_version: str
    python_abi: str
    platform: str
    vapoursynth_version: str
    environment_id: str


@dataclass(frozen=True, slots=True)
class PlanningContext:
    media_file: PlanningMediaFile
    probe_result: PlanningProbeResult
    normalized_probe: NormalizedProbe
    profile_name: str
    profile: EncodingProfile
    relative_path_root: Path | None = None


class PlanningMediaFile(Protocol):
    id: int | None
    path: str
    size_bytes: int
    fs_fingerprint: str


class PlanningProbeResult(Protocol):
    id: int | None
    probe_hash: str


class PlanningProfile(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def profile(self) -> EncodingProfile: ...


@dataclass(frozen=True, slots=True)
class PlanningInputFile:
    id: int | None
    path: str
    size_bytes: int
    fs_fingerprint: str
    probe_state: str


@dataclass(frozen=True, slots=True)
class PlanningInputSelection:
    selected: tuple[PlanningInputFile, ...]
    missing: tuple[Path, ...]


class PlanningStore(Protocol):
    def select_inputs(
        self,
        *,
        file_selectors: Sequence[Path],
        workspace_root: Path,
        resolve_path: Callable[[Path], Path],
    ) -> PlanningInputSelection: ...

    def eligible_inputs(self) -> list[PlanningInputFile]: ...

    def load_context(
        self,
        *,
        input_path: Path,
        resolved_profile: PlanningProfile,
    ) -> PlanningContext: ...

    def equivalent_current_plan_exists(
        self,
        *,
        media_file_id: int | None,
        probe_hash: str,
        source_fs_fingerprint: str,
        profile_hash: str,
        execution_identity_hash: str,
    ) -> bool: ...

    def persist_plan(self, *, plan: TranscodePlan, now: datetime) -> None: ...


SUPPORTED_AV1AN_VERSION_FAMILY = "0.5.x"
ACCEPTED_CONTAINER_NAMES = {
    "mkv": ["matroska,webm"],
    "mp4": ["mov,mp4,m4a,3gp,3g2,mj2"],
}
EXPECTED_AUDIO_CODEC_NAMES = {
    "libopus": "opus",
    "aac": "aac",
}
AUTO_AUDIO_CODECS = {
    "mkv": "libopus",
    "mp4": "aac",
}
STEREO_AUDIO_BITRATE_KBPS = {
    "libopus": 160,
    "aac": 192,
}
MULTICHANNEL_AUDIO_BITRATE_KBPS = {
    "libopus": 256,
    "aac": 320,
}
AUTO_AUDIO_BITRATE_CEILING_KBPS = 512
HDR_TRANSFER_VALUES = frozenset({"smpte2084", "arib-std-b67"})

SVT_AV1_SDR_COLOR_ARGUMENTS = (
    ("--color-primaries", "1"),
    ("--transfer-characteristics", "1"),
    ("--matrix-coefficients", "1"),
    ("--color-range", "0"),
    ("--chroma-sample-position", "1"),
)


def parse_encoder_args(value: str) -> list[str]:
    return shlex.split(value)


def add_sdr_color_encoder_args(arguments: list[str]) -> list[str]:
    result = list(arguments)
    for option, value in SVT_AV1_SDR_COLOR_ARGUMENTS:
        if _encoder_option_present(result, option):
            continue
        result.extend([option, value])
    return result


def _encoder_option_present(arguments: list[str], option: str) -> bool:
    prefix = f"{option}="
    return any(argument == option or argument.startswith(prefix) for argument in arguments)


def build_profile_hash(
    profile: EncodingProfile,
    *,
    template_hash: str | None = None,
    script_hash: str | None = None,
    available_cpu_count: int | None = None,
    available_memory_bytes: int | None = None,
) -> str:
    effective_profile = resolve_profile_runtime_defaults(
        profile,
        available_cpu_count=available_cpu_count,
        available_memory_bytes=available_memory_bytes,
    )
    profile_payload = effective_profile.model_dump(mode="json")
    if effective_profile.backend == "av1an":
        profile_payload.pop("nvenc", None)
    elif effective_profile.backend == "audio":
        profile_payload.pop("av1an", None)
        profile_payload.pop("nvenc", None)
    if isinstance(profile_payload.get("vapoursynth"), dict):
        profile_payload["vapoursynth"].pop("script", None)
        profile_payload["vapoursynth"].pop("template", None)
    profile_payload["vapoursynth_template_hash"] = template_hash
    profile_payload["vapoursynth_script_hash"] = script_hash
    payload = f"{PROFILE_HASH_CONTRACT}\0".encode() + canonical_json(profile_payload).encode(
        "utf-8"
    )
    return hashlib.blake2b(payload, digest_size=32).hexdigest()


def build_work_key(
    *,
    input_path: Path,
    source_fs_fingerprint: str,
    probe_hash: str,
    profile_hash: str,
    preprocessing_identity_hash: str,
    execution_identity_hash: str,
    promotion_policy_hash: str,
) -> str:
    payload_json = canonical_json(
        {
            "input_path": str(input_path.resolve()),
            "source_fs_fingerprint": source_fs_fingerprint,
            "probe_hash": probe_hash,
            "profile_hash": profile_hash,
            "preprocessing_identity_hash": preprocessing_identity_hash,
            "execution_identity_hash": execution_identity_hash,
            "promotion_policy_hash": promotion_policy_hash,
        }
    )
    payload = f"{WORK_KEY_CONTRACT}\0".encode() + payload_json.encode("utf-8")
    return hashlib.blake2b(payload, digest_size=20).hexdigest()


def select_planning_inputs(
    store: PlanningStore,
    *,
    file_selectors: Sequence[Path],
    workspace_root: Path,
    resolve_path: Callable[[Path], Path],
) -> PlanningInputSelection:
    return store.select_inputs(
        file_selectors=file_selectors,
        workspace_root=workspace_root,
        resolve_path=resolve_path,
    )


def eligible_planning_inputs(store: PlanningStore) -> list[PlanningInputFile]:
    return store.eligible_inputs()


def load_stored_planning_context(
    store: PlanningStore,
    *,
    input_path: Path,
    resolved_profile: PlanningProfile,
) -> PlanningContext:
    return store.load_context(input_path=input_path, resolved_profile=resolved_profile)


def equivalent_plan_exists(
    store: PlanningStore,
    *,
    media_file_id: int | None,
    probe_hash: str,
    source_fs_fingerprint: str,
    profile_hash: str,
    execution_identity_hash: str,
) -> bool:
    return store.equivalent_current_plan_exists(
        media_file_id=media_file_id,
        probe_hash=probe_hash,
        source_fs_fingerprint=source_fs_fingerprint,
        profile_hash=profile_hash,
        execution_identity_hash=execution_identity_hash,
    )


def save_plan(store: PlanningStore, *, plan: TranscodePlan, now: datetime) -> None:
    store.persist_plan(plan=plan, now=now)


def build_execution_identity(
    backend: str = "av1an",
) -> ExecutionIdentity:
    if backend == "av1an":
        identity = ExecutionIdentity(
            av1an_contract_version=AV1AN_COMMAND_CONTRACT_VERSION,
            ffmpeg_mux_contract_version=FFMPEG_MUX_CONTRACT_VERSION,
            av1an_version_family=SUPPORTED_AV1AN_VERSION_FAMILY,
            video_container="mkv",
            final_container="mkv",
            identity_hash="",
        )
    elif backend == "ffmpeg_nvenc":
        identity = ExecutionIdentity(
            backend="ffmpeg_nvenc",
            nvenc_contract_version=NVENC_COMMAND_CONTRACT_VERSION,
            ffmpeg_mux_contract_version=FFMPEG_MUX_CONTRACT_VERSION,
            video_container="mkv",
            final_container="mkv",
            identity_hash="",
        )
    elif backend == "audio":
        identity = ExecutionIdentity(
            backend="audio",
            audio_render_contract_version=AUDIO_RENDER_CONTRACT_VERSION,
            ffmpeg_mux_contract_version=FFMPEG_MUX_CONTRACT_VERSION,
            video_container="mkv",
            identity_hash="",
        )
    else:
        raise PlanningError(f"Unsupported encoding backend: {backend}")
    return identity.model_copy(update={"identity_hash": build_execution_identity_hash(identity)})


def build_execution_identity_hash(identity: ExecutionIdentity) -> str:
    payload = identity.model_dump(mode="json")
    payload.pop("identity_hash", None)
    command_policy: dict[str, Any]
    if identity.backend == "audio":
        command_policy = {
            "pipeline": "single-ffmpeg-remux",
            "copy_video": True,
            "normalization": "loudnorm",
            "overwrite_policy": "never-overwrite",
            "atomic_final_placement": True,
        }
    elif identity.backend == "ffmpeg_nvenc":
        command_policy = {
            "pipeline": "vspipe-y4m-to-ffmpeg-stdin",
            "pixel_format": "p010le",
            "color_description": "bt709-tv",
            "overwrite_policy": "never-overwrite",
            "software_fallback": False,
        }
    else:
        command_policy = {
            "av1an_no_defaults": True,
            "av1an_concat_method": "ffmpeg",
            "av1an_pixel_format": "yuv420p10le",
            "av1an_cache_mode": "temp",
            "av1an_svt_av1_sdr_color_description": {
                "color_primaries": "bt709",
                "transfer_characteristics": "bt709",
                "matrix_coefficients": "bt709",
                "color_range": "studio",
                "chroma_sample_position": "left",
            },
            "av1an_overwrite_policy": "never-overwrite",
            "av1an_temporary_state_retention": "keep",
        }
    if identity.backend != "audio":
        command_policy["ffmpeg_mux_policy"] = {
            "copy_video": True,
            "copy_selected_subtitles": True,
            "copy_chapters": True,
            "copy_global_metadata": True,
            "overwrite_policy": "never",
            "atomic_final_placement": True,
        }
    payload["command_policy"] = command_policy
    data = f"{EXECUTION_IDENTITY_HASH_CONTRACT}\0".encode() + canonical_json(payload).encode(
        "utf-8"
    )
    return hashlib.blake2b(data, digest_size=32).hexdigest()


def build_plan_hash_payload(plan: TranscodePlan) -> dict[str, Any]:
    payload_data = plan.model_dump(mode="json")
    payload_data.pop("plan_hash", None)
    return payload_data


def build_plan_hash(plan: TranscodePlan) -> str:
    payload = f"{PLAN_HASH_CONTRACT}\0".encode() + canonical_json(
        build_plan_hash_payload(plan)
    ).encode("utf-8")
    return hashlib.blake2b(payload, digest_size=32).hexdigest()


def finalize_plan_hash(plan: TranscodePlan) -> TranscodePlan:
    return plan.model_copy(update={"plan_hash": build_plan_hash(plan)})


def build_validation_policy_hash(policy: ValidationPolicy) -> str:
    payload_data = policy.model_dump(mode="json")
    payload_data.pop("policy_hash", None)
    payload = f"{VALIDATION_POLICY_HASH_CONTRACT}\0".encode() + canonical_json(payload_data).encode(
        "utf-8"
    )
    return hashlib.blake2b(payload, digest_size=32).hexdigest()


def finalize_validation_policy(policy: ValidationPolicy) -> ValidationPolicy:
    return policy.model_copy(update={"policy_hash": build_validation_policy_hash(policy)})


def build_promotion_policy_hash(policy: PromotionPolicy) -> str:
    payload_data = policy.model_dump(mode="json")
    payload_data.pop("policy_hash", None)
    payload = f"{PROMOTION_POLICY_HASH_CONTRACT}\0".encode() + canonical_json(payload_data).encode(
        "utf-8"
    )
    return hashlib.blake2b(payload, digest_size=32).hexdigest()


def finalize_promotion_policy(policy: PromotionPolicy) -> PromotionPolicy:
    return policy.model_copy(update={"policy_hash": build_promotion_policy_hash(policy)})


def _absolute_stored_media_path(value: str, *, relative_path_root: Path | None = None) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    if relative_path_root is None:
        return path.resolve()
    return (relative_path_root / path).resolve()


def match_profile(
    profile: EncodingProfile,
    probe: NormalizedProbe,
) -> ProfileMatchResult:
    if profile.backend == "audio":
        if not probe.audio_streams:
            return ProfileMatchResult(False, ("no audio stream",))
        return ProfileMatchResult(True, ())

    if not probe.video_streams:
        primary_video_codec = None
    else:
        primary_video = min(probe.video_streams, key=lambda stream: stream.index)
        primary_video_codec = primary_video.codec

    return evaluate_profile_match(
        ProfileMatchFacts(
            has_video_stream=bool(probe.video_streams),
            primary_video_codec=primary_video_codec,
        ),
        ProfileMatchPolicy(excluded_video_codecs=frozenset(profile.match.video_codec_not)),
    )


def _required_video_settings(profile: EncodingProfile) -> ProfileVideoSettings:
    settings = profile.video
    if settings is None:
        raise PlanningError(f"Profile backend {profile.backend} requires [video] settings.")
    return settings


def select_video(
    probe: NormalizedProbe,
    profile: EncodingProfile,
) -> VideoPlan:
    video_settings = _required_video_settings(profile)
    if not probe.video_streams:
        raise PlanningError("The canonical probe contains no video stream.")

    stream = _primary_video(probe.video_streams)
    if stream.codec is None:
        raise PlanningError("Primary video codec is missing.")
    if stream.width is None or stream.height is None:
        raise PlanningError("Primary video dimensions are missing.")

    dimensions = calculate_target_dimensions(
        source_width=stream.width,
        source_height=stream.height,
        max_width=video_settings.max_width,
    )

    return VideoPlan(
        source_stream_index=stream.index,
        source_codec=stream.codec,
        source_width=stream.width,
        source_height=stream.height,
        source_bit_depth=stream.bit_depth,
        source_pix_fmt=stream.pix_fmt,
        source_color_transfer=stream.color_transfer,
        source_color_primaries=stream.color_primaries,
        source_color_space=stream.color_space,
        source_hdr_metadata_present=stream.hdr_metadata_present,
        max_width=video_settings.max_width,
        target_width=dimensions.width,
        target_height=dimensions.height,
        resize_required=dimensions.resize_required,
        hdr_to_sdr=video_settings.hdr_to_sdr,
        source=video_settings.source,
    )


def calculate_target_dimensions(
    *,
    source_width: int,
    source_height: int,
    max_width: int,
) -> TargetDimensions:
    try:
        return calculate_domain_target_dimensions(
            source_width=source_width,
            source_height=source_height,
            max_width=max_width,
        )
    except TargetDimensionError as exc:
        raise PlanningError(str(exc)) from exc


def select_audio(
    probe: NormalizedProbe,
    profile: EncodingProfile,
) -> AudioPlan | None:
    if not probe.audio_streams:
        return None

    language_rank = {
        language: index
        for index, language in enumerate(_normalized_languages(profile.audio.languages))
    }
    preferred = [
        stream
        for stream in probe.audio_streams
        if stream.language is not None and _normalize_language(stream.language) in language_rank
    ]
    eligible = preferred or list(probe.audio_streams)

    stream = min(
        eligible,
        key=lambda item: (
            language_rank.get(_normalize_language(item.language or ""), len(language_rank)),
            item.commentary,
            not item.default,
            item.index,
        ),
    )
    return AudioPlan(
        source_stream_index=stream.index,
        source_codec=stream.codec,
        source_language=stream.language,
        source_channels=stream.channels,
        source_bit_rate=stream.bit_rate,
        source_title=stream.title,
        source_commentary=stream.commentary,
        target_codec=profile.audio.codec,
        target_bitrate=profile.audio.bitrate,
        target_channels=profile.audio.channels,
    )


def resolve_audio_output_container(
    profile: EncodingProfile,
    probe: NormalizedProbe,
) -> Literal["mkv", "mp4"]:
    if profile.container == "mkv":
        return "mkv"
    if profile.container == "mp4":
        return "mp4"
    source_container = (probe.container or "").lower()
    if "matroska" in source_container or "webm" in source_container:
        return "mkv"
    if "mp4" in source_container or "mov" in source_container:
        return "mp4"
    return "mkv"


def resolve_audio_targets(
    profile: EncodingProfile,
    audio: AudioPlan,
    container: Literal["mkv", "mp4"],
) -> AudioPlan:
    """Resolve ``codec = "auto"`` and ``bitrate = "auto"`` for one plan.

    Auto bitrate keeps the source bitrate when FFmpeg reports one, capped at a
    sane ceiling, and otherwise falls back to a channel-aware default so
    normalization does not silently reduce audio quality.
    """

    if profile.audio.copies_source:
        return audio.model_copy(update={"target_codec": "copy", "target_bitrate": None})

    codec = (
        AUTO_AUDIO_CODECS[container]
        if profile.audio.derives_codec
        else profile.audio.codec
    )
    bitrate = profile.audio.bitrate
    if profile.audio.derives_bitrate:
        channels = audio.target_channels or audio.source_channels or 2
        tables = (
            MULTICHANNEL_AUDIO_BITRATE_KBPS if channels > 2 else STEREO_AUDIO_BITRATE_KBPS
        )
        default_kbps = tables.get(codec, 192)
        if audio.source_bit_rate is not None:
            source_kbps = round(audio.source_bit_rate / 1000)
            kbps = min(max(source_kbps, default_kbps), AUTO_AUDIO_BITRATE_CEILING_KBPS)
        else:
            kbps = default_kbps
        bitrate = f"{kbps}k"
    return audio.model_copy(update={"target_codec": codec, "target_bitrate": bitrate})


def select_audio_for_copy(
    probe: NormalizedProbe,
    profile: EncodingProfile,
) -> AudioPlan:
    audio = select_audio(probe, profile)
    if audio is None:
        raise PlanningError("Audio profiles require at least one audio stream.")
    if audio.source_codec is None or not audio.source_codec.strip():
        raise PlanningError("Selected audio stream has no codec name.")
    return audio


def select_subtitles(
    probe: NormalizedProbe,
    profile: EncodingProfile,
) -> SubtitlePlan:
    configured_languages = set(_normalized_languages(profile.subtitles.languages))
    streams = [
        _subtitle_plan(stream)
        for stream in sorted(probe.subtitle_streams, key=lambda item: item.index)
        if _subtitle_selected(
            stream,
            configured_languages,
            keep_forced=profile.subtitles.keep_forced,
        )
    ]
    return SubtitlePlan(streams=streams)


def build_validation_policy(
    *,
    probe: NormalizedProbe,
    profile: EncodingProfile,
    video: VideoPlan | None,
    audio: AudioPlan | None,
    subtitles: SubtitlePlan,
    source_size_bytes: int,
    output_container: str,
) -> ValidationPolicy:
    if probe.duration_seconds is None or probe.duration_seconds <= 0:
        raise PlanningError("Source duration is missing or invalid.")
    accepted_containers = ACCEPTED_CONTAINER_NAMES.get(output_container)
    if accepted_containers is None:
        raise PlanningError(
            f"Unsupported output container for validation: {output_container}"
        )

    if profile.backend == "audio":
        source_video = _primary_video(probe.video_streams) if probe.video_streams else None
        expected_video_stream_count = 1 if source_video is not None else 0
        expected_video_codec = source_video.codec if source_video is not None else None
        expected_width = source_video.width if source_video is not None else None
        expected_height = source_video.height if source_video is not None else None
    else:
        if video is None:
            raise PlanningError("Video plans require a video plan for validation.")
        expected_video_stream_count = 1
        expected_video_codec = "av1"
        expected_width = video.target_width
        expected_height = video.target_height

    expected_audio_codec = None
    expected_audio_channels = None
    if audio is not None and profile.backend == "audio" and audio.target_codec == "copy":
        expected_audio_codec = audio.source_codec
        expected_audio_channels = audio.target_channels or audio.source_channels
    elif audio is not None:
        expected_audio_codec = EXPECTED_AUDIO_CODEC_NAMES.get(audio.target_codec)
        if expected_audio_codec is None:
            raise PlanningError(f"Unsupported audio encoder for validation: {audio.target_codec}")
        expected_audio_channels = audio.target_channels or audio.source_channels

    policy = ValidationPolicy(
        policy_hash="",
        accepted_container_names=accepted_containers,
        source_duration_seconds=probe.duration_seconds,
        source_size_bytes=source_size_bytes,
        duration_tolerance_seconds=profile.validation.duration_tolerance_seconds,
        expected_video_stream_count=expected_video_stream_count,
        expected_video_codec=expected_video_codec,
        expected_width=expected_width,
        expected_height=expected_height,
        expected_audio_stream_count=1 if audio is not None else 0,
        expected_audio_codec=expected_audio_codec,
        expected_audio_channels=expected_audio_channels,
        expected_audio_language=audio.source_language if audio is not None else None,
        expected_subtitles=[
            ExpectedSubtitlePolicy(
                output_order=order,
                source_stream_index=stream.source_stream_index,
                codec=stream.codec,
                language=stream.language,
                forced=stream.forced,
            )
            for order, stream in enumerate(subtitles.streams)
        ],
        minimum_output_bytes=profile.validation.minimum_output_bytes,
        minimum_output_source_ratio=profile.validation.minimum_output_source_ratio,
        minimum_size_reduction_percent=profile.validation.minimum_size_reduction_percent,
        decode_sample=DecodeSamplePolicy(
            enabled=profile.validation.decode_sample,
            duration_seconds=profile.validation.decode_sample_seconds,
        ),
    )
    return finalize_validation_policy(policy)


def build_plan(
    context: PlanningContext,
    *,
    data_dir: Path,
    runtime_identity: PlanningRuntimeIdentity | None = None,
    resolved_template: ResolvedVapourSynthTemplate | None = None,
    resolved_filter: ResolvedVapourSynthFilter | None = None,
    generator_version: int = GENERATOR_VERSION,
    available_cpu_count: int | None = None,
    available_memory_bytes: int | None = None,
) -> TranscodePlan:
    profile = resolve_profile_runtime_defaults(
        context.profile,
        available_cpu_count=available_cpu_count,
        available_memory_bytes=available_memory_bytes,
    )
    match = match_profile(profile, context.normalized_probe)
    if not match.matched:
        raise ProfileNotApplicableError(match.reasons)

    media_file_id = context.media_file.id
    if media_file_id is None:
        raise PlanningError("Media file must be persisted before planning.")

    mode: VapourSynthMode = "generated"
    template_hash: str | None = None
    script_hash: str | None = None
    vapoursynth_identity_hash = ""
    if profile.backend == "audio":
        if resolved_template is not None or resolved_filter is not None:
            raise PlanningError("Audio profiles do not use VapourSynth templates or filters.")
    else:
        profile_template = _profile_template_path(profile)
        if profile.vapoursynth.mode == "custom_filter" and resolved_filter is None:
            resolved_filter = resolve_vapoursynth_filter(profile)
        if profile.vapoursynth.mode != "custom_filter" and resolved_filter is not None:
            raise PlanningError(
                "Resolved filter was provided for a profile without a custom filter."
            )
        if profile.vapoursynth.mode == "custom_filter" and resolved_template is not None:
            raise PlanningError("custom_filter VapourSynth mode does not use a template.")
        if profile_template is None and resolved_template is not None:
            raise PlanningError("Resolved template was provided for a profile without a template.")
        if profile_template is not None and resolved_template is None:
            raise PlanningError("Profile requires a resolved VapourSynth template.")
        if (
            profile_template is not None
            and resolved_template is not None
            and profile_template != resolved_template.path
        ):
            raise PlanningError("Resolved template path does not match the selected profile.")

        mode = _vapoursynth_mode(profile, resolved_template, resolved_filter)
        template_hash = resolved_template.template_hash if resolved_template is not None else None
        script_hash = resolved_filter.script_hash if resolved_filter is not None else None
        vapoursynth_identity_hash = build_vapoursynth_identity_hash(
            generator_version=generator_version,
            mode=mode,
            output_format="YUV420P10",
            resize_filter="spline36",
            template_hash=template_hash,
            script_hash=script_hash,
            filter_entrypoint=resolved_filter.entrypoint if resolved_filter is not None else None,
            filter_api_version=resolved_filter.api_version if resolved_filter is not None else None,
        )

    profile_hash = build_profile_hash(
        profile,
        template_hash=template_hash,
        script_hash=script_hash,
        available_cpu_count=available_cpu_count,
        available_memory_bytes=available_memory_bytes,
    )
    execution_identity = build_execution_identity(profile.backend)
    promotion_policy = _build_promotion_policy(profile)
    audio_container: Literal["mkv", "mp4"] = (
        resolve_audio_output_container(profile, context.normalized_probe)
        if profile.backend == "audio"
        else "mkv"
    )
    input_path = _absolute_stored_media_path(
        context.media_file.path,
        relative_path_root=context.relative_path_root,
    )
    source_fs_fingerprint = context.media_file.fs_fingerprint
    work_key = build_work_key(
        input_path=input_path,
        source_fs_fingerprint=source_fs_fingerprint,
        probe_hash=context.probe_result.probe_hash,
        profile_hash=profile_hash,
        preprocessing_identity_hash=vapoursynth_identity_hash,
        execution_identity_hash=execution_identity.identity_hash,
        promotion_policy_hash=promotion_policy.policy_hash,
    )
    paths = build_plan_paths(
        data_dir=data_dir,
        work_key=work_key,
        input_path=input_path,
        backend=profile.backend,
        container=audio_container,
    )
    subtitles = select_subtitles(context.normalized_probe, profile)
    if profile.backend == "audio":
        return finalize_plan_hash(
            _build_audio_plan(
                context=context,
                profile=profile,
                paths=paths,
                container=audio_container,
                profile_hash=profile_hash,
                execution_identity=execution_identity,
                promotion_policy=promotion_policy,
                media_file_id=media_file_id,
                input_path=input_path,
                source_fs_fingerprint=source_fs_fingerprint,
                audio=select_audio_for_copy(context.normalized_probe, profile),
                subtitles=subtitles,
                available_cpu_count=available_cpu_count,
                available_memory_bytes=available_memory_bytes,
            )
        )

    video = select_video(context.normalized_probe, profile)
    audio = select_audio(context.normalized_probe, profile)
    runtime_identity = runtime_identity or default_planning_runtime_identity()
    av1an_spec: Av1anCommandSpec | None = None
    nvenc_spec: NvencCommandSpec | None = None
    if profile.backend == "av1an":
        encoder_args = add_sdr_color_encoder_args(
            parse_encoder_args(profile.av1an.video_args)
        )
        av1an_spec = Av1anCommandSpec(
            input_path=_required_artifact_path(
                paths.artifacts.vapoursynth_script, "VapourSynth script"
            ),
            video_output_path=paths.video_output_path,
            temp_dir=paths.av1an_temp_dir,
            working_directory=paths.work_dir,
            encoder=profile.av1an.encoder,
            encoder_args=encoder_args,
            workers=resolve_av1an_workers(
                profile.av1an.workers,
                available_cpu_count=available_cpu_count,
                available_memory_bytes=available_memory_bytes,
            ),
        )
    else:
        nvenc_settings = profile.nvenc
        nvenc_tone_mapping = _build_nvenc_tone_mapping(profile=profile, video=video)
        nvenc_spec = NvencCommandSpec(
            input_path=_required_artifact_path(
                paths.artifacts.vapoursynth_script, "VapourSynth script"
            ),
            video_output_path=paths.video_output_path,
            working_directory=paths.work_dir,
            encoder=nvenc_settings.encoder,
            preset=nvenc_settings.preset,
            tune=nvenc_settings.tune,
            cq=nvenc_settings.cq,
            multipass=nvenc_settings.multipass,
            lookahead=nvenc_settings.lookahead,
            spatial_aq=nvenc_settings.spatial_aq,
            temporal_aq=nvenc_settings.temporal_aq,
            aq_strength=nvenc_settings.aq_strength,
            gpu=nvenc_settings.gpu,
            pixel_format=nvenc_settings.pixel_format,
            tone_mapping=nvenc_tone_mapping,
        )

    plan = TranscodePlan(
        schema_version=5 if profile.backend == "av1an" else 6,
        plan_hash="",
        input_path=input_path,
        output_path=paths.output_path,
        temp_dir=paths.work_dir,
        media_file_id=media_file_id,
        source_fs_fingerprint=source_fs_fingerprint,
        profile_name=context.profile_name,
        profile_hash=profile_hash,
        probe_hash=context.probe_result.probe_hash,
        video=video,
        audio=audio,
        subtitles=subtitles,
        execution_identity=execution_identity,
        vapoursynth=VapourSynthPlan(
            generator_version=generator_version,
            mode=mode,
            script_path=_required_artifact_path(
                paths.artifacts.vapoursynth_script, "VapourSynth script"
            ),
            source_path=input_path,
            source_stream_index=video.source_stream_index,
            index_cache_dir=paths.index_cache_dir,
            target_width=video.target_width,
            target_height=video.target_height,
            output_format="YUV420P10",
            resize_filter="spline36",
            source_pix_fmt=video.source_pix_fmt,
            source_color_transfer=video.source_color_transfer,
            source_color_primaries=video.source_color_primaries,
            source_color_space=video.source_color_space,
            source_hdr_metadata_present=video.source_hdr_metadata_present,
            hdr_to_sdr=video.hdr_to_sdr,
            template_path=resolved_template.path if resolved_template is not None else None,
            template_hash=template_hash,
            filter_path=(
                paths.artifacts.artifact_dir / "vpy" / "user_filter.py"
                if resolved_filter is not None
                else None
            ),
            filter_hash=script_hash,
            filter_entrypoint=resolved_filter.entrypoint if resolved_filter is not None else None,
            filter_api_version=resolved_filter.api_version if resolved_filter is not None else None,
            environment_id=runtime_identity.environment_id,
            environment_manifest_hash=runtime_identity.manifest_hash,
            avarch_image_digest=runtime_identity.avarch_image_digest,
            python_version=runtime_identity.python_version,
            python_abi=runtime_identity.python_abi,
            runtime_platform=runtime_identity.platform,
            vapoursynth_version=runtime_identity.vapoursynth_version,
            template_api_version=(
                profile.vapoursynth.api_version
                if profile.vapoursynth.mode == "custom_template"
                else None
            ),
            identity_hash=vapoursynth_identity_hash,
        ),
        backend=None if profile.backend == "av1an" else profile.backend,
        **(  # pyright: ignore[reportArgumentType]
            {"av1an": av1an_spec} if av1an_spec is not None else {"nvenc": nvenc_spec}
        ),
        mux=FfmpegMuxSpec(
            video_input_path=paths.video_output_path,
            source_input_path=input_path,
            output_path=paths.output_path,
            audio_stream_index=audio.source_stream_index if audio is not None else None,
            subtitle_stream_indexes=[stream.source_stream_index for stream in subtitles.streams],
            audio_codec=audio.target_codec if audio is not None else None,
            audio_bitrate=audio.target_bitrate if audio is not None else None,
            audio_channels=audio.target_channels if audio is not None else None,
        ),
        runtime=ExecutionRuntimePaths(
            runtime_dir=paths.runtime_dir,
            **(
                {
                    "av1an_stdout_log": paths.runtime_dir / "av1an.stdout.log",
                    "av1an_stderr_log": paths.runtime_dir / "av1an.stderr.log",
                    "av1an_stage_marker": paths.runtime_dir / "av1an-stage.json",
                }
                if profile.backend == "av1an"
                else {
                    "vspipe_stderr_log": paths.runtime_dir / "vspipe.stderr.log",
                    "nvenc_stdout_log": paths.runtime_dir / "nvenc.progress.log",
                    "nvenc_stderr_log": paths.runtime_dir / "nvenc.stderr.log",
                    "nvenc_stage_marker": paths.runtime_dir / "nvenc-stage.json",
                }
            ),
            mux_stdout_log=paths.runtime_dir / "mux.stdout.log",
            mux_stderr_log=paths.runtime_dir / "mux.stderr.log",
            encode_result=paths.runtime_dir / "encode-result.json",
            validation_report=paths.runtime_dir / "validation-report.json",
            validation_decode_stdout_log=paths.runtime_dir / "validation.decode.stdout.log",
            validation_decode_stderr_log=paths.runtime_dir / "validation.decode.stderr.log",
        ),
        validation=build_validation_policy(
            probe=context.normalized_probe,
            profile=profile,
            video=video,
            audio=audio,
            subtitles=subtitles,
            source_size_bytes=context.media_file.size_bytes,
            output_container="mkv",
        ),
        promotion=promotion_policy,
        artifacts=paths.artifacts,
    )
    return finalize_plan_hash(plan)


def _required_artifact_path(value: Path | None, label: str) -> Path:
    if value is None:
        raise PlanningError(f"Plan artifact is missing its {label} path.")
    return value


def _build_promotion_policy(profile: EncodingProfile) -> PromotionPolicy:
    if profile.backend == "audio":
        return finalize_promotion_policy(
            PromotionPolicy(policy_hash="", keep_original_name_suffix=".avarch-audio")
        )
    return finalize_promotion_policy(PromotionPolicy(policy_hash=""))


def _build_audio_plan(
    *,
    context: PlanningContext,
    profile: EncodingProfile,
    paths: DerivedPlanPaths,
    container: Literal["mkv", "mp4"],
    profile_hash: str,
    execution_identity: ExecutionIdentity,
    promotion_policy: PromotionPolicy,
    media_file_id: int,
    input_path: Path,
    source_fs_fingerprint: str,
    audio: AudioPlan,
    subtitles: SubtitlePlan,
    available_cpu_count: int | None,
    available_memory_bytes: int | None,
) -> TranscodePlan:
    del available_cpu_count, available_memory_bytes
    probe = context.normalized_probe
    source_video = _primary_video(probe.video_streams) if probe.video_streams else None
    audio_settings = profile.audio
    audio = resolve_audio_targets(profile, audio, container)
    if container == "mp4":
        # MP4 only carries a narrow subtitle subset; copying source subtitles there
        # fails the render instead of producing a readable file.
        subtitles = SubtitlePlan(streams=[])
    action: Literal["normalize", "transcode", "copy"]
    if audio_settings.copies_source:
        action = "copy"
    elif audio_settings.normalize:
        action = "normalize"
    else:
        action = "transcode"
    loudness = None
    if action == "normalize":
        loudness = AudioLoudnessTargets(
            i=audio_settings.loudness.i,
            tp=audio_settings.loudness.tp,
            lra=audio_settings.loudness.lra,
        )

    render = AudioRenderSpec(
        input_path=input_path,
        output_path=paths.output_path,
        working_directory=paths.work_dir,
        container=container,
        video_stream_index=source_video.index if source_video is not None else None,
        audio_stream_index=audio.source_stream_index,
        subtitle_stream_indexes=[stream.source_stream_index for stream in subtitles.streams],
        audio_action=action,
        normalize_mode=audio_settings.loudness.mode,
        audio_codec=audio.target_codec if action != "copy" else None,
        audio_bitrate=audio.target_bitrate if action != "copy" else None,
        audio_channels=audio.target_channels if action != "copy" else None,
        loudness=loudness,
    )
    plan = TranscodePlan(
        schema_version=TRANSCODE_PLAN_SCHEMA_VERSION,
        plan_hash="",
        input_path=input_path,
        output_path=paths.output_path,
        temp_dir=paths.work_dir,
        media_file_id=media_file_id,
        source_fs_fingerprint=source_fs_fingerprint,
        profile_name=context.profile_name,
        profile_hash=profile_hash,
        probe_hash=context.probe_result.probe_hash,
        audio=audio,
        subtitles=subtitles,
        execution_identity=execution_identity,
        backend="audio",
        audio_render=render,
        runtime=ExecutionRuntimePaths(
            runtime_dir=paths.runtime_dir,
            mux_stdout_log=paths.runtime_dir / "audio-render.stdout.log",
            mux_stderr_log=paths.runtime_dir / "audio-render.stderr.log",
            audio_measure_stdout_log=paths.runtime_dir / "audio-measure.stdout.log",
            audio_measure_stderr_log=paths.runtime_dir / "audio-measure.stderr.log",
            encode_result=paths.runtime_dir / "encode-result.json",
            validation_report=paths.runtime_dir / "validation-report.json",
            validation_decode_stdout_log=paths.runtime_dir / "validation.decode.stdout.log",
            validation_decode_stderr_log=paths.runtime_dir / "validation.decode.stderr.log",
        ),
        validation=build_validation_policy(
            probe=probe,
            profile=profile,
            video=None,
            audio=audio,
            subtitles=subtitles,
            source_size_bytes=context.media_file.size_bytes,
            output_container=container,
        ),
        promotion=promotion_policy,
        artifacts=paths.artifacts,
    )
    return plan


def _build_nvenc_tone_mapping(
    *,
    profile: EncodingProfile,
    video: VideoPlan,
) -> NvencToneMappingSpec | None:
    transfer = (video.source_color_transfer or "").strip().lower()
    source_is_hdr = transfer in HDR_TRANSFER_VALUES or video.source_hdr_metadata_present
    if not source_is_hdr or profile.nvenc.tone_mapping_processor != "opencl":
        return None

    return NvencToneMappingSpec(
        algorithm=profile.nvenc.tone_mapping_algorithm,
        peak=profile.nvenc.tone_mapping_peak,
        param=profile.nvenc.tone_mapping_param,
        desaturation=profile.nvenc.tone_mapping_desaturation,
        scene_threshold=profile.nvenc.tone_mapping_scene_threshold,
        source_color_primaries=video.source_color_primaries or "bt2020",
        source_color_transfer=video.source_color_transfer or "smpte2084",
        source_color_space=video.source_color_space or "bt2020nc",
    )


def resolve_profile_runtime_defaults(
    profile: EncodingProfile,
    *,
    available_cpu_count: int | None = None,
    available_memory_bytes: int | None = None,
) -> EncodingProfile:
    if profile.backend != "av1an":
        return profile
    workers = resolve_av1an_workers(
        profile.av1an.workers,
        available_cpu_count=available_cpu_count,
        available_memory_bytes=available_memory_bytes,
    )
    return profile.model_copy(
        update={"av1an": profile.av1an.model_copy(update={"workers": workers})}
    )


def resolve_av1an_workers(
    workers: int | str,
    *,
    available_cpu_count: int | None = None,
    available_memory_bytes: int | None = None,
) -> int:
    if workers == "auto":
        return auto_av1an_worker_count(
            cpu_count=available_cpu_count,
            memory_bytes=available_memory_bytes,
        )
    if not isinstance(workers, int) or workers <= 0:
        raise PlanningError("Av1an workers must be a positive integer or 'auto'.")
    return workers


@dataclass(frozen=True, slots=True)
class DerivedPlanPaths:
    artifacts: PlanArtifactPaths
    work_dir: Path
    output_path: Path
    video_output_path: Path
    av1an_temp_dir: Path
    runtime_dir: Path
    index_cache_dir: Path


def build_plan_paths(
    *,
    data_dir: Path,
    work_key: str,
    input_path: Path,
    backend: str = "av1an",
    container: str = "mkv",
) -> DerivedPlanPaths:
    artifact_dir = data_dir / "plans" / work_key
    work_dir = data_dir / "work" / work_key
    stem = input_path.stem
    output_path = work_dir / (
        f"{stem}.avarch-audio.{container}" if backend == "audio" else f"{stem}.av1.mkv"
    )
    video_output_path = work_dir / "video-only.mkv"
    av1an_temp_dir = work_dir / "av1an"
    runtime_dir = work_dir / "runtime"
    if output_path.resolve() == input_path.resolve():
        raise PlanningError("Planned output path would overwrite the input path.")

    if backend == "audio":
        artifact_paths = PlanArtifactPaths(
            artifact_dir=artifact_dir,
            plan_json=artifact_dir / "plan.json",
            audio_command_json=artifact_dir / "audio.command.json",
            validation_policy_json=artifact_dir / "validation-policy.json",
        )
    else:
        artifact_paths = PlanArtifactPaths(
            artifact_dir=artifact_dir,
            plan_json=artifact_dir / "plan.json",
            vapoursynth_script=artifact_dir / f"{stem}.vpy",
            **(
                {"av1an_command_json": artifact_dir / "av1an.command.json"}
                if backend == "av1an"
                else {"nvenc_command_json": artifact_dir / "nvenc.command.json"}
            ),
            validation_policy_json=artifact_dir / "validation-policy.json",
        )

    return DerivedPlanPaths(
        artifacts=artifact_paths,
        work_dir=work_dir,
        output_path=output_path,
        video_output_path=video_output_path,
        av1an_temp_dir=av1an_temp_dir,
        runtime_dir=runtime_dir,
        index_cache_dir=work_dir / "bestsource",
    )


def default_planning_runtime_identity() -> PlanningRuntimeIdentity:
    return PlanningRuntimeIdentity(
        manifest_hash="unknown",
        avarch_image_digest="unknown",
        python_version="unknown",
        python_abi="unknown",
        platform="unknown",
        vapoursynth_version="unknown",
        environment_id="unknown",
    )


def _primary_video(streams: list[VideoStream]) -> VideoStream:
    return min(streams, key=lambda stream: stream.index)


def _subtitle_plan(stream: SubtitleStream) -> SubtitleStreamPlan:
    return SubtitleStreamPlan(
        source_stream_index=stream.index,
        codec=stream.codec,
        language=stream.language,
        title=stream.title,
        forced=stream.forced,
    )


def _subtitle_selected(
    stream: SubtitleStream,
    configured_languages: set[str],
    *,
    keep_forced: bool,
) -> bool:
    if stream.language is not None and _normalize_language(stream.language) in configured_languages:
        return True
    return keep_forced and stream.forced


def _normalized_languages(languages: list[str]) -> list[str]:
    return [_normalize_language(language) for language in languages]


def _normalize_language(language: str) -> str:
    return language.strip().lower()


def _profile_template_path(profile: EncodingProfile) -> Path | None:
    if profile.vapoursynth.mode == "custom_template":
        return profile.vapoursynth.template
    return None


def _vapoursynth_mode(
    profile: EncodingProfile,
    resolved_template: ResolvedVapourSynthTemplate | None,
    resolved_filter: ResolvedVapourSynthFilter | None,
) -> VapourSynthMode:
    if resolved_filter is not None:
        return "custom_filter"
    if resolved_template is not None:
        return "custom_template"
    if profile.vapoursynth.mode == "custom_filter":
        return "custom_filter"
    return "generated"
