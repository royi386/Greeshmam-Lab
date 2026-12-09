import asyncio
import hashlib
import hmac
import ipaddress
import logging
import math
import mimetypes
import re
import secrets
import shutil
import subprocess
import time
import uuid
from datetime import timedelta, timezone
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator
from redis import Redis
from sqlalchemy import func, select, text, union
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app.audio import AudioValidationError, canonical_youtube_url, inspect_audio_file, validate_extension
from app.config import get_settings
from app.database import get_db, initialize_database
from app.estimates import queue_timing
from app.models import AudioJob, ConversionRecord, ExportRecord, utc_now
from app.queue import enqueue
from app.projects import ProjectArchiveError, build_project_archive, extract_project_archive
from app.preview_audio import PreviewAudioError, create_preview_audio
from app.youtube_audio import YoutubeAudioError, download_youtube_audio

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("audio_portal")
STEM_NAMES = ("vocals", "drums", "bass", "guitar", "piano", "other")
PREVIEW_GENERATION_LOCK = asyncio.Lock()


async def measure_average_volume(command: list[str]) -> float | None:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
    if process.returncode != 0:
        logger.warning("Audio level analysis failed: %s", (stderr or b"").decode("utf-8", "replace")[-1200:])
        return None
    match = re.search(rb"mean_volume:\s*(-?inf|-?\d+(?:\.\d+)?)\s*dB", stderr or b"")
    if not match or match.group(1) in {b"-inf", b"inf"}:
        return None
    level = float(match.group(1))
    return None if level <= -70 else level


def mix_download_filename(job: AudioJob, output_format: str) -> str:
    source_name = job.filename if job.source_url else Path(job.filename).stem
    safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", source_name)
    safe_name = re.sub(r"\s+", " ", safe_name).strip(" .")[:160].rstrip(" .")
    return f"{safe_name or 'audio'} Mix.{output_format}"


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    for folder in ("uploads", "extracted", "stems", "exports"):
        (settings.data_root / folder).mkdir(parents=True, exist_ok=True)
    initialize_database()
    yield


app = FastAPI(title="Audio Portal API", version="0.1.0", lifespan=lifespan)


class OriginalRange(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)

    @model_validator(mode="after")
    def validate_range(self):
        if self.end <= self.start:
            raise ValueError("Range end must be after its start.")
        return self


class MixRequest(BaseModel):
    stems: list[str] = Field(min_length=1, max_length=6)
    gains: list[float] = Field(min_length=1, max_length=6)
    format: str = "mp3"
    original_ranges: list[OriginalRange] = Field(default_factory=list, max_length=20)
    start_cue: bool = False
    start_cue_offset: float = Field(default=0, ge=-30, le=600)


class ProjectExportRequest(BaseModel):
    fine_tuning: bool = False
    sections: list[OriginalRange] = Field(default_factory=list, max_length=50)
    mixer_settings: dict[str, object] = Field(default_factory=dict)


class YoutubeJobRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


