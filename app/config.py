"""Single manual task for the M1 slice. All inputs go through Task.parse."""
import hashlib
import os
import re
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Annotated, Iterable, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import tomlkit
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_serializer


class Invalid(ValueError):
    pass


class UnsupportedRetry(Invalid):
    pass


Folder = Annotated[str, Field(max_length=64, pattern=r'^[\w-](?:[\w .-]*[\w-])?$')]
Pattern = Annotated[str, Field(min_length=1, max_length=255, pattern=r'^[^/\\\x00-\x1f-][^/\\\x00-\x1f]*$')]


def _midnight_utc(day: date, zone: str) -> datetime:
    try:
        tz = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError('unknown time zone') from None
    local = datetime.combine(day, time.min, tz)
    utc = local.astimezone(timezone.utc)
    if utc.astimezone(tz) != local or local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError('missing or ambiguous midnight')
    return utc


def date_window_bounds(
    created_after: str | None,
    created_before: str | None,
    date_timezone: str | None = None,
) -> tuple[str | None, str | None]:
    """Convert inclusive YYYY-MM-DD bounds to UTC ISO-8601 skip bounds.

    Returns (skip_created_before_iso, skip_created_after_iso).
    """
    zone = date_timezone or 'Asia/Shanghai'
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise Invalid from None
    first = last = None
    try:
        if created_after is not None:
            first = date.fromisoformat(created_after)
        if created_before is not None:
            last = date.fromisoformat(created_before)
        if first is not None and last is not None and first > last:
            raise ValueError('invalid date range')
        if last == date.max:
            raise ValueError('invalid date range')
        start = _midnight_utc(first, zone).isoformat() if first is not None else None
        stop = (_midnight_utc(last + timedelta(days=1), zone) - timedelta(microseconds=1)).isoformat() if last is not None else None
        return start, stop
    except ValueError:
        raise Invalid from None


class AdvancedSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    size: Literal['original', 'medium', 'thumb', 'adjusted', 'alternative'] | None = None
    live_photo_size: Literal['original', 'adjusted', 'medium', 'thumb'] | None = None
    force_size: bool = False
    align_raw: Literal['as-is', 'original', 'alternative'] | None = None
    skip_photos: bool = False
    skip_live_photos: bool = False
    skip_screenshots: bool = False
    adp_web_access: bool = False
    recent: int | None = Field(default=None, ge=1, le=2147483647)
    folder_structure: Literal['none', '{:%Y}', '{:%Y/%m}', '{:%Y/%m/%d}', '{:%Y/%Y-%m}'] | None = None
    file_match_policy: Literal['name-id7', 'name-size-dedup-with-suffix'] | None = None
    live_photo_directory: Folder | None = None
    screenshot_directory: Folder | None = None
    video_directory: Folder | None = None
    xmp_sidecar: bool = False
    set_exif_datetime: bool = False
    keep_unicode_in_filenames: bool = False
    live_photo_mov_filename_policy: Literal['suffix', 'original'] | None = None
    exclude_filename: list[Pattern] = Field(default_factory=list, max_length=100)
    temp_suffix: Literal['.part', '.partial', '.download'] | None = None
    until_found: int | None = Field(default=None, ge=1, le=2147483647)
    use_os_locale: bool = False
    created_after: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    created_before: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    date_timezone: str | None = Field(default=None, min_length=1, max_length=64)
    archive_timezone: str | None = Field(default=None, min_length=1, max_length=64)
    library: str | None = Field(default=None, min_length=1, max_length=128)
    albums: list[str] = Field(default_factory=list, max_length=50)
    preserve_original_jpeg_extension: bool = False
    mfa_no_auto_push: bool = False
    # Opt-in destructive options (explicit user double-confirmation required in UI)
    auto_delete: bool = False
    prune_orphans: bool = False
    prune_orphans_adopt_existing: bool = False
    delete_after_download: bool = False
    keep_icloud_recent_days: int | None = Field(default=None, ge=0, le=36500)
    delete_list: str | None = Field(default=None, min_length=1, max_length=255)
    delete_list_allow_undated: bool = False
    delete_list_max: int | None = Field(default=None, ge=1, le=100000)

    @field_validator('delete_list')
    @classmethod
    def valid_delete_list(cls, value):
        if value is not None:
            if (value != value.strip() or value.startswith('-') or '..' in value
                    or '/' in value or '\\' in value or not value.isprintable()
                    or any(ord(c) < 32 for c in value)):
                raise ValueError('invalid delete_list')
        return value

    def has_destructive(self) -> bool:
        return self.auto_delete or self.cleanup_requires_xmp()

    def cleanup_requires_xmp(self) -> bool:
        return bool(
            self.prune_orphans
            or self.prune_orphans_adopt_existing
            or self.delete_after_download
            or self.keep_icloud_recent_days is not None
            or self.delete_list is not None
            or self.delete_list_allow_undated
            or self.delete_list_max is not None
        )

    @field_validator('date_timezone', 'archive_timezone')
    @classmethod
    def valid_zone(cls, value):
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                raise ValueError('unknown time zone') from None
        return value

    @field_validator('library')
    @classmethod
    def valid_library(cls, value):
        if value is not None:
            if value != value.strip() or not value.isprintable() or value.startswith('-'):
                raise ValueError('invalid library')
        return value

    @field_validator('albums')
    @classmethod
    def valid_albums(cls, values):
        seen = set()
        for name in values:
            if (not isinstance(name, str) or not name or len(name) > 128
                    or name != name.strip() or not name.isprintable() or name.startswith('-')):
                raise ValueError('invalid album')
            if name in seen:
                raise ValueError('duplicate album')
            seen.add(name)
        return values

    def has_overrides(self) -> bool:
        return bool(self.model_dump(exclude_defaults=True))


