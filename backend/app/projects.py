import json
import math
import re
import wave
import zipfile
import zlib
from pathlib import Path, PurePosixPath, PureWindowsPath

from app.audio import AudioValidationError, inspect_audio_file, validate_extension

PROJECT_FORMAT = "greeshmam-lab-project"
PROJECT_VERSION = 1
STEM_NAMES = ("vocals", "drums", "bass", "guitar", "piano", "other")
MANIFEST_NAME = "manifest.json"
MAX_MANIFEST_BYTES = 64 * 1024


class ProjectArchiveError(ValueError):
    pass


def safe_project_settings(value: object) -> dict:
    if not isinstance(value, dict):
        raise ProjectArchiveError("Project mixer settings are invalid.")
    tracks = value.get("tracks", {})
    if not isinstance(tracks, dict):
        raise ProjectArchiveError("Project track settings are invalid.")
    normalized_tracks = {}
    for name in STEM_NAMES:
        track = tracks.get(name, {})
        if not isinstance(track, dict):
            raise ProjectArchiveError("Project track settings are invalid.")
        gain = track.get("gain", 100)
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain) or not 0 <= gain <= 150:
            raise ProjectArchiveError("Project track volume is invalid.")
        enabled = track.get("enabled", True)
        muted = track.get("muted", False)
        if not isinstance(enabled, bool) or not isinstance(muted, bool):
            raise ProjectArchiveError("Project track settings are invalid.")
        normalized_tracks[name] = {"enabled": enabled, "gain": float(gain), "muted": muted}

    solo = value.get("solo")
    if solo is not None and (not isinstance(solo, str) or solo not in STEM_NAMES):
        raise ProjectArchiveError("Project solo track is invalid.")
    start_cue_enabled = value.get("start_cue_enabled", False)
    if not isinstance(start_cue_enabled, bool):
        raise ProjectArchiveError("Project start cue setting is invalid.")
    start_cue_offset = value.get("start_cue_offset", 0)
    if isinstance(start_cue_offset, bool) or not isinstance(start_cue_offset, (int, float)) or not math.isfinite(start_cue_offset) or not -30 <= start_cue_offset <= 600:
        raise ProjectArchiveError("Project start cue offset is invalid.")
    output_format = value.get("format", "mp3")
    if not isinstance(output_format, str) or output_format not in {"mp3", "wav", "flac"}:
        raise ProjectArchiveError("Project output format is invalid.")
    return {
        "tracks": normalized_tracks,
        "solo": solo,
        "start_cue_enabled": start_cue_enabled,
        "start_cue_offset": float(start_cue_offset),
        "format": output_format,
    }


def build_project_archive(
    archive_path: Path,
    source_path: Path,
    stems_path: Path,
    *,
    filename: str,
    duration_seconds: float,
    remaining_seconds: float,
    fine_tuning: bool,
    sections: list[dict],
    mixer_settings: dict,
) -> None:
    source_extension = validate_extension(f"original{source_path.suffix}")
    manifest = {
        "format": PROJECT_FORMAT,
        "version": PROJECT_VERSION,
        "workflow": {
            "filename": re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", filename).strip(" .")[:255] or "audio",
            "duration_seconds": duration_seconds,
            "remaining_seconds": remaining_seconds,
        },
        "mixer": {
            "fine_tuning": fine_tuning,
            "sections": sections,
            "settings": safe_project_settings(mixer_settings),
        },
        "files": {
            "source": f"source/original{source_extension}",
            "stems": {name: f"stems/{name}.wav" for name in STEM_NAMES},
        },
    }
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
        archive.write(source_path, manifest["files"]["source"])
        for name in STEM_NAMES:
            stem = (stems_path / f"{name}.wav").resolve()
            if not stem.is_relative_to(stems_path.resolve()) or not stem.is_file():
                raise ProjectArchiveError(f"The {name} stem is unavailable.")
            archive.write(stem, manifest["files"]["stems"][name])


def _safe_member_name(name: str) -> bool:
    posix = PurePosixPath(name)
    windows = PureWindowsPath(name)
    return (
        not posix.is_absolute()
        and not windows.is_absolute()
        and ".." not in posix.parts
        and ".." not in windows.parts
        and "\\" not in name
    )


