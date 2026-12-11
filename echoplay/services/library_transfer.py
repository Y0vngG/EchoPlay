"""Versioned, portable EchoPlay library snapshots."""

import gzip
import json
import lzma
import os
from pathlib import Path
from sqlite3 import IntegrityError
from tempfile import NamedTemporaryFile
from uuid import uuid4

from echoplay.models import Track
from echoplay.storage import COLLECTION_ORDER_SQL, LibraryStore


FORMAT = "echoplay-library"
VERSION = 1
ARCHIVE_SUFFIX = ".echoplay.xz"
MAX_DOCUMENT_BYTES = 256 * 1024 * 1024
TABLES = {
    "library": "bvid page_number title part_title video_title author duration cover_url page_url added_at "
               "is_standalone is_video_title_renamed is_part_title_renamed artist uploader_id",
    "removed_library_pages": "bvid page_number",
    "playlists": "id name created_at",
    "playlist_tracks": "playlist_id bvid page_number is_standalone",
    "favorites": "bvid page_number is_standalone payload",
    "favorite_folders": "id name",
    "favorite_folder_tracks": "folder_id bvid page_number is_standalone",
    "creator_subscriptions": "uploader_id name avatar_url followers added_at",
    "search_history": "id keyword",
    "playback_history": "id bvid page_number payload",
}


def _snapshot(connection) -> dict:
    data = {}
    for table, names in TABLES.items():
        columns = names.split()
        order = COLLECTION_ORDER_SQL if table in ("playlists", "favorite_folders") else "rowid"
        rows = connection.execute(f"SELECT {', '.join(columns)} FROM {table} ORDER BY {order}").fetchall()
        if "payload" in columns:
            rows = [(*row[:-1], json.loads(row[-1])) for row in rows]
        data[table] = {"columns": columns, "rows": rows}
    return {"format": FORMAT, "version": VERSION, "data": data}


def _write_snapshot(path: Path, document: dict):
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            total = 0
            encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            with lzma.LZMAFile(file, mode="wb", format=lzma.FORMAT_XZ, preset=6) as compressed:
                for fragment in encoder.iterencode(document):
                    chunk = fragment.encode("utf-8")
                    total += len(chunk)
                    if total > MAX_DOCUMENT_BYTES:
                        raise ValueError("资料超过单份文件支持的 256 MB 解压大小。")
                    compressed.write(chunk)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export_library(store: LibraryStore, path: Path) -> None:
    if path.resolve() == store.path.resolve():
        raise ValueError("请选择曲库数据库之外的导出位置。")
    with store._connect() as connection:
        connection.execute("BEGIN")
        document = _snapshot(connection)
    _write_snapshot(path, document)


def _read_snapshot(path: Path) -> dict:
    with path.open("rb") as file:
        signature = file.read(6)
        file.seek(0)
        if signature == b"\xfd7zXZ\x00":
            compressed = lzma.LZMAFile(file, format=lzma.FORMAT_XZ)
        elif signature.startswith(b"\x1f\x8b"):
            compressed = gzip.GzipFile(fileobj=file)
        else:
            raise ValueError("请选择 EchoPlay 导出的资料文件。")
        with compressed:
            raw = compressed.read(MAX_DOCUMENT_BYTES + 1)
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("解压后的资料超过 256 MB。")
    document = json.loads(raw)
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise ValueError("请选择 EchoPlay 导出的资料文件。")
    if document.get("version") != VERSION:
        raise ValueError("当前版本无法导入这份资料。")
    data = document.get("data")
    if not isinstance(data, dict) or data.keys() != TABLES.keys():
        raise ValueError("资料文件缺少必要的数据表。")
    return data


