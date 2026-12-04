from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProfileMatchSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    video_codec_not: list[str] = Field(default_factory=list)

    @field_validator("video_codec_not", mode="before")
    @classmethod
    def normalize_video_codecs(cls, value: object) -> list[str]:
        return _normalized_text_list(value)


class ProfileVideoSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_width: int = Field(gt=0)
    hdr_to_sdr: bool = False
    source: Literal["vapoursynth"] = "vapoursynth"

    @field_validator("max_width")
    @classmethod
    def require_even_max_width(cls, value: int) -> int:
        if value % 2 != 0:
            raise ValueError("max_width must be even")
        return value


class ProfileAv1anSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    encoder: Literal["svt-av1"]
    workers: int | Literal["auto"] = "auto"
    video_args: str

    @field_validator("workers")
    @classmethod
    def validate_workers(cls, value: int | Literal["auto"]) -> int | Literal["auto"]:
        if value == "auto":
            return value
        if value <= 0:
            raise ValueError("workers must be positive or 'auto'")
        return value


class ProfileNvencSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    encoder: Literal["av1_nvenc"] = "av1_nvenc"
    preset: Literal["p1", "p2", "p3", "p4", "p5", "p6", "p7"] = "p5"
    tune: Literal["hq", "uhq"] = "hq"
    cq: float = Field(default=28, ge=1, le=63)
    multipass: Literal["disabled", "qres", "fullres"] = "qres"
    lookahead: int = Field(default=16, ge=0, le=32)
    spatial_aq: bool = True
    temporal_aq: bool = True
    aq_strength: int = Field(default=8, ge=1, le=15)
    gpu: int = Field(default=0, ge=0)
    pixel_format: Literal["p010le"] = "p010le"

    tone_mapping_processor: Literal["cpu", "opencl"] = "cpu"
    tone_mapping_algorithm: Literal["linear", "gamma", "clip", "reinhard", "hable", "mobius"] = (
        "mobius"
    )
    tone_mapping_peak: float = Field(default=0, ge=0)
    tone_mapping_param: float = Field(default=0.3, gt=0)
    tone_mapping_desaturation: float = Field(default=0.5, ge=0)
    tone_mapping_scene_threshold: float = Field(default=0.2, ge=0)


class ProfileLoudnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    i: float = Field(default=-16.0, ge=-70.0, le=-5.0)
    tp: float = Field(default=-1.5, ge=-9.0, le=0.0)
    lra: float = Field(default=11.0, ge=1.0, le=50.0)
    mode: Literal["two-pass", "single-pass"] = "two-pass"


class ProfileAudioSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    codec: str
    bitrate: str | None = None
    channels: int | None = Field(default=None, gt=0)
    languages: list[str] = Field(default_factory=list)
    normalize: bool = False
    loudness: ProfileLoudnessSettings = Field(default_factory=ProfileLoudnessSettings)

    @field_validator("codec", mode="before")
    @classmethod
    def normalize_codec(cls, value: object) -> str:
        return str(value).strip().lower()

    @field_validator("languages", mode="before")
    @classmethod
    def normalize_languages(cls, value: object) -> list[str]:
        return _dedupe_preserving_order(_normalized_text_list(value))

    @property
    def copies_source(self) -> bool:
        return self.codec == "copy"

    @property
    def derives_codec(self) -> bool:
        return self.codec == "auto"

    @property
    def derives_bitrate(self) -> bool:
        return self.bitrate == "auto"


class ProfileSubtitleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    languages: list[str] = Field(default_factory=list)
    keep_forced: bool = True

    @field_validator("languages", mode="before")
    @classmethod
    def normalize_languages(cls, value: object) -> list[str]:
        return _dedupe_preserving_order(_normalized_text_list(value))


class ProfileValidationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration_tolerance_seconds: float = Field(default=2.0, ge=0)

    minimum_output_bytes: int = Field(default=1024, ge=1)
    minimum_output_source_ratio: float = Field(default=0.01, ge=0, le=1)

    decode_sample: bool = False
    decode_sample_seconds: float = Field(default=5.0, gt=0)

    minimum_size_reduction_percent: float | None = Field(default=None, ge=0, lt=100)


class ProfilePromotionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    require_smaller: bool = True
    minimum_savings_percent: float | None = Field(default=None, ge=0, lt=100)
    delete_rejected_output: bool = True


class ProfileVapourSynthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["generated", "custom_filter", "custom_template"] = "generated"
    script: Path | None = None
    entrypoint: str = "apply"
    template: Path | None = None
    api_version: Literal[1] = 1

    @model_validator(mode="after")
    def mode_fields_must_match(self) -> ProfileVapourSynthSettings:
        if self.mode == "generated":
            if self.script is not None or self.template is not None:
                raise ValueError("generated VapourSynth mode does not accept script or template")
        elif self.mode == "custom_filter":
            if self.script is None:
                raise ValueError("custom_filter VapourSynth mode requires script")
            if self.template is not None:
                raise ValueError("custom_filter VapourSynth mode does not accept template")
            if not self.entrypoint:
                raise ValueError("custom_filter VapourSynth mode requires entrypoint")
        elif self.mode == "custom_template":
            if self.template is None:
                raise ValueError("custom_template VapourSynth mode requires template")
            if self.script is not None:
                raise ValueError("custom_template VapourSynth mode does not accept script")
        return self


class EncodingProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["av1an", "ffmpeg_nvenc", "audio"]
    container: Literal["mkv", "mp4", "auto"] = "mkv"
    vapoursynth: ProfileVapourSynthSettings = Field(default_factory=ProfileVapourSynthSettings)
    match: ProfileMatchSettings = Field(default_factory=ProfileMatchSettings)
    video: ProfileVideoSettings | None = None
    av1an: ProfileAv1anSettings = cast(ProfileAv1anSettings, None)
    nvenc: ProfileNvencSettings = cast(ProfileNvencSettings, None)
    audio: ProfileAudioSettings
    subtitles: ProfileSubtitleSettings = Field(default_factory=ProfileSubtitleSettings)
    validation: ProfileValidationSettings = Field(default_factory=ProfileValidationSettings)
    promotion: ProfilePromotionSettings = Field(default_factory=ProfilePromotionSettings)

    @model_validator(mode="after")
    def backend_settings_must_match(self) -> EncodingProfile:
        av1an = cast(ProfileAv1anSettings | None, self.__dict__.get("av1an"))
        nvenc = cast(ProfileNvencSettings | None, self.__dict__.get("nvenc"))
        if self.backend == "av1an":
            if av1an is None:
                raise ValueError("av1an backend requires [av1an] settings")
            if nvenc is not None:
                raise ValueError("av1an backend does not accept [nvenc] settings")
        elif self.backend == "ffmpeg_nvenc":
            if nvenc is None:
                raise ValueError("ffmpeg_nvenc backend requires [nvenc] settings")
            if av1an is not None:
                raise ValueError("ffmpeg_nvenc backend does not accept [av1an] settings")
            if nvenc.tone_mapping_processor == "opencl" and self.vapoursynth.mode != "generated":
                raise ValueError("OpenCL tone mapping requires generated VapourSynth preprocessing")
        elif av1an is not None or nvenc is not None:
            raise ValueError("audio backend does not accept [av1an] or [nvenc] settings")

        if self.backend == "audio":
            self._validate_audio_backend(av1an=av1an, nvenc=nvenc)
        else:
            self._validate_video_backend()
        return self

    def _validate_audio_backend(
        self,
        *,
        av1an: ProfileAv1anSettings | None,
        nvenc: ProfileNvencSettings | None,
    ) -> None:
        del av1an, nvenc
        if self.video is not None:
            raise ValueError("audio backend does not accept [video] settings")
        audio = self.audio
        if audio.copies_source:
            if audio.normalize:
                raise ValueError("codec = \"copy\" cannot normalize audio")
            if audio.bitrate is not None:
                raise ValueError("codec = \"copy\" does not accept an audio bitrate")
            if audio.channels is not None:
                raise ValueError("codec = \"copy\" cannot change the channel layout")
            if self.validation.minimum_size_reduction_percent is not None:
                raise ValueError(
                    "codec = \"copy\" cannot guarantee size reduction; "
                    "remove minimum_size_reduction_percent"
                )
            return
        if audio.bitrate is None:
            raise ValueError("audio backend requires an audio bitrate unless codec is \"copy\"")

    def _validate_video_backend(self) -> None:
        if self.container != "mkv":
            raise ValueError(f"{self.backend} backend requires container = \"mkv\"")
        if self.video is None:
            raise ValueError(f"{self.backend} backend requires [video] settings")
        if self.audio.copies_source:
            raise ValueError(f"{self.backend} backend requires a transcoding audio codec, not copy")
        if self.audio.derives_codec:
            raise ValueError(f"{self.backend} backend requires an explicit audio codec")
        if self.audio.derives_bitrate:
            raise ValueError(f"{self.backend} backend requires an explicit audio bitrate")
        if self.audio.normalize:
            raise ValueError("audio loudness normalization is only supported by the audio backend")
        if self.audio.bitrate is None:
            raise ValueError(f"{self.backend} backend requires an audio bitrate")
        if self.audio.channels is None:
            raise ValueError(f"{self.backend} backend requires target audio channels")


class ProfileDocument(EncodingProfile):
    name: str
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)

    schema_version: Literal[1] = 1

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: object) -> str:
        name = str(value).strip()
        if not name:
            raise ValueError("profile name must not be empty")
        return name

    def encoding_profile(self) -> EncodingProfile:
        payload = self.model_dump(
            exclude={"name", "description", "tags", "known_limitations", "schema_version"},
            exclude_none=True,
        )
        return EncodingProfile.model_validate(payload)

def _iterable_values(value: object) -> list[object]:
    if not isinstance(value, Iterable):
        msg = "value must be iterable"
        raise TypeError(msg)
    return list(cast(Iterable[object], value))


def _normalized_text_list(value: object) -> list[str]:
    if value is None:
        return []

    values = [value] if isinstance(value, str) else _iterable_values(value)
    return [str(item).strip().lower() for item in values]


def _dedupe_preserving_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result