def _bounded_retry_available() -> bool:
    base_py = Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'base.py'
    try:
        return base_py.is_file() and 'PHOTOJETTY_RETRY_FD' in base_py.read_text(encoding='utf-8')
    except OSError:
        return False


BOUNDED_RETRY_AVAILABLE = _bounded_retry_available()


def _jpeg_patch_available() -> bool:
    cli_py = Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'cli.py'
    try:
        return cli_py.is_file() and '--preserve-original-jpeg-extension' in cli_py.read_text(encoding='utf-8')
    except OSError:
        return False


JPEG_PATCH_AVAILABLE = _jpeg_patch_available()


def folder_key(folder):
    return unicodedata.normalize('NFC',folder).casefold()


def task_files(root):
    for path in sorted(root.iterdir()):
        match=re.fullmatch(r'task-([0-9a-f]{32})\.toml',path.name)
        if match:
            yield match[1],path


class Conflict(Exception):
    pass


class Task(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    archive_root: str | None = Field(default=None, pattern=r'^ext-[0-9a-f]{12}$')
    email: str = Field(max_length=254, pattern=r'^[a-zA-Z0-9_+.%-]+@[a-zA-Z0-9.-]+$')
    region: Literal['com', 'cn']
    folder: str = Field(min_length=1, max_length=64)
    videos: bool
    bounded_retry: bool = False
    advanced: AdvancedSettings | None = None

    @field_validator('display_name')
    @classmethod
    def valid_display_name(cls, value):
        if value is not None:
            cleaned = value.strip()
            if not cleaned or cleaned != value or not cleaned.isprintable():
                raise ValueError('invalid task name')
            return cleaned
        return value

    @model_serializer(mode='wrap')
    def serialize_task(self, handler):
        values = handler(self)
        if values.get('display_name') is None:
            values.pop('display_name', None)
        if values.get('archive_root') is None:
            values.pop('archive_root', None)
        if 'bounded_retry' not in self.model_fields_set:
            values.pop('bounded_retry', None)
        if self.advanced is None or not self.advanced.has_overrides():
            values.pop('advanced', None)
        else:
            values['advanced'] = self.advanced.model_dump(exclude_defaults=True)
        return values

    @property
    def identity(self):
        # The ID is a deterministic namespace, never an authorization token.
        import uuid
        return uuid.uuid5(uuid.NAMESPACE_URL, f'photojetty:{self.region}:{self.email}').hex

    @classmethod
    def parse(cls, values):
        try:
            task = cls.model_validate(values)
        except ValidationError:
            raise Invalid from None
        if task.bounded_retry and not BOUNDED_RETRY_AVAILABLE:
            raise UnsupportedRetry
        if task.email.startswith('-'):
            raise Invalid
        if task.folder != '.':
            if not re.fullmatch(r'[\w-][\w .-]*', task.folder):
                raise Invalid
            if task.folder.endswith((' ', '.')):
                raise Invalid
        if any(folder_key(f).startswith('trial-') for f in task_folders(task)):
            raise Invalid
        adv = task.advanced
        if adv is not None:
            if adv.preserve_original_jpeg_extension and not JPEG_PATCH_AVAILABLE:
                raise Invalid
            cloud_delete = bool(
                adv.delete_after_download
                or adv.keep_icloud_recent_days is not None
                or adv.delete_list is not None
            )
            if adv.auto_delete and cloud_delete:
                raise Invalid
            if adv.prune_orphans and cloud_delete:
                raise Invalid
            if adv.delete_after_download and adv.keep_icloud_recent_days is not None:
                raise Invalid
            if adv.delete_list is not None and (
                adv.delete_after_download or adv.keep_icloud_recent_days is not None
            ):
                raise Invalid
            if not task.videos:
                if adv.skip_photos:
                    raise Invalid
                if any((adv.live_photo_size is not None,
                        adv.live_photo_directory is not None,
                        adv.live_photo_mov_filename_policy is not None,
                        adv.video_directory is not None)):
                    raise Invalid
            folders = task_folders(task)
            if len({folder_key(f) for f in folders}) != len(folders):
                raise Invalid
            if adv.created_after is not None or adv.created_before is not None or adv.date_timezone is not None:
                date_window_bounds(adv.created_after, adv.created_before, adv.date_timezone)
        return task


def quarantine_problem(task):
    """Also validate readable legacy tasks without modifying their configuration."""
    a = task.advanced if task else None
    if not a or not (a.prune_orphans or a.prune_orphans_adopt_existing):
        return None
    if not a.prune_orphans:
        return 'prune_orphans_adopt_existing 需要启用 prune_orphans。'
    if a.library in (None, 'PrimarySync'):
        return 'prune_orphans 需要明确选择共享图库（library），不能使用默认图库。'
    for key in ('live_photo_directory', 'screenshot_directory', 'video_directory'):
        if getattr(a, key):
            return f'prune_orphans 不支持分流目录 {key}。'
    if a.prune_orphans_adopt_existing:
        required = {'folder_structure': ('none',), 'size': (None, 'original'),
                    'live_photo_size': (None, 'original'), 'skip_live_photos': (False,),
                    'align_raw': (None, 'as-is'), 'file_match_policy': (None, 'name-size-dedup-with-suffix'),
                    'live_photo_mov_filename_policy': (None, 'suffix')}
        if not task.videos:
            return 'prune_orphans_adopt_existing 要求包含视频与实况照片。'
        for key, allowed in required.items():
            if getattr(a, key) not in allowed:
                return f'prune_orphans_adopt_existing 要求 {key} = {allowed[-1]}。'
    return None


def task_folders(task: Task) -> tuple[str, ...]:
    """Return the main folder plus any configured split media directories."""
    folders = [task.folder]
    adv = task.advanced
    if adv is not None:
        for attr in ('live_photo_directory', 'screenshot_directory', 'video_directory'):
            value = getattr(adv, attr)
            if value is not None:
                folders.append(value)
    return tuple(folders)


def folders_overlap(
    root_a: str | None,
    folders_a: Iterable[str],
    root_b: str | None,
    folders_b: Iterable[str],
) -> bool:
    """Return True if two tasks share or nest within the same archive root."""
    if (root_a or 'default') != (root_b or 'default'):
        return False
    keys_a = {folder_key(f) for f in folders_a}
    keys_b = {folder_key(f) for f in folders_b}
    if '.' in keys_a or '.' in keys_b:
        return True
    return bool(keys_a & keys_b)


@dataclass(frozen=True)
class Snapshot:
    version: str
    task: BaseModel | None
    repair: bool = False
    unsupported_retry: bool = False


class Config:
    def __init__(self, path: Path, schema=Task):
        self.schema = schema
        self.path = path
        self.lock = threading.RLock()

    def read(self):
        with self.lock:
            if self.path.is_symlink():
                return Snapshot('unsafe', None, True)
            try:
                raw = self.path.read_bytes()
            except FileNotFoundError:
                return Snapshot('new', None)
            except OSError:
                return Snapshot('unreadable', None, True)
            version = hashlib.sha256(raw).hexdigest()
            try:
                values = tomlkit.parse(raw.decode()).unwrap()
                return Snapshot(version, self.schema.parse(values))
            except UnsupportedRetry:
                return Snapshot(version, None, repair=True, unsupported_retry=True)
            except (ValueError, tomlkit.exceptions.TOMLKitError, RecursionError):
                return Snapshot(version, None, True)

    def save(self, values, version):
        task = self.schema.parse(values)
        with self.lock:
            current = self.read()
            if current.repair:
                raise Invalid
            if current.version != version:
                raise Conflict
            document = (tomlkit.parse(self.path.read_text()) if current.task
                        else tomlkit.document())
            values = task.model_dump()
            if isinstance(task, Task) and 'bounded_retry' in document:
                values['bounded_retry'] = task.bounded_retry
            if 'advanced' in document and 'advanced' not in values:
                del document['advanced']
            if 'display_name' in document and 'display_name' not in values:
                del document['display_name']
            if 'archive_root' in document and 'archive_root' not in values:
                del document['archive_root']
            for key, value in values.items():
                # Keep table comments and remove obsolete fields on mode changes.
                if isinstance(value,dict) and key in document:
                    table = document[key]
                    for obsolete in table.keys() - value.keys():
                        del table[obsolete]
                    table.update(value)
                else:
                    document[key] = value
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                temp = Path(f.name)
                try:
                    f.write(tomlkit.dumps(document).encode())
                    f.flush()
                    os.fsync(f.fileno())
                    if self.read().version != version:
                        raise Conflict
                    os.replace(temp, self.path)
                finally:
                    temp.unlink(missing_ok=True)
            return self.read()
