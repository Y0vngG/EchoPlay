"""Pause and resume large Bilibili import previews with SQLite checkpoints."""

from contextlib import closing
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from math import ceil
import sqlite3
from threading import Lock
from time import time
from urllib.error import HTTPError

from echoplay.services.bilibili import BilibiliError, SEARCH_VERIFICATION_MESSAGE
from echoplay.services.playlist_import import (
    BiliFavoriteFolder, _check_cancelled, _favorite_paused, prepare_bili_favorite_import,
    prepare_playlist_import,
)


_IMPORT_LOCK = Lock()
_SONG_INTERVAL = 1.5
_SEARCH_INTERVAL = 3.0
_DETAIL_INTERVAL = 0.5
_BACKOFF_SECONDS = (120, 300, 900)


@dataclass(frozen=True)
class ImportSource:
    kind: str
    text: str = ""
    folders: tuple[BiliFavoriteFolder, ...] = ()

    @property
    def key(self):
        value = (self.kind, self.text, sorted(folder.id for folder in self.folders))
        return sha256(json.dumps(value, ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ImportProgress:
    completed: int
    total: int
    message: str


@dataclass(frozen=True)
class ImportOutcome:
    preview: object | None
    progress: ImportProgress


def _open_database(path):
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _create_tables(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, source TEXT NOT NULL, input TEXT NOT NULL, updated REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS job_data (
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (job_id, key)
        );
        CREATE TABLE IF NOT EXISTS pacing (
            key TEXT PRIMARY KEY, value REAL NOT NULL
        );
    """)


def latest_import_source(path, source):
    if not path.is_file():
        return None
    with closing(_open_database(path)) as connection:
        _create_tables(connection)
        row = connection.execute(
            "SELECT input FROM jobs WHERE source = ? ORDER BY updated DESC LIMIT 1", (source,),
        ).fetchone()
    if row is None:
        return None
    data = json.loads(row[0])
    return ImportSource(data["kind"], data["text"], tuple(BiliFavoriteFolder(**folder) for folder in data["folders"]))


def finish_import_job(path, job_id):
    with closing(_open_database(path)) as connection, connection:
        connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


def _retry_after(error):
    cause = error.__cause__ or error
    if not isinstance(cause, HTTPError) or not cause.headers:
        return 0
    value = cause.headers.get("Retry-After", "").strip()
    if value.isascii() and value.isdecimal():
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time())
    except (ValueError, TypeError, OverflowError):
        return 0


class _ImportJob:
    def __init__(self, connection, source, cancelled, progress):
        self.connection = connection
        self.source = source
        self.cancelled = cancelled
        self.progress = progress
        self.id = source.key
        with connection:
            connection.execute(
                """INSERT INTO jobs VALUES (?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET updated = excluded.updated""",
                (self.id, source.kind, json.dumps(asdict(source), ensure_ascii=False), time()),
            )
        self.pacing = dict(connection.execute("SELECT key, value FROM pacing"))
        state = self.read("progress") or [0, 0]
        self.completed, self.total = state
        self.counted_pages = set()
        self.pages_completed = 0
        self.last_progress = None
        self.request_started = False

    def read(self, key):
        row = self.connection.execute(
            "SELECT value FROM job_data WHERE job_id = ? AND key = ?", (self.id, key),
        ).fetchone()
        return json.loads(row[0]) if row is not None else None

    def read_matches(self):
        return {
            key: json.loads(value)
            for key, value in self.connection.execute(
                "SELECT key, value FROM job_data WHERE job_id = ? AND key LIKE 'match:%'", (self.id,),
            )
        }

    def save(self, key, value):
        with self.connection:
            self.connection.execute(
                """INSERT INTO job_data VALUES (?, ?, ?)
                   ON CONFLICT(job_id, key) DO UPDATE SET value = excluded.value""",
                (self.id, key, json.dumps(value, ensure_ascii=False, separators=(",", ":"))),
            )
            if key.startswith("match:"):
                completed = int(key.removeprefix("match:")) + 1
                self.completed = max(self.completed, completed)
                self.connection.execute(
                    """INSERT INTO job_data VALUES (?, 'progress', ?)
                       ON CONFLICT(job_id, key) DO UPDATE SET value = excluded.value""",
                    (self.id, json.dumps((self.completed, self.total))),
                )

    def set_total(self, total):
        self.total = total
        self.save("progress", (self.completed, total))

    def report(self, completed, message):
        self.completed = max(self.completed, completed)
        current = ImportProgress(self.completed, self.total, message)
        if current != self.last_progress:
            self.progress(current)
            self.last_progress = current

    def count_page(self, key, count):
        if key in self.counted_pages:
            return
        self.counted_pages.add(key)
        self.pages_completed += count
        self.completed = max(self.completed, self.pages_completed)
        self.save("progress", (self.completed, self.total))
        self.report(self.completed, "正在读取 B 站收藏夹…")

    def _save_pacing(self, **values):
        with self.connection:
            self.connection.executemany(
                "INSERT INTO pacing VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                values.items(),
            )
        self.pacing.update(values)

    def _wait_until(self, deadline, limited=False):
        while True:
            _check_cancelled(self.cancelled)
            seconds = deadline - time()
            if seconds <= 0:
                return
            if limited:
                self.report(self.completed, f"B 站暂时限制请求，约 {ceil(seconds)} 秒后继续…")
            self.cancelled.wait(min(1.0, seconds))

    def _before(self, key, interval):
        self._wait_until(self.pacing.get("retry_at", 0), limited=True)
        self._wait_until(self.pacing.get(key, 0) + interval)
        self._save_pacing(**{key: time()})
        self.request_started = True

    def before_request(self, *, first_keyword=False):
        interval = _SONG_INTERVAL if first_keyword else _SEARCH_INTERVAL
        if self.pacing.get("restrictions", 0):
            interval = max(interval, self.pacing.get("search_interval", 0))
        self._before("search", interval)

    def before_detail(self):
        self._before("detail", _DETAIL_INTERVAL)

    def restrict(self, error):
        attempt = int(self.pacing.get("restrictions", 0))
        wait = max(_BACKOFF_SECONDS[min(attempt, len(_BACKOFF_SECONDS) - 1)], _retry_after(error))
        self._save_pacing(retry_at=time() + wait, restrictions=min(attempt + 1, 3),
                          search_interval=min(12, _SEARCH_INTERVAL * 2 ** (attempt + 1)))

    def preview(self, cookies):
        if self.source.kind in ("favorites", "favorite-folders"):
            self.set_total(sum(folder.count or 0 for folder in self.source.folders))
            return prepare_bili_favorite_import(
                self.source.folders, cookies, self.cancelled,
                progress=lambda message: self.report(self.completed, message), job=self,
                expand_parts=self.source.kind == "favorites",
            )
        return prepare_playlist_import(self.source.kind, self.source.text, (), self.cancelled, job=self)


def run_import_job(path, source, cookies, cancelled, progress):
    if len(source.text) > 1_000_000:
        raise ValueError("输入内容过长，请分批导入。")
    if not _IMPORT_LOCK.acquire(blocking=False):
        raise ValueError("上一项导入正在停止，请稍后继续。")
    try:
        with closing(_open_database(path)) as connection:
            _create_tables(connection)
            job = _ImportJob(connection, source, cancelled, progress)
            job.report(job.completed, "正在恢复导入进度…" if job.completed else "正在读取来源…")
            try:
                for attempt in range(3):
                    try:
                        preview = job.preview(cookies)
                    except InterruptedError:
                        raise
                    except (BilibiliError, OSError) as exc:
                        if str(exc) == SEARCH_VERIFICATION_MESSAGE:
                            return ImportOutcome(None, ImportProgress(job.completed, job.total, f"{exc} 进度已保存。"))
                        if not _favorite_paused(exc):
                            raise
                        job.restrict(exc)
                        if attempt == 2:
                            seconds = ceil(job.pacing["retry_at"] - time())
                            return ImportOutcome(None, ImportProgress(
                                job.completed, job.total, f"B 站仍在限制请求，进度已保存，约 {seconds} 秒后可继续。",
                            ))
                    else:
                        if job.request_started:
                            job._save_pacing(restrictions=0, search_interval=_SEARCH_INTERVAL)
                        total = max(1, job.total, job.completed)
                        job.save("progress", (total, total))
                        return ImportOutcome(preview, ImportProgress(total, total, "匹配完成"))
            except InterruptedError:
                return ImportOutcome(None, ImportProgress(job.completed, job.total, "已暂停，进度已保存。"))
    finally:
        _IMPORT_LOCK.release()
