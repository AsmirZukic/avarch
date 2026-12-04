from pathlib import Path

from avarch.contracts import (
    ALEMBIC_BASELINE_REVISION,
    ALEMBIC_HEAD_REVISION,
    AUDIO_RENDER_SPEC_HASH_CONTRACT,
    AV1AN_SPEC_HASH_CONTRACT,
    EXECUTION_IDENTITY_HASH_CONTRACT,
    FFMPEG_MUX_SPEC_HASH_CONTRACT,
    NVENC_SPEC_HASH_CONTRACT,
    PLAN_HASH_CONTRACT,
    PROFILE_HASH_CONTRACT,
    PROMOTION_POLICY_HASH_CONTRACT,
    QUEUE_CONTRACT,
    VALIDATION_POLICY_HASH_CONTRACT,
    VAPOURSYNTH_IDENTITY_HASH_CONTRACT,
    VAPOURSYNTH_SCRIPT_HASH_CONTRACT,
    VAPOURSYNTH_TEMPLATE_HASH_CONTRACT,
    WORK_KEY_CONTRACT,
)


def test_current_hash_contracts_are_single_baseline() -> None:
    assert QUEUE_CONTRACT == "queue-job-v2"
    assert WORK_KEY_CONTRACT == "work-v6"
    assert VAPOURSYNTH_TEMPLATE_HASH_CONTRACT == "vpy-template-v1"
    assert VAPOURSYNTH_SCRIPT_HASH_CONTRACT == "vpy-script-v1"
    assert VAPOURSYNTH_IDENTITY_HASH_CONTRACT == "vpy-identity-v1"
    assert EXECUTION_IDENTITY_HASH_CONTRACT == "execution-identity-v1"
    assert PLAN_HASH_CONTRACT == "plan-v2"
    assert PROFILE_HASH_CONTRACT == "profile-v3"
    assert AV1AN_SPEC_HASH_CONTRACT == "av1an-spec-v1"
    assert NVENC_SPEC_HASH_CONTRACT == "nvenc-spec-v1"
    assert FFMPEG_MUX_SPEC_HASH_CONTRACT == "ffmpeg-mux-spec-v1"
    assert AUDIO_RENDER_SPEC_HASH_CONTRACT == "audio-render-spec-v1"
    assert VALIDATION_POLICY_HASH_CONTRACT == "validation-policy-v2"
    assert PROMOTION_POLICY_HASH_CONTRACT == "promotion-policy-v1"


def test_current_alembic_revision_chain() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    revisions = sorted((repo_root / "migrations" / "versions").glob("*.py"))

    assert ALEMBIC_BASELINE_REVISION == "0001_initial"
    assert ALEMBIC_HEAD_REVISION == "0011_nvenc_scheduler_capacity"
    assert [revision.name for revision in revisions] == [
        "0001_initial_schema.py",
        "0002_media_plan.py",
        "0003_job_outcome_reason.py",
        "0004_promotion_target_lock.py",
        "0005_job_state_version.py",
        "0006_job_attempt_progress.py",
        "0007_structured_attempt_progress.py",
        "0008_scheduler_sessions_and_lifecycle_events.py",
        "0009_scheduler_runtime_capacity.py",
        "0010_promotion_safety.py",
        "0011_nvenc_scheduler_capacity.py",
    ]
