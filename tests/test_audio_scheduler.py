from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlmodel import Session, select

from avarch.adapters.filesystem.plans import write_plan_artifacts
from avarch.adapters.scheduler_workers import execute_encode_job
from avarch.adapters.sqlite.db import create_db_engine, create_db_schema
from avarch.adapters.sqlite.models import Job, JobAttempt, JobEvent, MediaFile, MediaFileStatus
from avarch.application.planning import build_plan
from avarch.application.progress import NoopProgressSink
from avarch.config import AppConfig, DatabaseSettings
from avarch.domain.jobs import JobEventType, JobStage, JobStatus, ResourceClass
from avarch.domain.scheduler import RetryFacts, resource_for_stage, select_retry_stage
from avarch.models.plan import TranscodePlan
from tests.audio_fixtures import planning_context

AUDIO_PROFILE_NAME = "audio_normalize"


def test_audio_encode_stage_uses_cheap_capacity() -> None:
    assert resource_for_stage(JobStage.ENCODE, backend="audio") is ResourceClass.CHEAP


def test_audio_retry_resumes_at_encode_without_scene_detection() -> None:
    facts = RetryFacts(
        canonical_probe_matches=True,
        plan_artifact_valid=True,
        plan_identity_matches=True,
        output_exists=False,
        validation_passed=False,
        promotion_completed=False,
        requires_scene_detect=False,
    )

    assert select_retry_stage(facts) == JobStage.ENCODE


def test_audio_encode_job_skips_scene_detection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, plan = _stored_audio_encode_job(tmp_path)

    def fake_execute_plan(
        _plan: object,
        *,
        cancellation_token: object | None = None,
        progress_sink: object | None = None,
    ) -> str:
        del cancellation_token, progress_sink
        return "completed"

    monkeypatch.setattr("avarch.adapters.scheduler_workers.execute_plan", fake_execute_plan)

    asyncio.run(execute_encode_job(job_id=1, runner_id="runner", config=config))

    engine = create_db_engine(config.database.url)
    with Session(engine) as session:
        job = session.get(Job, 1)
        attempt = session.get(JobAttempt, 1)
        events = list(session.exec(select(JobEvent).where(JobEvent.job_id == 1)))

    assert job is not None
    assert JobStage(job.stage) == JobStage.VALIDATE
    assert attempt is not None
    assert attempt.resource_class == ResourceClass.CHEAP
    event_types = {JobEventType(event.event_type) for event in events}
    assert JobEventType.SCENE_DETECT_STARTED not in event_types
    assert JobEventType.SCENE_DETECT_COMPLETED not in event_types
    assert plan.output_path.name == "clip.avarch-audio.mkv"


def _stored_audio_encode_job(tmp_path: Path) -> tuple[AppConfig, TranscodePlan]:
    database_path = tmp_path / "avarch.adapters.sqlite.db"
    config = AppConfig(database=DatabaseSettings(url=f"sqlite:///{database_path}"))
    engine = create_db_engine(config.database.url)
    create_db_schema(engine)
    context = planning_context(tmp_path)
    plan = build_plan(context, data_dir=tmp_path / ".avarch")
    plan = plan.model_copy(update={"profile_name": AUDIO_PROFILE_NAME})
    write_plan_artifacts(plan=plan, vapoursynth_script=None)
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        media_file = MediaFile(
            path=str(plan.input_path),
            size_bytes=plan.input_path.stat().st_size,
            mtime_ns=plan.input_path.stat().st_mtime_ns,
            device_id=plan.input_path.stat().st_dev,
            inode=plan.input_path.stat().st_ino,
            fs_fingerprint=plan.source_fs_fingerprint,
            discovered_at=now,
            last_seen_at=now,
            status=MediaFileStatus.PRESENT,
        )
        session.add(media_file)
        session.flush()
        session.add(
            Job(
                media_file_id=media_file.id or 0,
                profile_name=AUDIO_PROFILE_NAME,
                profile_hash=plan.profile_hash,
                source_fs_fingerprint=plan.source_fs_fingerprint,
                queue_key="audio",
                plan_hash=plan.plan_hash,
                plan_path=str(plan.artifacts.plan_json),
                status=JobStatus.QUEUED,
                stage=JobStage.ENCODE,
                created_at=now,
                updated_at=now,
            )
        )
    return config, plan


def test_noop_progress_sink_import_guard() -> None:
    # Keeps the shared progress helper import exercised for type checkers.
    assert NoopProgressSink() is not None


def test_audio_attempt_command_records_the_measurement_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, _plan = _stored_audio_encode_job(tmp_path)
    observed: dict[str, Any] = {}

    def fake_execute_plan(
        _plan: object,
        *,
        cancellation_token: object | None = None,
        progress_sink: object | None = None,
    ) -> str:
        del cancellation_token, progress_sink
        return "completed"

    monkeypatch.setattr("avarch.adapters.scheduler_workers.execute_plan", fake_execute_plan)

    asyncio.run(execute_encode_job(job_id=1, runner_id="runner", config=config))

    engine = create_db_engine(config.database.url)
    with Session(engine) as session:
        attempt = session.get(JobAttempt, 1)
        assert attempt is not None
        observed.update(canonical_json_loads(attempt.command_json))

    assert observed["backend"] == "audio"
    measure_argv: Any = observed["audio_measure_argv"]
    assert isinstance(measure_argv, list)
    tokens = cast(list[object], measure_argv)
    assert "loudnorm" in " ".join(str(token) for token in tokens)


def canonical_json_loads(value: str | None) -> dict[str, Any]:
    assert value is not None
    payload: Any = json.loads(value)
    assert isinstance(payload, dict)
    return cast(dict[str, Any], payload)