def _copy_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, destination: Path, max_bytes: int) -> None:
    total = 0
    with archive.open(member, "r") as source, destination.open("xb") as target:
        while chunk := source.read(1024 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise ProjectArchiveError("Project archive exceeds the allowed size.")
            target.write(chunk)
    if total != member.file_size:
        raise ProjectArchiveError("Project archive is incomplete.")


def extract_project_archive(archive_path: Path, staging_path: Path, settings) -> dict:
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            members = archive.infolist()
            if len(members) != 8 or len({item.filename for item in members}) != len(members):
                raise ProjectArchiveError("Project archive has an invalid file list.")
            if any(not _safe_member_name(item.filename) or item.is_dir() for item in members):
                raise ProjectArchiveError("Project archive contains an unsafe path.")
            if any(item.flag_bits & 1 or item.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED} for item in members):
                raise ProjectArchiveError("Project archive uses unsupported compression.")
            if any(item.file_size < 0 for item in members) or sum(item.file_size for item in members) > settings.max_project_bytes:
                raise ProjectArchiveError("Project archive exceeds the allowed size.")
            manifest_member = next((item for item in members if item.filename == MANIFEST_NAME), None)
            if manifest_member is None or manifest_member.file_size > MAX_MANIFEST_BYTES:
                raise ProjectArchiveError("Project manifest is missing or too large.")
            manifest = json.loads(archive.read(manifest_member))
            if not isinstance(manifest, dict) or manifest.get("format") != PROJECT_FORMAT or isinstance(manifest.get("version"), bool) or manifest.get("version") != PROJECT_VERSION:
                raise ProjectArchiveError("This project file version is not supported.")

            workflow = manifest.get("workflow")
            files = manifest.get("files")
            mixer = manifest.get("mixer")
            if not isinstance(workflow, dict) or not isinstance(files, dict) or not isinstance(mixer, dict):
                raise ProjectArchiveError("Project manifest is incomplete.")
            filename = workflow.get("filename")
            if not isinstance(filename, str) or len(filename) > 255 or Path(filename).name != filename or PureWindowsPath(filename).name != filename:
                raise ProjectArchiveError("Project audio filename is invalid.")
            source_member = files.get("source")
            if not isinstance(source_member, str) or not source_member.startswith("source/original"):
                raise ProjectArchiveError("Project source file is invalid.")
            source_extension = Path(source_member).suffix.lower()
            try:
                validate_extension(f"original{source_extension}")
            except AudioValidationError as error:
                raise ProjectArchiveError("Project audio format is not supported.") from error
            if source_member != f"source/original{source_extension}":
                raise ProjectArchiveError("Project source file is invalid.")
            stem_members = {name: f"stems/{name}.wav" for name in STEM_NAMES}
            if files.get("stems") != stem_members:
                raise ProjectArchiveError("Project stem list is invalid.")
            expected_members = {MANIFEST_NAME, source_member, *stem_members.values()}
            if {item.filename for item in members} != expected_members:
                raise ProjectArchiveError("Project archive is missing required audio files.")

            remaining = workflow.get("remaining_seconds")
            max_remaining = settings.job_ttl_hours * 3600
            if isinstance(remaining, bool) or not isinstance(remaining, (int, float)) or not math.isfinite(remaining) or not 0 < remaining <= max_remaining:
                raise ProjectArchiveError("This project has expired or has an invalid remaining time.")
            fine_tuning = mixer.get("fine_tuning", False)
            if not isinstance(fine_tuning, bool):
                raise ProjectArchiveError("Project section settings are invalid.")
            sections = mixer.get("sections", [])
            if not isinstance(sections, list) or len(sections) > 50:
                raise ProjectArchiveError("Project sections are invalid.")
            normalized_sections = []
            for section in sections:
                if not isinstance(section, dict):
                    raise ProjectArchiveError("Project sections are invalid.")
                start, end = section.get("start"), section.get("end")
                if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in (start, end)) or start < 0 or end <= start:
                    raise ProjectArchiveError("Project sections contain an invalid time range.")
                normalized_sections.append({"start": float(start), "end": float(end)})
            mixer_settings = safe_project_settings(mixer.get("settings", {}))

            staging_path.mkdir(parents=True, exist_ok=False)
            source_path = staging_path / f"source{source_extension}"
            _copy_member(archive, next(item for item in members if item.filename == source_member), source_path, settings.max_upload_bytes)
            try:
                duration = inspect_audio_file(source_path)
            except AudioValidationError as error:
                raise ProjectArchiveError("Project source audio is not readable.") from error
            if duration > settings.max_duration_seconds:
                raise ProjectArchiveError("Project audio exceeds the allowed duration.")
            if any(section["end"] > duration for section in normalized_sections):
                raise ProjectArchiveError("A project section extends beyond the source audio.")
            stems_path = staging_path / "stems"
            stems_path.mkdir()
            for name, member_name in stem_members.items():
                stem_path = stems_path / f"{name}.wav"
                member = next(item for item in members if item.filename == member_name)
                _copy_member(archive, member, stem_path, settings.max_project_bytes)
                try:
                    with wave.open(str(stem_path), "rb") as stem_audio:
                        if stem_audio.getnframes() <= 0 or stem_audio.getframerate() <= 0 or stem_audio.getnchannels() not in {1, 2}:
                            raise ProjectArchiveError(f"The {name} stem is invalid.")
                        stem_duration = stem_audio.getnframes() / stem_audio.getframerate()
                        if stem_duration > settings.max_duration_seconds + 1:
                            raise ProjectArchiveError(f"The {name} stem exceeds the allowed duration.")
                        if abs(stem_duration - duration) > 1.5:
                            raise ProjectArchiveError(f"The {name} stem does not align with the source audio.")
                except (OSError, EOFError, wave.Error) as error:
                    raise ProjectArchiveError(f"The {name} stem is not a readable WAV file.") from error
    except ProjectArchiveError:
        raise
    except (OSError, UnicodeDecodeError, zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, json.JSONDecodeError, KeyError, StopIteration, TypeError, ValueError, OverflowError, zlib.error) as error:
        raise ProjectArchiveError("Project file is invalid or damaged.") from error

    return {
        "filename": filename,
        "duration_seconds": duration,
        "remaining_seconds": float(remaining),
        "fine_tuning": fine_tuning,
        "sections": normalized_sections,
        "mixer_settings": mixer_settings,
        "source_path": source_path,
        "stems_path": stems_path,
    }