def get_redis() -> Redis:
    return Redis.from_url(get_settings().redis_url, decode_responses=True)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def check_rate_limit(redis: Redis, client_ip: str) -> None:
    bucket = int(time.time() // 60)
    key = f"rate:{client_ip}:{bucket}"
    count = redis.incr(key)
    if count == 1:
        redis.expire(key, 65)
    if count > get_settings().rate_limit_per_minute:
        raise HTTPException(status_code=429, detail="Upload rate limit reached. Try again in a minute.")


def get_client_ip(request: Request) -> str:
    peer_ip = request.client.host if request.client else "unknown"
    trusted_hops = get_settings().trusted_proxy_hops
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    if trusted_hops > 0 and len(forwarded) >= trusted_hops:
        candidate = forwarded[-trusted_hops]
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    return peer_ip


def require_job(job_id: str, token: str, db: Session) -> AudioJob:
    job = db.get(AudioJob, job_id)
    if not job or not hmac.compare_digest(job.token_hash, token_digest(token)):
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


def job_payload(job: AudioJob, db: Session | None = None, redis: Redis | None = None) -> dict:
    expires_at = job.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    payload = {
        "id": job.id,
        "filename": job.filename,
        "size_bytes": job.size_bytes,
        "duration_seconds": job.duration_seconds,
        "status": job.status,
        "progress": job.progress or 0.0,
        "progress_stage": job.progress_stage,
        "source_type": "youtube" if job.source_url else "upload",
        "stems": [f"/api/jobs/{job.id}/stems/{name}.wav" for name in ("vocals", "drums", "bass", "guitar", "piano", "other")] if job.status == "completed" else [],
        "error": job.error_message,
        "created_at": job.created_at.isoformat(),
        "expires_at": expires_at.isoformat(),
    }
    if db is not None and redis is not None:
        payload.update(queue_timing(job, db, redis, get_settings()))
    return payload


@app.get("/api/health/live")
def live() -> dict:
    return {"status": "ok"}


@app.get("/api/health/ready")
def ready(db: Session = Depends(get_db), redis: Redis = Depends(get_redis)) -> dict:
    try:
        db.execute(text("SELECT 1"))
        redis.ping()
    except Exception as error:
        logger.warning("Readiness check failed: %s", error)
        raise HTTPException(status_code=503, detail="A required service is unavailable.") from error
    return {"status": "ready"}


@app.get("/api/stats/conversions")
async def conversion_stats(db: Session = Depends(get_db)) -> dict[str, int]:
    conversion_ids = union(
        select(ConversionRecord.job_id),
        select(AudioJob.id).where(AudioJob.status == "completed"),
    ).subquery()
    count = db.scalar(select(func.count()).select_from(conversion_ids)) or 0
    return {"conversions": count}


@app.get("/api/stats")
async def portal_stats(db: Session = Depends(get_db)) -> dict[str, int]:
    conversion_ids = union(
        select(ConversionRecord.job_id),
        select(AudioJob.id).where(AudioJob.status == "completed"),
    ).subquery()
    conversions = db.scalar(select(func.count()).select_from(conversion_ids)) or 0
    exports = db.scalar(select(func.count()).select_from(ExportRecord)) or 0
    return {"conversions": conversions, "exports": exports}


@app.post("/api/jobs", status_code=202)
async def create_job(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict:
    check_rate_limit(redis, get_client_ip(request))

    original_name = Path(file.filename or "audio").name
    try:
        extension = validate_extension(original_name)
    except AudioValidationError as error:
        raise HTTPException(status_code=415, detail=str(error)) from error

    settings = get_settings()
    job_id = str(uuid.uuid4())
    raw_token = secrets.token_urlsafe(32)
    upload_path = settings.data_root / "uploads" / f"{job_id}{extension}"
    total_bytes = 0

    try:
        with upload_path.open("xb") as destination:
            while chunk := await file.read(1024 * 1024):
                total_bytes += len(chunk)
                if total_bytes > settings.max_upload_bytes:
                    limit_mb = settings.max_upload_bytes / (1024 * 1024)
                    raise HTTPException(
                        status_code=413,
                        detail=f"Audio file exceeds the current {limit_mb:g} MiB upload limit.",
                    )
                destination.write(chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="The uploaded file is empty.")
        if not shutil.which("ffprobe"):
            raise HTTPException(status_code=503, detail="Audio validation is not available on this server.")
        duration = inspect_audio_file(upload_path)
        if duration > settings.max_duration_seconds:
            limit_minutes = settings.max_duration_seconds / 60
            raise HTTPException(
                status_code=413,
                detail=f"Audio duration exceeds the {limit_minutes:g}-minute limit.",
            )
    except AudioValidationError as error:
        upload_path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail=str(error)) from error
    except HTTPException:
        upload_path.unlink(missing_ok=True)
        raise
    except OSError as error:
        upload_path.unlink(missing_ok=True)
        logger.exception("Could not store uploaded audio")
        raise HTTPException(status_code=500, detail="Unable to store uploaded audio.") from error
    finally:
        await file.close()

    job = AudioJob(
        id=job_id,
        token_hash=token_digest(raw_token),
        filename=original_name[:255],
        storage_path=str(upload_path),
        size_bytes=total_bytes,
        duration_seconds=duration,
        status="queued",
        created_at=utc_now(),
        updated_at=utc_now(),
        expires_at=utc_now() + timedelta(hours=settings.job_ttl_hours),
    )
    db.add(job)
    db.commit()

    try:
        accepted = enqueue(redis, job_id, settings.max_active_jobs, settings.max_waiting_jobs)
    except Exception as error:
        db.delete(job)
        db.commit()
        upload_path.unlink(missing_ok=True)
        logger.exception("Could not enqueue audio job")
        raise HTTPException(status_code=503, detail="The job queue is unavailable.") from error

    if not accepted:
        db.delete(job)
        db.commit()
        upload_path.unlink(missing_ok=True)
        raise HTTPException(status_code=429, detail="The processing queue is full. Please try again later.")

    return {**job_payload(job, db, redis), "access_token": raw_token}


@app.post("/api/jobs/youtube", status_code=202)
def create_youtube_job(
    body: YoutubeJobRequest,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict:
    check_rate_limit(redis, get_client_ip(request))
    try:
        canonical_url, video_id = canonical_youtube_url(body.url)
    except AudioValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    settings = get_settings()
    raw_token = secrets.token_urlsafe(32)
    job = AudioJob(
        id=str(uuid.uuid4()),
        token_hash=token_digest(raw_token),
        filename=f"YouTube {video_id}",
        storage_path="",
        source_url=canonical_url,
        size_bytes=0,
        duration_seconds=0,
        status="queued",
        created_at=utc_now(),
        updated_at=utc_now(),
        expires_at=utc_now() + timedelta(hours=settings.job_ttl_hours),
    )
    db.add(job)
    db.commit()
    try:
        accepted = enqueue(redis, job.id, settings.max_active_jobs, settings.max_waiting_jobs)
    except Exception as error:
        db.delete(job)
        db.commit()
        logger.exception("Could not enqueue YouTube job")
        raise HTTPException(status_code=503, detail="The job queue is unavailable.") from error
    if not accepted:
        db.delete(job)
        db.commit()
        raise HTTPException(status_code=429, detail="The processing queue is full. Please try again later.")
    return {**job_payload(job, db, redis), "access_token": raw_token}


@app.get("/api/jobs/{job_id}")
def get_job(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict:
    token = request.headers.get("x-job-token", "")
    return job_payload(require_job(job_id, token, db), db, redis)


@app.post("/api/jobs/import", status_code=201)
async def import_project(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict:
    check_rate_limit(redis, get_client_ip(request))
    settings = get_settings()
    exports_root = settings.data_root / "exports"
    exports_root.mkdir(parents=True, exist_ok=True)
    upload_path = exports_root / f".project-import-{uuid.uuid4().hex}.zip"
    project_id = str(uuid.uuid4())
    staging_path = exports_root / f".project-import-{project_id}"
    installed_source: Path | None = None
    installed_stems: Path | None = None
    total_bytes = 0
    try:
        with upload_path.open("xb") as destination:
            while chunk := await file.read(1024 * 1024):
                total_bytes += len(chunk)
                if total_bytes > settings.max_project_bytes:
                    raise HTTPException(status_code=413, detail="Project file exceeds the allowed size.")
                destination.write(chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="The project file is empty.")
        try:
            imported = await run_in_threadpool(extract_project_archive, upload_path, staging_path, settings)
        except ProjectArchiveError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        upload_path_final = settings.data_root / "uploads" / f"{project_id}{Path(imported['source_path']).suffix}"
        stems_path_final = settings.data_root / "stems" / project_id
        upload_path_final.parent.mkdir(parents=True, exist_ok=True)
        stems_path_final.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(imported["source_path"]), upload_path_final)
        installed_source = upload_path_final
        shutil.move(str(imported["stems_path"]), stems_path_final)
        installed_stems = stems_path_final

        now = utc_now()
        raw_token = secrets.token_urlsafe(32)
        job = AudioJob(
            id=project_id,
            token_hash=token_digest(raw_token),
            filename=imported["filename"],
            storage_path=str(upload_path_final),
            source_url=None,
            size_bytes=upload_path_final.stat().st_size,
            duration_seconds=imported["duration_seconds"],
            progress=1.0,
            progress_stage="Complete",
            status="completed",
            stems_path=str(stems_path_final),
            created_at=now,
            completed_at=now,
            # Importing creates a fresh workflow, so give it the same retention
            # window as a newly submitted job rather than inheriting archive age.
            expires_at=now + timedelta(hours=settings.job_ttl_hours),
            updated_at=now,
        )
        db.add(job)
        db.commit()
        return {
            **job_payload(job),
            "access_token": raw_token,
            "project_settings": {
                "fine_tuning": imported["fine_tuning"],
                "sections": imported["sections"],
                "mixer_settings": imported["mixer_settings"],
            },
        }
    except HTTPException:
        db.rollback()
        if installed_source:
            installed_source.unlink(missing_ok=True)
        if installed_stems:
            shutil.rmtree(installed_stems, ignore_errors=True)
        raise
    except Exception as error:
        db.rollback()
        if installed_source:
            installed_source.unlink(missing_ok=True)
        if installed_stems:
            shutil.rmtree(installed_stems, ignore_errors=True)
        logger.exception("Could not store imported project")
        raise HTTPException(status_code=500, detail="Unable to store imported project.") from error
    finally:
        await file.close()
        upload_path.unlink(missing_ok=True)
        shutil.rmtree(staging_path, ignore_errors=True)


@app.post("/api/jobs/{job_id}/project")
async def export_project(
    job_id: str,
    body: ProjectExportRequest,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> FileResponse:
    check_rate_limit(redis, get_client_ip(request))
    token = request.headers.get("x-job-token", "")
    job = require_job(job_id, token, db)
    if job.status != "completed" or not job.stems_path:
        raise HTTPException(status_code=409, detail="Only completed workflows can be exported.")
    expiry = job.expires_at
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    remaining_seconds = (expiry - utc_now()).total_seconds()
    if remaining_seconds <= 0:
        raise HTTPException(status_code=410, detail="This workflow has expired.")

    settings = get_settings()
    if not job.storage_path and job.source_url:
        source = settings.data_root / "extracted" / job.id / "original.mp3"
        try:
            await run_in_threadpool(download_youtube_audio, job.source_url, source, settings.max_duration_seconds)
        except YoutubeAudioError as error:
            logger.warning("Could not restore the source audio for project %s: %s", job.id, error)
            raise HTTPException(status_code=502, detail="Could not retrieve the original audio for export.") from error
        job.storage_path = str(source)
        db.commit()
    if not job.storage_path:
        raise HTTPException(status_code=404, detail="Original audio is unavailable.")
    source_path = Path(job.storage_path).resolve()
    allowed_roots = [(settings.data_root / "uploads").resolve(), (settings.data_root / "extracted").resolve()]
    if not any(source_path.is_relative_to(root) for root in allowed_roots) or not source_path.is_file():
        raise HTTPException(status_code=404, detail="Original audio is unavailable.")

    stems_path = Path(job.stems_path).resolve()
    if not stems_path.is_relative_to((settings.data_root / "stems").resolve()):
        raise HTTPException(status_code=404, detail="Separated stems are unavailable.")
    try:
        project_size = source_path.stat().st_size + sum((stems_path / f"{name}.wav").stat().st_size for name in STEM_NAMES) + 64 * 1024
    except OSError as error:
        raise HTTPException(status_code=404, detail="Separated stems are unavailable.") from error
    if project_size > settings.max_project_bytes:
        raise HTTPException(status_code=413, detail="Project export exceeds the allowed size.")
    for section in body.sections:
        if section.end > job.duration_seconds:
            raise HTTPException(status_code=422, detail="A section extends beyond the source audio.")

    archive_dir = settings.data_root / "exports" / job.id
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / f"project-{uuid.uuid4().hex}.zip"
    try:
        await run_in_threadpool(
            build_project_archive,
            archive_path,
            source_path,
            stems_path,
            filename=job.filename,
            duration_seconds=job.duration_seconds,
            remaining_seconds=remaining_seconds,
            fine_tuning=body.fine_tuning,
            sections=[section.model_dump() for section in body.sections],
            mixer_settings=body.mixer_settings,
        )
    except ProjectArchiveError as error:
        archive_path.unlink(missing_ok=True)
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OSError as error:
        archive_path.unlink(missing_ok=True)
        logger.exception("Could not build project archive for %s", job_id)
        raise HTTPException(status_code=500, detail="Unable to export project.") from error
    if archive_path.stat().st_size > settings.max_project_bytes:
        archive_path.unlink(missing_ok=True)
        raise HTTPException(status_code=413, detail="Project export exceeds the allowed size.")

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(job.filename).stem).strip("._") or "audio-project"
    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=f"{safe_name}.greeshmam.zip",
        background=BackgroundTask(archive_path.unlink, missing_ok=True),
    )


@app.post("/api/jobs/{job_id}/reset-expiry")
def reset_job_expiry(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    token = request.headers.get("x-job-token", "")
    job = require_job(job_id, token, db)
    now = utc_now()
    expires_at = job.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        raise HTTPException(status_code=410, detail="This workflow has expired and can no longer be extended.")
    job.expires_at = now + timedelta(hours=get_settings().job_ttl_hours)
    db.commit()
    return {"expires_at": job.expires_at.isoformat()}


@app.get("/api/jobs/{job_id}/stems/{name}.wav")
def get_stem(
    job_id: str,
    name: str,
    request: Request,
    db: Session = Depends(get_db),
) -> FileResponse:
    token = request.headers.get("x-job-token", "")
    job = require_job(job_id, token, db)
    if job.status != "completed" or not job.stems_path:
        raise HTTPException(status_code=404, detail="Stem not found.")
    if name not in {"vocals", "drums", "bass", "guitar", "piano", "other"}:
        raise HTTPException(status_code=404, detail="Stem not found.")
    root = get_settings().data_root / "stems" / job_id
    path = (root / f"{name}.wav").resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise HTTPException(status_code=404, detail="Stem not found.")
    return FileResponse(path, media_type="audio/wav", filename=f"{name}.wav")


@app.get("/api/jobs/{job_id}/source")
async def get_job_source(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> FileResponse:
    token = request.headers.get("x-job-token", "")
    job = require_job(job_id, token, db)
    if job.status != "completed":
        raise HTTPException(status_code=404, detail="Original audio is unavailable.")
    if not job.storage_path and job.source_url:
        settings = get_settings()
        path = settings.data_root / "extracted" / job.id / "original.mp3"
        try:
            await run_in_threadpool(
                download_youtube_audio,
                job.source_url,
                path,
                settings.max_duration_seconds,
            )
        except YoutubeAudioError as error:
            logger.warning("Could not restore the source preview for job %s: %s", job.id, error)
            raise HTTPException(status_code=502, detail="Could not retrieve the original YouTube audio.") from error
        job.storage_path = str(path)
        db.commit()
    if not job.storage_path:
        raise HTTPException(status_code=404, detail="Original audio is unavailable.")
    path = Path(job.storage_path).resolve()
    allowed_roots = [
        (get_settings().data_root / "uploads").resolve(),
        (get_settings().data_root / "extracted").resolve(),
    ]
    if not any(path.is_relative_to(root) for root in allowed_roots) or not path.is_file():
        raise HTTPException(status_code=404, detail="Original audio is unavailable.")
    media_type = "audio/wav" if path.suffix.lower() == ".wav" else mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type)


@app.get("/api/jobs/{job_id}/previews/{name}.mp3")
async def get_job_preview(
    job_id: str,
    name: str,
    request: Request,
    db: Session = Depends(get_db),
) -> FileResponse:
    token = request.headers.get("x-job-token", "")
    job = require_job(job_id, token, db)
    if job.status != "completed" or not job.stems_path or name not in {"original", *STEM_NAMES}:
        raise HTTPException(status_code=404, detail="Preview audio is unavailable.")

    settings = get_settings()
    stems_root = Path(job.stems_path).resolve()
    if not stems_root.is_relative_to((settings.data_root / "stems").resolve()):
        raise HTTPException(status_code=404, detail="Preview audio is unavailable.")
    if name == "original":
        if not job.storage_path and job.source_url:
            source = settings.data_root / "extracted" / job.id / "original.mp3"
            try:
                await run_in_threadpool(download_youtube_audio, job.source_url, source, settings.max_duration_seconds)
            except YoutubeAudioError as error:
                raise HTTPException(status_code=502, detail="Could not retrieve the original audio preview.") from error
            job.storage_path = str(source)
            db.commit()
        if not job.storage_path:
            raise HTTPException(status_code=404, detail="Original audio is unavailable.")
        source_path = Path(job.storage_path).resolve()
        allowed_roots = [(settings.data_root / "uploads").resolve(), (settings.data_root / "extracted").resolve()]
        if not any(source_path.is_relative_to(root) for root in allowed_roots) or not source_path.is_file():
            raise HTTPException(status_code=404, detail="Original audio is unavailable.")
    else:
        source_path = (stems_root / f"{name}.wav").resolve()
        if not source_path.is_relative_to(stems_root) or not source_path.is_file():
            raise HTTPException(status_code=404, detail="Preview audio is unavailable.")

    preview_path = (stems_root / f"preview-{name}.mp3").resolve()
    if not preview_path.is_relative_to(stems_root):
        raise HTTPException(status_code=404, detail="Preview audio is unavailable.")
    if not preview_path.is_file():
        async with PREVIEW_GENERATION_LOCK:
            if not preview_path.is_file():
                try:
                    await run_in_threadpool(create_preview_audio, source_path, preview_path)
                except PreviewAudioError as error:
                    logger.warning("Could not prepare %s preview for job %s: %s", name, job_id, error)
                    raise HTTPException(status_code=503, detail="Could not prepare browser preview audio.") from error
    return FileResponse(
        preview_path,
        media_type="audio/mpeg",
        filename=f"{name}-preview.mp3",
        headers={"Cache-Control": "private, max-age=86400", "Vary": "X-Job-Token"},
    )


@app.post("/api/jobs/{job_id}/mix")
async def mix_job(
    job_id: str,
    body: MixRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> FileResponse:
    token = request.headers.get("x-job-token", "")
    job = require_job(job_id, token, db)
    db.add(ExportRecord(id=str(uuid.uuid4()), job_id=job.id))
    db.commit()
    if job.status != "completed" or not job.stems_path:
        raise HTTPException(status_code=409, detail="Audio separation is not complete.")
    if body.format not in {"wav", "mp3", "flac"}:
        raise HTTPException(status_code=422, detail="Format must be wav, mp3, or flac.")
    if len(set(body.stems)) != len(body.stems) or any(name not in STEM_NAMES for name in body.stems):
        raise HTTPException(status_code=422, detail="Choose valid, unique stems.")
    if len(body.stems) != len(body.gains) or any(not 0 <= gain <= 1.5 for gain in body.gains):
        raise HTTPException(status_code=422, detail="Each stem needs a volume between 0% and 150%.")
    original_path = None
    for item in body.original_ranges:
        if item.end > job.duration_seconds:
            raise HTTPException(status_code=422, detail="Fine tuning ranges must be within the song duration.")
    if body.original_ranges:
        allowed_roots = [
            (get_settings().data_root / "uploads").resolve(),
            (get_settings().data_root / "extracted").resolve(),
        ]
        original_path = Path(job.storage_path).resolve()
        if not any(original_path.is_relative_to(root) for root in allowed_roots) or not original_path.is_file():
            raise HTTPException(status_code=404, detail="The original audio is no longer available for fine tuning.")

    stems_root = Path(job.stems_path).resolve()
    if not stems_root.is_relative_to((get_settings().data_root / "stems").resolve()):
        raise HTTPException(status_code=404, detail="Job not found.")
    inputs = []
    for name in body.stems:
        path = (stems_root / f"{name}.wav").resolve()
        if not path.is_relative_to(stems_root) or not path.is_file():
            raise HTTPException(status_code=404, detail="A requested stem is unavailable.")
        inputs.append(path)

    cue_path = Path(__file__).resolve().parent.parent / "start.mp3"
    cue_duration = 0.0
    if body.start_cue:
        if not cue_path.is_file():
            raise HTTPException(status_code=503, detail="The start cue is unavailable for export.")
        try:
            probe = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(cue_path),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            probe_out, _ = await asyncio.wait_for(probe.communicate(), timeout=15)
            cue_duration = float(probe_out.decode().strip())
        except (OSError, TimeoutError, ValueError) as error:
            raise HTTPException(status_code=503, detail="The start cue could not be prepared for export.") from error
        if probe.returncode != 0 or not math.isfinite(cue_duration) or cue_duration <= 0:
            raise HTTPException(status_code=503, detail="The start cue could not be prepared for export.")
        if body.start_cue_offset < -cue_duration:
            raise HTTPException(status_code=422, detail="Start cue offset cannot exceed the cue duration.")

    output = get_settings().data_root / "exports" / job_id / f"mix-{uuid.uuid4().hex}.{body.format}"
    output.parent.mkdir(parents=True, exist_ok=True)
    stem_filters = ";".join(
        f"[{index}:a]volume={gain:.6f}[a{index}]" for index, gain in enumerate(body.gains)
    )
    stem_labels = "".join(f"[a{index}]" for index in range(len(inputs)))
    stem_filters += f";{stem_labels}amix=inputs={len(inputs)}:duration=longest:normalize=0[stem_mix]"
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    for path in inputs:
        command.extend(["-i", str(path)])
    filters = stem_filters
    if original_path:
        command.extend(["-i", str(original_path)])
        original_index = len(inputs)
        enabled_ranges = "+".join(
            f"between(t,{item.start:.3f},{item.end:.3f})" for item in body.original_ranges
        )
        target_selection = f"not({enabled_ranges})"
        analysis_graph = f"{stem_filters};[stem_mix]aselect='{target_selection}',volumedetect[analysis]"
        analysis_command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info"]
        for path in inputs:
            analysis_command.extend(["-i", str(path)])
        analysis_command.extend([
            "-filter_complex", analysis_graph, "-map", "[analysis]", "-f", "null", "-",
        ])
        original_analysis = [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info",
            "-i", str(original_path), "-af", f"aselect='{enabled_ranges}',volumedetect",
            "-f", "null", "-",
        ]
        original_gain = 1.0
        try:
            stem_level = await measure_average_volume(analysis_command)
            if stem_level is None:
                # If the selected ranges cover the whole source, compare against the full stem mix.
                filter_index = analysis_command.index("-filter_complex") + 1
                analysis_command[filter_index] = f"{stem_filters};[stem_mix]aselect='1',volumedetect[analysis]"
                stem_level = await measure_average_volume(analysis_command)
            original_level = await measure_average_volume(original_analysis)
            if stem_level is not None and original_level is not None:
                original_gain = min(4.0, max(0.01, 10 ** ((stem_level - original_level) / 20)))
        except (OSError, TimeoutError) as error:
            logger.warning("Could not match original audio level for job %s: %s", job_id, error)

        # Replace the stem mix inside selected ranges. Match the original's average
        # level to the active stem mix outside them to avoid a loudness jump.
        filters += f";[stem_mix]volume=0:enable='{enabled_ranges}'[stems]"
        filters += f";[{original_index}:a]volume={original_gain:.6f},volume=0:enable='not({enabled_ranges})'[original]"
        filters += ";[stems][original]amix=inputs=2:duration=longest:normalize=0[mix]"
    else:
        filters += ";[stem_mix]anull[mix]"
    if body.start_cue:
        command.extend(["-i", str(cue_path)])
        cue_index = len(inputs) + (1 if original_path else 0)
        mix_start = max(0.0, cue_duration + body.start_cue_offset)
        filters += f";[mix]adelay={round(mix_start * 1000)}:all=1[delayed_mix]"
        filters += f";[{cue_index}:a][delayed_mix]amix=inputs=2:duration=longest:normalize=0[export_mix]"
        export_map = "[export_mix]"
    else:
        export_map = "[mix]"
    command.extend(["-filter_complex", filters, "-map", export_map])
    if body.format == "wav":
        command.extend(["-c:a", "pcm_s16le"])
    elif body.format == "mp3":
        command.extend(["-c:a", "libmp3lame", "-q:a", "2"])
    else:
        command.extend(["-c:a", "flac"])
    command.append(str(output))

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=3600)
    except TimeoutError as error:
        process.kill()
        await process.wait()
        output.unlink(missing_ok=True)
        raise HTTPException(status_code=504, detail="Audio export timed out.") from error
    except OSError as error:
        output.unlink(missing_ok=True)
        raise HTTPException(status_code=503, detail="Audio export could not be completed.") from error
    if process.returncode != 0:
        output.unlink(missing_ok=True)
        logger.warning("Mix export failed for job %s: %s", job_id, (stderr or b"").decode("utf-8", "replace")[-1000:])
        raise HTTPException(status_code=500, detail="Audio export failed.")

    download_filename = mix_download_filename(job, body.format)
    return FileResponse(
        output,
        media_type={"wav": "audio/wav", "mp3": "audio/mpeg", "flac": "audio/flac"}[body.format],
        filename=download_filename,
        headers={"X-Export-Filename": download_filename},
        background=BackgroundTask(lambda: output.unlink(missing_ok=True)),
    )


@app.get("/api/jobs/{job_id}/events")
async def job_events(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> StreamingResponse:
    token = request.headers.get("x-job-token", "")
    require_job(job_id, token, db)

    async def stream():
        last_payload = None
        for _ in range(60):
            if await request.is_disconnected():
                break
            db.expire_all()
            job = db.get(AudioJob, job_id)
            if job is None or not hmac.compare_digest(job.token_hash, token_digest(token)):
                break
            payload = job_payload(job, db, redis)
            if payload != last_payload:
                import json

                yield f"data: {json.dumps(payload)}\n\n"
                last_payload = payload
            if job.status in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
