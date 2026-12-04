# Audio-only normalization backend

**Status:** implemented and verified in place (see §6)
**Branch:** `feat/audio-normalization` (merged to `main`)
**Applies to:** plan schema 7, profile schema 1, validation policy schema 2

This is a work tracker, not a claim that normalization preserves the original
audio bitstream. Audio normalization re-encodes the selected audio stream and
therefore does not preserve it. Keep independent backups.

## 1. Problem

Avarch only encodes video. Every profile requires a video encoder
(`av1an` or `ffmpeg_nvenc`), a VapourSynth source, target dimensions, and an AV1
output. A user who wants to (a) leave the video untouched and (b) normalize the
audio or (c) keep only one audio track has no way to do that.

## 2. Scope of this iteration

In scope:

- A third execution backend, `audio`, that never re-encodes video.
- Video streams are stream-copied byte-for-byte. A source without a video
  stream produces an output without a video stream.
- Exactly one audio stream is selected with the existing
  language/commentary/default/index ranking and either
  - re-encoded through FFmpeg `loudnorm` two-pass normalization, or
  - stream-copied unchanged (`codec = "copy"`, useful for "keep only this
    track" workflows).
- The selected stream is downmixed to stereo (`channels = 2`) before
  normalization, so measurement and limiting see the encoded signal.
- Output is always the profile container (`mkv` for the built-in profile);
  `.mp4` sources are replaced in place with Matroska content and renamed to
  `.mkv` by the operator.
- In-place `replace-atomic` promotion is supported for audio plans: replacement
  evidence decodes both files, compares decoded audio coverage, and (when the
  plan copies video) compares every video frame's relative timestamp.
- Subtitles, chapters, and global metadata are copied as today.
- The plan, artifact, scheduler, validation, and promotion flow are unchanged
  in shape: `plan -> encode -> validate -> promote`.
- One built-in profile: `audio_normalize`.

Out of scope (deferred, see §7): keeping multiple audio tracks, dropping the
video stream entirely, per-stream loudness targets, promotion-time renaming, and
audio-only source containers other than what FFmpeg can write to Matroska.

## 3. Decisions

| # | Decision | Rationale |
|---|---|---|
| D1 | New backend value `audio` instead of a boolean on the existing profiles | Execution, validation, and promotion all switch on the backend; a flag would require `if backend or flag` checks everywhere. |
| D2 | Video is always stream-copied, never dropped | "Does not want to encode" means no video re-encode. Dropping video changes the media (loses picture) and needs its own opt-in. |
| D3 | Two-pass `loudnorm` (measure, then linear apply) is the default | One extra audio-only decode per file; single-pass dynamic mode drifts off target and pumps on quiet sources. `mode = "single-pass"` is available per profile. |
| D4 | Default targets `I = -16 LUFS`, `TP = -2 dBTP`, `LRA = 11 LU` | Common streaming/portable playback target. A limiter runs 2 dB below the TP target so lossy encoders do not clip. Per-profile overrides. |
| D5 | Built-in profile downmixes to stereo (`channels = 2`) | Phone/TV playback and a single predictable layout. The downmix filter runs before normalization so the measured gain matches the encoded signal. `channels` stays optional per profile. |
| D6 | Audio plans allow all promotion modes, including `replace-atomic` | Replacement evidence now covers audio: full decode plus decoded audio coverage, and video frame coverage when the plan copies video. `--delete-backup` keeps disk usage flat. |
| D7 | Promoted file suffix for keep-original audio plans is `.avarch-audio.<container>` | `Movie.av1.mkv` next to an un-encoded video is misleading. |
| D8 | Audio plans consume the `cheap_workers` capacity slot | Normalization decodes and encodes audio only; it must not occupy AV1/NVENC slots. |
| D9 | Plan schema 7 is additive; schema 5 and 6 remain loadable | Old workspace plan artifacts and queued jobs keep working. |
| D10 | Work/queue key contracts bump to `work-v6` / `queue-job-v2` | The preprocessing identity parameter is renamed; old keys must not silently collide with different semantics. |
| D11 | Output container is forced to the profile container (`mkv`) | The operator wants no `.mp4` left in the library; audio normalization therefore never writes MP4. |
| D12 | `codec = auto` and `bitrate = auto` resolve per plan | `mkv -> libopus`, `mp4 -> aac`; bitrate is the source bitrate floored by codec and channel count and capped at 512k, so 5.1 sources are not silently degraded. |

## 4. Contract changes

- `TRANSCODE_PLAN_SCHEMA_VERSION`: 6 -> 7.
- New: `AUDIO_RENDER_SCHEMA_VERSION = 1`, `AUDIO_RENDER_CONTRACT_VERSION = 1`.
- New hash contract: `AUDIO_RENDER_SPEC_HASH_CONTRACT = "audio-render-spec-v1"`.
- `WORK_KEY_CONTRACT`: `work-v5` -> `work-v6`.
- `QUEUE_CONTRACT`: `queue-job-v1` -> `queue-job-v2`.
- `ExecutionIdentity` gains `audio_render_contract_version`, `backend = "audio"`,
  and an optional `final_container` (audio plans derive it from the render spec).
- `AudioRenderSpec` carries `container`, `normalize_mode`, action, layout, codec,
  bitrate, and loudness targets; `-af` chains layout conversion, `loudnorm`, and
  `alimiter`.
- `AudioPlan` gains `source_bit_rate`; `AudioStream` probe data records
  `bit_rate`.
- `EncodeResultReceipt.backend` accepts `"audio"`; `video_output_path` and
  `video_output_size` become optional; new `measurement_json`.
- `ValidationPolicy.expected_video_codec` becomes `str`, and
  `expected_width` / `expected_height` become optional. Schema version stays 2
  because stored plans with AV1 expectations remain valid.
- `PlanArtifactPaths.vapoursynth_script` becomes optional; new
  `audio_command_json`.
- `PromotionPolicy.keep_original_name_suffix` becomes `str` (the field already
  existed and was unused).
- `validate_replacement_media` gains `expect_video`; audio-only replacements
  compare decoded audio coverage instead of failing closed on missing frames.

## 5. Work items

Status values: `not started`, `in progress`, `implemented`, `verified`,
`deferred`. "Proof" is the command or test that demonstrates the item.

| ID | Area | Change | Files | Status | Proof |
|---|---|---|---|---|---|
| P1 | Contracts | Plan schema 7, audio render spec hash, work/queue contract bumps, Docker runtime `loudnorm` guard | `contracts.py`, `models/plan.py`, `Dockerfile` | verified | `tests/test_contracts.py`; `uv run pytest -q tests/test_contracts.py` |
| P2 | Profile schema | `backend = "audio"`; `[video]`/`[av1an]`/`[nvenc]` rejected for audio profiles; `[match]`/`[subtitles]`/`[vapoursynth]` optional; `[audio]` gains `normalize`, `[audio.loudness]`, optional `channels`, `codec = "copy"` | `profiles/models.py` | verified | `tests/test_audio_profile_and_plan.py` (5 profile-schema tests) |
| P3 | Built-in profile | `audio_normalize.toml` (libopus 160k, source channels, two-pass `-16 LUFS`, keep-original) | `profiles/builtin/audio_normalize.toml` | verified | `tests/test_audio_profile_and_plan.py::test_builtin_audio_profile_needs_no_video_encoder`; `tests/test_profile_registry.py` |
| P4 | Plan model | `video`/`vapoursynth`/`mux` absent for audio plans, `audio_render` spec, third backend branch in the plan validator, audio spec/plan hashing | `models/plan.py` | verified | `tests/test_audio_profile_and_plan.py` |
| P5 | Planning | Audio plan path: skip VapourSynth/template resolution, select one audio stream, video copy facts, validation policy, runtime paths, output naming, preprocessing identity | `application/planning.py`, `application/queue_identity.py`, `application/plan_artifacts.py`, `adapters/sqlite/planning.py` | verified | `tests/test_audio_profile_and_plan.py` (video, audio-only, no-audio sources) |
| P6 | Artifacts | Write `plan.json`, `audio.command.json`, `validation-policy.json` without `.vpy`; plan dry-run summary shows the audio decisions | `adapters/filesystem/plans.py`, `application/plan_artifacts.py`, `cli.py` | verified | `test_audio_plan_artifact_bundle_contains_no_vapoursynth_script`; manual `avarch plan` output |
| P7 | Execution | `loudnorm` measure + render commands, measurement parsing, atomic output placement, receipt reuse, preflight (`loudnorm` filter, codecs) | `adapters/audio.py`, `adapters/execution.py` | verified | `tests/test_audio_execution.py` (11 tests) |
| P8 | Validation | Video expectations become source-copy expectations (count 0 allowed); audio expectations from the profile; optional savings floor | `models/validation.py`, `adapters/validation.py`, `application/planning.py`, `domain/size.py`, `profiles/models.py` | verified | `tests/test_audio_validation.py`, `tests/test_size_policy.py` |
| P9 | Promotion | `.avarch-audio` keep-original suffix, in-place modes enabled for audio plans, replacement evidence covers audio-only and video-copied plans, work cleanup tolerates a missing video intermediate | `models/promotion.py`, `domain/promotion.py`, `adapters/promotion_service.py`, `adapters/replacement_validation.py`, `application/planning.py` | verified | `tests/test_promotion_paths.py`, `tests/test_replacement_validation.py`; two real episodes replaced in place |
| P9b | Stereo + mkv | Built-in profile forces `channels = 2` and `container = "mkv"`; layout conversion runs before `loudnorm`; auto codec/bitrate resolve per plan | `adapters/audio.py`, `profiles/models.py`, `application/planning.py`, `profiles/builtin/audio_normalize.toml` | verified | `test_downmix_runs_before_normalization_and_limiting`, `test_builtin_profile_downmixes_to_stereo_mkv`; real episodes measured at `-3.2/-2.8 dBTP` |
| P10 | Scheduler/queue | Plan stage advances to `ENCODE` (no scene detect), scene-detect sink skipped, audio command details, cheap resource class, retry stage, screening identity comparison | `adapters/scheduler_workers.py`, `adapters/job_preparation.py`, `adapters/sqlite/queue_control.py`, `domain/scheduler.py` | verified | `tests/test_audio_scheduler.py` (5 tests) |
| P11 | Profile rendering | Profile TOML rendering emits the audio shape (`[audio]`, `[audio.loudness]`, no `[video]`/`[vapoursynth]`) | `application/profile_management.py` | verified | `test_audio_backend_rejects_video_settings`; manual `render_profile_document` run |
| P12 | CLI | `plan` summary for audio plans; `vpy check` rejects audio profiles with a clear message; `--check-vpy` skipped for audio plans | `cli.py` | verified | manual `avarch plan --profile audio_normalize`; `avarch workflow run` |
| P13 | Docs | README audio normalization section, plan/artifact/promotion updates; this tracker | `README.md`, `docs/audio-normalization.md` | verified | review |
| P14 | Tests | End-to-end tests against real FFmpeg/ffprobe | `tests/test_audio_pipeline.py` | verified | `uv run pytest -q tests/test_audio_pipeline.py` |
| P15 | Peak safety | `alimiter` two decibels below the true-peak target because Opus/AAC overshoot `loudnorm` | `adapters/audio.py` | verified | `test_two_pass_render_limits_peaks_below_the_true_peak_target`; real-episode measurements |

## 6. Verification evidence

Baseline before the change: `uv run pytest -q` -> 1200 passed, 4 skipped.

Recorded after implementation:

1. `uv run ruff check .` -> `All checks passed!`
2. `uv run pyright` -> `0 errors, 0 warnings, 0 informations`
3. `uv run pytest -q` -> `1239 passed, 4 skipped` (39 new tests)
4. `uv run pytest -q tests/test_audio_pipeline.py` -> 3 passed (real FFmpeg)
5. Manual end-to-end in `/tmp/avarch-e2e2` with real FFmpeg 8 and a fresh
   workspace (`avarch init`, `workflow run --profile audio_normalize --confirm`):

   | Source | Result | Video | Loudness |
   |---|---|---|---|
   | `quiet.mkv` (h264 + quiet aac) | `quiet.avarch-audio.mkv`, one opus track | stream-copy md5 identical | `-16.05 LUFS` |
   | `multi.mkv` (h264 + eng/jpn aac) | one opus track (eng), jpn dropped | stream-copy md5 identical | `-15.99 LUFS` |
   | `tone.flac` (audio only) | audio-only mkv, one opus track | no video stream | `-16.05 LUFS` |
   | `multi2.mkv` + `audio_keep_eng` (`codec = "copy"`) | one aac track (eng) | stream-copy md5 identical | bitstream md5 identical |

   All four promotions reported `Mode: keep-original`,
   `Source retained: <source>`, and `Cleanup: complete`. The original files were
   untouched.

6. `avarch plan --profile audio_normalize` prints the audio plan summary
   (`Video: stream-copied, no re-encode`, selected audio stream, loudness
   targets, `Backend: audio`) and writes `audio.command.json` instead of
   `av1an.command.json`/`*.vpy`.
7. Real episode: `Rick and Morty - S02E02 - Mortynight Run Bluray-1080p.mp4`
   (22:46, HEVC 1080p, AAC 5.1), workspace `/tmp/avarch-rick`,
   `avarch workflow run --profile audio_normalize --file ... --confirm`:

   | | Source | Promoted output |
   |---|---|---|
   | Container | mp4 | mkv |
   | Video | hevc | hevc, stream copy, md5-identical |
   | Audio | aac 5.1 eng | opus 5.1 eng (6 channels kept) |
   | Integrated loudness | `-17.06 LUFS` | `-16.18 LUFS` |
   | True peak | `+2.17 dBTP` | `+0.18 dBTP` |
   | Size | 381,074,028 B | 365,977,340 B |

   Wall time `5m00s` (two full-file audio passes). Job reached `promoted`,
   promotion `keep-original`, source mtime and size unchanged.
8. True-peak study on a 120 s slice of the same episode (source `-0.03 dBTP`):
   two-pass linear `loudnorm` lands on `-1.50 dBTP` for a PCM render but Opus
   160k overshoots to `-0.04 dBTP`; with a `-2.5 dBTP` target the Opus output
   measures `-0.69 dBTP`, and with `-3.0 dBTP` it measures `-1.60 dBTP`. The
   true-peak target is therefore a target, not a guarantee; the render chain now
   adds `alimiter` two decibels below it.
9. In-place replacement with the final configuration (stereo, mkv, limiter), on
   `/home/asmir/avarch-tests`, two real episodes, both
   `promote 1 --mode replace-atomic --confirm --delete-backup`:

   | | S05E02 (true MP4, AAC 5.1/224k) | S03E03 (MP4-named Matroska, Opus) |
   |---|---|---|
   | Video | hevc, md5 `a38eca01…` unchanged | av1, md5 `f0e98d52…` unchanged |
   | Audio | opus stereo, normalizes | opus stereo, normalizes |
   | Integrated loudness | `-16.12 LUFS` | `-16.19 LUFS` |
   | True peak | `-3.18 dBTP` | `-2.82 dBTP` |
   | Sample peak | `-3.3 dB` | `-2.8 dB` |
   | Duration | 1342.607 s (source 1342.592) | 1405.402 s |
   | Promotion | `replace-atomic`, `Source retained: none`, `Cleanup: complete` | same |

   Both files were renamed `.mp4 -> .mkv` after promotion; `find -name '*.mp4'`
   returned 0 and the video md5 stayed identical after the rename.
10. Failure-mode evidence: an earlier promotion pair on a 3.9 GB tmpfs hit
   `ENOSPC` while staging. Both jobs failed closed with
   `Recovery required: unverified partial staging file`, and the source files
   kept their original video md5. No promotion installed a partial file.

## 7. Deferred follow-ups

- Keep multiple audio tracks / explicit stream indexes.
- Drop the video stream (`-vn`) and audio-only containers (`mka`, `m4a`).
- Per-stream loudness targets and `dynaudnorm` fallback.
- Promotion-time renaming. `replace-atomic` installs at the source path, so a
  `.mp4` source keeps its name while holding Matroska content until it is renamed
  to `.mkv`. Doing the rename inside promotion needs journal, recovery, and
  media-inventory path updates; today the rename is an explicit operator step.
- Loudness verification inside validation (currently normalization is proven by
  the render command and receipt, not by a post-render measurement). A
  post-render true-peak check would have caught the AAC overshoot recorded in
  §6; it needs a second audio-only decode per job, so it belongs behind a
  profile opt-in.
- Explicit `probe`-level support for audio-only containers beyond what FFmpeg can
  write to Matroska (e.g. `.mp3`, `.ogg`, `.wav`), which today needs a profile
  edit plus `scanner.extensions` entries.