def _validate_rows(connection, data):
    validated = {}
    for table, names in TABLES.items():
        columns = names.split()
        block = data[table]
        if not isinstance(block, dict) or block.get("columns") != columns or not isinstance(block.get("rows"), list):
            raise ValueError(f"资料表 {table} 格式无效。")
        schema = {name: (kind, required or primary_key) for _, name, kind, required, _, primary_key
                  in connection.execute(f"PRAGMA table_info({table})")}
        rows = []
        payload_index = columns.index("payload") if "payload" in columns else None
        for row in block["rows"]:
            if not isinstance(row, list) or len(row) != len(columns):
                raise ValueError(f"资料表 {table} 含有不完整的记录。")
            if payload_index is not None:
                payload = row[payload_index]
                if not isinstance(payload, dict):
                    raise ValueError(f"资料表 {table} 含有无效的视频记录。")
                try:
                    track = Track(**payload)
                except TypeError as exc:
                    raise ValueError(f"资料表 {table} 含有无效的视频记录。") from exc
                if (not all(isinstance(value, str) for value in (
                        track.bvid, track.title, track.author, track.duration, track.cover_url, track.page_url,
                        track.video_title, track.part_title,
                    )) or (track.artist is not None and not isinstance(track.artist, str))
                        or type(track.page_number) is not int or track.page_number < 1
                        or any(value not in (True, False) for value in (
                            track.is_standalone, track.is_video_title_renamed, track.is_part_title_renamed,
                        ))
                        or any(value is not None and type(value) is not int for value in (
                            track.page_count, track.uploader_id, track.published_at,
                        ))):
                    raise ValueError(f"资料表 {table} 含有无效的视频字段。")
                key = (row[0], row[1], row[2]) if table == "favorites" else (row[1], row[2])
                if (track.playlist_id if table == "favorites" else track.track_id) != key:
                    raise ValueError(f"资料表 {table} 的视频标识不一致。")
                row = list(row)
                row[payload_index] = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            for column, value in zip(columns, row):
                kind, required = schema[column]
                if value is None and not required:
                    continue
                if kind == "TEXT" and isinstance(value, str):
                    continue
                if kind == "INTEGER" and type(value) is int and -(2**63) <= value < 2**63:
                    continue
                raise ValueError(f"资料表 {table} 的 {column} 字段无效。")
            rows.append(row)
        validated[table] = rows
    return validated


def _insert_missing(connection, table, columns, rows):
    placeholders = ", ".join("?" for _ in columns)
    connection.executemany(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) ON CONFLICT DO NOTHING", rows,
    )


def _merge_named_lists(connection, table, rows):
    _insert_missing(connection, table, TABLES[table].split()[1:], (row[1:] for row in rows))
    local_ids = dict(connection.execute(f"SELECT name, id FROM {table}"))
    return {source_id: local_ids[name] for source_id, name, *_ in rows}


def _remap_memberships(rows, local_ids):
    for source_id, *track_key in rows:
        if source_id not in local_ids:
            raise IntegrityError("资料包含关联到不存在的歌单或收藏夹的视频。")
        yield (local_ids[source_id], *track_key)


def restore_library(store: LibraryStore, path: Path) -> Path:
    """Merge missing records into the local library and save a pre-import backup."""
    data = _read_snapshot(path)
    backup = store.path.parent / "backups" / f"before-import-{uuid4().hex[:12]}{ARCHIVE_SUFFIX}"
    with store._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = _validate_rows(connection, data)
        backup.parent.mkdir(parents=True, exist_ok=True)
        _write_snapshot(backup, _snapshot(connection))
        for table in ("library", "favorites", "creator_subscriptions"):
            _insert_missing(connection, table, TABLES[table].split(), rows[table])

        playlist_ids = _merge_named_lists(connection, "playlists", rows["playlists"])
        folder_ids = _merge_named_lists(connection, "favorite_folders", rows["favorite_folders"])
        for table, local_ids in (("playlist_tracks", playlist_ids), ("favorite_folder_tracks", folder_ids)):
            _insert_missing(connection, table, TABLES[table].split(), _remap_memberships(rows[table], local_ids))

        # An active collection page takes precedence over a removal on another device.
        standalone_index = TABLES["library"].split().index("is_standalone")
        connection.executemany(
            "DELETE FROM removed_library_pages WHERE bvid = ? AND page_number = ?",
            ((row[0], row[1]) for row in rows["library"] if not row[standalone_index]),
        )
        connection.executemany(
            """INSERT INTO removed_library_pages (bvid, page_number)
               SELECT :bvid, :page_number WHERE NOT EXISTS (
                   SELECT 1 FROM library
                   WHERE bvid = :bvid AND page_number = :page_number AND is_standalone = 0
               ) ON CONFLICT DO NOTHING""",
            (dict(zip(("bvid", "page_number"), row)) for row in rows["removed_library_pages"]),
        )

        _insert_missing(connection, "search_history", ["keyword"], (row[1:] for row in rows["search_history"]))
        connection.executemany(
            """INSERT INTO playback_history (bvid, page_number, payload)
               SELECT ?1, ?2, ?3 WHERE NOT EXISTS (
                   SELECT 1 FROM playback_history WHERE bvid = ?1 AND page_number = ?2
               )""",
            (row[1:] for row in rows["playback_history"]),
        )
    return backup
