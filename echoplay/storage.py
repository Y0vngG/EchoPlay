import json
from dataclasses import asdict
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator
import sqlite3

from echoplay.models import CreatorSubscription, Track


SEARCH_HISTORY_LIMIT = 10
PLAYBACK_HISTORY_LIMIT = 100
COLLECTION_ORDER_SQL = "sort_order IS NULL, sort_order, id"


_LIBRARY_SCHEMA = """CREATE TABLE library (
    bvid TEXT NOT NULL,
    page_number INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    part_title TEXT NOT NULL DEFAULT '',
    video_title TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL,
    duration TEXT NOT NULL,
    cover_url TEXT NOT NULL,
    page_url TEXT NOT NULL,
    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_standalone INTEGER NOT NULL DEFAULT 0,
    is_video_title_renamed INTEGER NOT NULL DEFAULT 0,
    is_part_title_renamed INTEGER NOT NULL DEFAULT 0,
    artist TEXT,
    uploader_id INTEGER,
    PRIMARY KEY (bvid, page_number, is_standalone)
)"""

_TRACK_COLUMNS = """library.bvid, library.title, library.author, library.duration,
    library.cover_url, library.page_url, library.page_number, library.part_title,
    library.is_standalone, library.video_title, library.is_video_title_renamed,
    library.is_part_title_renamed, library.artist, library.uploader_id"""
_TRACK_FILTER = """(library.title LIKE ? OR library.author LIKE ? OR library.part_title LIKE ?
    OR library.video_title LIKE ? OR library.artist LIKE ?)"""
_ARTIST_NAME = "TRIM(COALESCE(artist, author))"
_PLAYLIST_LIBRARY = """playlist_tracks JOIN library
    USING (bvid, page_number, is_standalone)"""
_LIBRARY_COLUMN_ADDITIONS = {
    "part_title": "TEXT NOT NULL DEFAULT ''",
    "video_title": "TEXT NOT NULL DEFAULT ''",
    "is_video_title_renamed": "INTEGER NOT NULL DEFAULT 0",
    "is_part_title_renamed": "INTEGER NOT NULL DEFAULT 0",
    "artist": "TEXT",
    "uploader_id": "INTEGER",
}

_SUBSCRIPTION_READ_TIME = "COALESCE(updates_seen_at, unixepoch(added_at), unixepoch('now'))"


def _track_from_row(row) -> Track:
    return Track(
        *row[:6],
        page_number=row[6],
        part_title=row[7],
        is_standalone=bool(row[8]),
        video_title=row[9],
        is_video_title_renamed=bool(row[10]),
        is_part_title_renamed=bool(row[11]),
        artist=row[12],
        uploader_id=row[13],
    )


class LibraryStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(library)")
            }
            if not columns:
                connection.execute(_LIBRARY_SCHEMA)
            elif not {"page_number", "is_standalone"} <= columns:
                connection.execute("ALTER TABLE library RENAME TO library_legacy")
                connection.execute(_LIBRARY_SCHEMA)
                page_number = "page_number" if "page_number" in columns else "1"
                part_title = "part_title" if "part_title" in columns else "''"
                connection.execute(
                    f"""INSERT INTO library (
                        bvid, page_number, title, part_title, author, duration,
                        cover_url, page_url, added_at
                    )
                    SELECT bvid, {page_number}, title, {part_title}, author, duration,
                           cover_url, page_url, added_at
                    FROM library_legacy"""
                )
                connection.execute("DROP TABLE library_legacy")
            else:
                for name, definition in _LIBRARY_COLUMN_ADDITIONS.items():
                    if name not in columns:
                        connection.execute(f"ALTER TABLE library ADD COLUMN {name} {definition}")
            connection.execute(
                f"CREATE INDEX IF NOT EXISTS library_artist_added ON library ({_ARTIST_NAME}, added_at DESC)"
            )
            connection.execute("""CREATE TABLE IF NOT EXISTS search_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL UNIQUE
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS creator_subscriptions (
                uploader_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                avatar_url TEXT NOT NULL DEFAULT '',
                followers INTEGER,
                added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            subscription_columns = {row[1] for row in connection.execute("PRAGMA table_info(creator_subscriptions)")}
            if "avatar_url" not in subscription_columns:
                connection.execute("ALTER TABLE creator_subscriptions ADD COLUMN avatar_url TEXT NOT NULL DEFAULT ''")
            if "followers" not in subscription_columns:
                connection.execute("ALTER TABLE creator_subscriptions ADD COLUMN followers INTEGER")
            if "updates_seen_at" not in subscription_columns:
                connection.execute("ALTER TABLE creator_subscriptions ADD COLUMN updates_seen_at INTEGER")
            if "unread_updates" not in subscription_columns:
                connection.execute("ALTER TABLE creator_subscriptions ADD COLUMN unread_updates INTEGER NOT NULL DEFAULT 0")
            connection.execute("""CREATE TABLE IF NOT EXISTS playback_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bvid TEXT NOT NULL,
                page_number INTEGER NOT NULL,
                payload TEXT NOT NULL
            )""")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS removed_library_pages (
                    bvid TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    PRIMARY KEY (bvid, page_number)
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS playlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS playlist_tracks (
                    playlist_id INTEGER NOT NULL
                        REFERENCES playlists(id) ON DELETE CASCADE,
                    bvid TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    is_standalone INTEGER NOT NULL,
                    PRIMARY KEY (playlist_id, bvid, page_number, is_standalone),
                    FOREIGN KEY (bvid, page_number, is_standalone)
                        REFERENCES library(bvid, page_number, is_standalone)
                        ON DELETE CASCADE
                )"""
            )
            connection.execute(
                """CREATE INDEX IF NOT EXISTS playlist_tracks_by_track
                   ON playlist_tracks (bvid, page_number, is_standalone)"""
            )
            connection.execute("""CREATE TABLE IF NOT EXISTS favorite_folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE
            )""")
            for table in ("playlists", "favorite_folders"):
                if not any(column[1] == "sort_order" for column in connection.execute(f"PRAGMA table_info({table})")):
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN sort_order INTEGER")
            connection.execute("""CREATE TABLE IF NOT EXISTS favorites (
                bvid TEXT NOT NULL,
                page_number INTEGER NOT NULL,
                is_standalone INTEGER NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (bvid, page_number, is_standalone)
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS discovery_plays (
                id INTEGER PRIMARY KEY,
                all_songs INTEGER UNIQUE,
                playlist_id INTEGER UNIQUE REFERENCES playlists(id) ON DELETE CASCADE,
                bvid TEXT, page_number INTEGER, is_standalone INTEGER,
                UNIQUE (bvid, page_number, is_standalone),
                FOREIGN KEY (bvid, page_number, is_standalone)
                    REFERENCES favorites(bvid, page_number, is_standalone) ON DELETE CASCADE
            )""")
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recent_playlists'").fetchone():
                connection.execute("""INSERT OR IGNORE INTO discovery_plays (playlist_id)
                                      SELECT playlist_id FROM recent_playlists ORDER BY id""")
                connection.execute("DROP TABLE recent_playlists")
            connection.execute("""CREATE TABLE IF NOT EXISTS favorite_progress (
                bvid TEXT NOT NULL,
                page_number INTEGER NOT NULL,
                is_standalone INTEGER NOT NULL,
                last_page INTEGER NOT NULL,
                position_ms INTEGER NOT NULL,
                PRIMARY KEY (bvid, page_number, is_standalone),
                FOREIGN KEY (bvid, page_number, is_standalone)
                    REFERENCES favorites(bvid, page_number, is_standalone) ON DELETE CASCADE
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS favorite_folder_tracks (
                folder_id INTEGER NOT NULL REFERENCES favorite_folders(id) ON DELETE CASCADE,
                bvid TEXT NOT NULL,
                page_number INTEGER NOT NULL,
                is_standalone INTEGER NOT NULL,
                PRIMARY KEY (folder_id, bvid, page_number, is_standalone),
                FOREIGN KEY (bvid, page_number, is_standalone)
                    REFERENCES favorites(bvid, page_number, is_standalone) ON DELETE CASCADE
            )""")
            connection.execute("""CREATE INDEX IF NOT EXISTS favorite_folders_by_track
                ON favorite_folder_tracks (bvid, page_number, is_standalone)""")
            if connection.execute("PRAGMA user_version").fetchone()[0] == 0:
                duplicate_pages = connection.execute(
                    """SELECT standalone.bvid, standalone.page_number
                       FROM library AS standalone JOIN library AS collection USING (bvid, page_number)
                       WHERE standalone.is_standalone = 1 AND collection.is_standalone = 0"""
                ).fetchall()
                self._merge_standalone_pages(connection, duplicate_pages)
                connection.execute("PRAGMA user_version = 1")

    def record_search(self, keyword: str) -> None:
        keyword = keyword.strip()
        if not keyword or keyword.lower().startswith(("http://", "https://")):
            return
        with self._connect() as connection:
            connection.execute("DELETE FROM search_history WHERE keyword=?", (keyword,))
            connection.execute("INSERT INTO search_history (keyword) VALUES (?)", (keyword,))
            connection.execute("""DELETE FROM search_history WHERE id NOT IN
                (SELECT id FROM search_history ORDER BY id DESC LIMIT ?)""", (SEARCH_HISTORY_LIMIT,))

    def list_creator_subscriptions(self) -> list[CreatorSubscription]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT uploader_id, name, avatar_url, followers FROM creator_subscriptions "
                "ORDER BY added_at DESC, name COLLATE NOCASE, uploader_id"
            )
            return [CreatorSubscription(*row) for row in rows]

    def is_creator_subscribed(self, uploader_id: int) -> bool:
        with self._connect() as connection:
            return connection.execute(
                "SELECT 1 FROM creator_subscriptions WHERE uploader_id=?", (uploader_id,),
            ).fetchone() is not None

    def subscription_update_targets(self) -> list[tuple[int, str, int]]:
        with self._connect() as connection:
            return connection.execute(
                f"SELECT uploader_id, name, {_SUBSCRIPTION_READ_TIME} FROM creator_subscriptions ORDER BY uploader_id"
            ).fetchall()

    def subscription_update_counts(self) -> dict[int, int]:
        with self._connect() as connection:
            return dict(connection.execute(
                "SELECT uploader_id, unread_updates FROM creator_subscriptions WHERE unread_updates > 0"
            ))

    def set_subscription_update_count(self, uploader_id: int, since: int, count: int) -> bool:
        with self._connect() as connection:
            result = connection.execute(
                f"""UPDATE creator_subscriptions SET unread_updates = ?
                    WHERE uploader_id = ? AND {_SUBSCRIPTION_READ_TIME} = ? AND unread_updates != ?""",
                (count, uploader_id, since, count),
            )
            return bool(result.rowcount)

    def mark_subscription_updates_seen(self, uploader_id: int, seen_at: int) -> bool:
        with self._connect() as connection:
            result = connection.execute(
                f"""UPDATE creator_subscriptions SET updates_seen_at = ?, unread_updates = 0
                    WHERE uploader_id = ? AND {_SUBSCRIPTION_READ_TIME} < ?""",
                (seen_at, uploader_id, seen_at),
            )
            return bool(result.rowcount)

    def set_creator_subscription(self, creator: CreatorSubscription, subscribed: bool) -> None:
        with self._connect() as connection:
            if subscribed:
                connection.execute(
                    "INSERT INTO creator_subscriptions (uploader_id, name, avatar_url, followers) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(uploader_id) DO NOTHING",
                    (creator.uploader_id, creator.name, creator.avatar_url, creator.followers),
                )
            else:
                connection.execute(
                    "DELETE FROM creator_subscriptions WHERE uploader_id=?", (creator.uploader_id,),
                )

    def update_creator_subscription(self, creator: CreatorSubscription) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE creator_subscriptions SET name=COALESCE(NULLIF(?, ''), name), "
                "avatar_url=COALESCE(NULLIF(?, ''), avatar_url), followers=COALESCE(?, followers) WHERE uploader_id=?",
                (creator.name, creator.avatar_url, creator.followers, creator.uploader_id),
            )

    def remove_search_keyword(self, keyword: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM search_history WHERE keyword=?", (keyword,))

    def clear_search_history(self) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM search_history")

    def list_search_history(self) -> list[str]:
        with self._connect() as connection:
            return [row[0] for row in connection.execute(
                "SELECT keyword FROM search_history ORDER BY id DESC LIMIT ?", (SEARCH_HISTORY_LIMIT,))]

    def record_playlist_playback(self, playlist_id: int | None, track: Track) -> None:
        with self._connect() as connection:
            if playlist_id is None:
                connection.execute("INSERT OR REPLACE INTO discovery_plays (all_songs) VALUES (1)")
                return
            connection.execute(
                """INSERT OR REPLACE INTO discovery_plays (playlist_id)
                   SELECT playlist_id FROM playlist_tracks
                   WHERE playlist_id = ? AND bvid = ? AND page_number = ? AND is_standalone = ?""",
                (playlist_id, *track.playlist_id),
            )

    def record_favorite_playback(self, favorite: Track) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT OR REPLACE INTO discovery_plays (bvid, page_number, is_standalone)
                   SELECT bvid, page_number, is_standalone FROM favorites
                   WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                favorite.playlist_id,
            )

    def discovery_recommendations(self):
        # A shared sequence orders successful plays even within the same second.
        with self._connect() as connection:
            total, last_all = connection.execute(
                "SELECT count(*), (SELECT id FROM discovery_plays WHERE all_songs = 1) FROM library"
            ).fetchone()
            playlists = connection.execute(
                """SELECT r.id, p.id, p.name, (SELECT count(*) FROM playlist_tracks WHERE playlist_id = p.id)
                   FROM discovery_plays r JOIN playlists p ON p.id = r.playlist_id
                   WHERE EXISTS (SELECT 1 FROM playlist_tracks WHERE playlist_id = p.id)
                   ORDER BY r.id DESC LIMIT 3"""
            ).fetchall()
            favorites = connection.execute(
                """SELECT r.id, f.payload FROM discovery_plays r JOIN favorites f
                   USING (bvid, page_number, is_standalone)
                   ORDER BY r.id DESC LIMIT 3"""
            ).fetchall()
            if len(favorites) < 3:
                favorites.extend(connection.execute(
                    """SELECT NULL, f.payload FROM favorites f LEFT JOIN discovery_plays r
                       USING (bvid, page_number, is_standalone)
                       WHERE r.id IS NULL ORDER BY f.rowid DESC LIMIT ?""", (3 - len(favorites),)
                ))
        entries = [(last_all or 0, None, "全部歌曲", total), *playlists]
        for sequence, payload in favorites:
            track = Track(**json.loads(payload))
            entries.append((sequence or 0, track, track.title, None))
        entries.sort(key=lambda entry: entry[0], reverse=True)
        return [(target, title, count) for _, target, title, count in entries]

    def record_playback(self, track: Track) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM playback_history WHERE bvid=? AND page_number=?",
                               (track.bvid, track.page_number))
            connection.execute(
                "INSERT INTO playback_history (bvid, page_number, payload) VALUES (?, ?, ?)",
                (track.bvid, track.page_number, json.dumps(asdict(track), ensure_ascii=False)))
            connection.execute("""DELETE FROM playback_history WHERE id NOT IN
                (SELECT id FROM playback_history ORDER BY id DESC LIMIT ?)""", (PLAYBACK_HISTORY_LIMIT,))

    def list_playback_history(self) -> list[Track]:
        with self._connect() as connection:
            return [Track(**json.loads(row[0])) for row in connection.execute(
                "SELECT payload FROM playback_history ORDER BY id DESC LIMIT ?", (PLAYBACK_HISTORY_LIMIT,))]

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection
        finally:
            connection.close()

    def add(self, track: Track) -> None:
        self.add_tracks([track])

    def add_tracks(self, tracks: list[Track], *, restore_pages: bool = False,
                   playlist_id: int | None = None, new_playlist_name: str | None = None,
                   rename_imported_tracks: bool = False, preserve_existing: bool = False) -> int | None:
        with self._connect() as connection:
            if new_playlist_name is not None:
                playlist_id = connection.execute(
                    "INSERT INTO playlists (name) VALUES (?)", (new_playlist_name,)
                ).lastrowid
            if restore_pages:
                connection.execute(
                    "DELETE FROM removed_library_pages WHERE bvid = ?", (tracks[0].bvid,)
                )
            self._write_tracks(connection, tracks, preserve_existing=preserve_existing or new_playlist_name is not None)
            if rename_imported_tracks:
                connection.executemany(
                    """UPDATE library
                       SET title = ?, artist = COALESCE(?, artist), is_part_title_renamed = 1,
                           part_title = CASE WHEN part_title = '' THEN '' ELSE ? END,
                           video_title = CASE WHEN ? THEN ? ELSE video_title END,
                           is_video_title_renamed = MAX(is_video_title_renamed, ?)
                       WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                    ((track.title, track.artist, track.title,
                      track.is_video_title_renamed, track.title, track.is_video_title_renamed, *track.playlist_id)
                     for track in tracks if track.is_part_title_renamed),
                )
            if restore_pages and len(tracks) > 1:
                included = {track.page_number for track in tracks if not track.is_standalone}
                standalone = connection.execute(
                    "SELECT bvid, page_number FROM library WHERE bvid = ? AND is_standalone = 1",
                    (tracks[0].bvid,),
                )
                self._merge_standalone_pages(connection, [(bvid, page) for bvid, page in standalone if page in included])
            if playlist_id is not None:
                self._insert_playlist_tracks(connection, playlist_id, tracks)
        return playlist_id if new_playlist_name is not None else None

    def import_favorite_playlists(self, playlists: list[tuple[str, list[Track]]], *, favorites: bool = False) -> list[int]:
        table = "favorite_folders" if favorites else "playlists"
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            playlist_ids = []
            for name, tracks in playlists:
                connection.execute(f"INSERT INTO {table} (name) VALUES (?) ON CONFLICT(name) DO NOTHING", (name,))
                playlist_id = connection.execute(f"SELECT id FROM {table} WHERE name = ?", (name,)).fetchone()[0]
                if favorites:
                    self._write_favorites(connection, tracks, playlist_id)
                else:
                    self._write_tracks(connection, tracks, preserve_existing=True)
                    self._insert_playlist_tracks(connection, playlist_id, tracks)
                playlist_ids.append(playlist_id)
        return playlist_ids

    @staticmethod
    def _write_tracks(connection: sqlite3.Connection, tracks: list[Track], *, preserve_existing: bool):
        connection.executemany(
            """INSERT INTO library (
                   bvid, page_number, title, part_title, video_title, author, duration,
                   cover_url, page_url, is_standalone, is_video_title_renamed,
                   is_part_title_renamed, artist, uploader_id
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(bvid, page_number, is_standalone) DO UPDATE SET
                   title=CASE
                       WHEN library.is_part_title_renamed = 1
                            THEN library.title
                       ELSE excluded.title
                   END,
                   part_title=CASE
                       WHEN library.is_part_title_renamed = 0
                            AND excluded.part_title != '' THEN excluded.part_title
                       ELSE library.part_title
                   END,
                   video_title=CASE
                       WHEN library.is_video_title_renamed = 0
                            AND excluded.video_title != '' THEN excluded.video_title
                       ELSE library.video_title
                   END,
                   is_video_title_renamed=MAX(
                       library.is_video_title_renamed,
                       excluded.is_video_title_renamed
                   ),
                   is_part_title_renamed=MAX(
                       library.is_part_title_renamed,
                       excluded.is_part_title_renamed
                   ),
                   author=excluded.author,
                   artist=COALESCE(excluded.artist, library.artist),
                   uploader_id=COALESCE(excluded.uploader_id, library.uploader_id),
                   duration=excluded.duration, cover_url=excluded.cover_url,
                   page_url=excluded.page_url
               WHERE ?""",
            (
                (
                    track.bvid, track.page_number, track.title, track.part_title,
                    track.video_title, track.author, track.duration, track.cover_url,
                    track.page_url,
                    int(track.is_standalone),
                    int(track.is_video_title_renamed),
                    int(track.is_part_title_renamed),
                    track.artist,
                    track.uploader_id,
                    not preserve_existing,
                )
                for track in tracks
            ),
        )

    @staticmethod
    def _merge_standalone_pages(connection: sqlite3.Connection, keys: list[tuple[str, int]]) -> None:
        connection.executemany(
            """UPDATE library AS collection
               SET title = standalone.title, part_title = standalone.title,
                   is_part_title_renamed = 1, artist = COALESCE(standalone.artist, collection.artist),
                   added_at = standalone.added_at
               FROM library AS standalone
               WHERE collection.bvid = ? AND collection.page_number = ? AND collection.is_standalone = 0
                 AND standalone.bvid = collection.bvid AND standalone.page_number = collection.page_number
                 AND standalone.is_standalone = 1""",
            keys,
        )
        connection.executemany(
            """INSERT OR IGNORE INTO playlist_tracks (playlist_id, bvid, page_number, is_standalone)
               SELECT playlist_id, bvid, page_number, 0 FROM playlist_tracks
               WHERE bvid = ? AND page_number = ? AND is_standalone = 1""",
            keys,
        )
        connection.executemany(
            "DELETE FROM library WHERE bvid = ? AND page_number = ? AND is_standalone = 1",
            keys,
        )

    def update_cover_url(self, bvid: str, old_url: str, new_url: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE library SET cover_url = ? WHERE bvid = ? AND (cover_url = ? OR cover_url = '')",
                (new_url, bvid, old_url),
            )

    def list_removed_pages(self, bvid: str) -> set[int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT page_number FROM removed_library_pages WHERE bvid = ?",
                (bvid,),
            )
            return {page for (page,) in rows}

    def list_collection_bvids(self) -> set[str]:
        # A removed part can be the only evidence that a remaining P1 belongs to a collection.
        with self._connect() as connection:
            return {bvid for (bvid,) in connection.execute(
                """SELECT bvid FROM library WHERE is_standalone = 0
                   GROUP BY bvid HAVING COUNT(*) > 1 OR MAX(page_number) > 1
                   UNION SELECT bvid FROM removed_library_pages"""
            )}

    def remove_library_page(self, bvid: str, page_number: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO removed_library_pages (bvid, page_number)
                   VALUES (?, ?)""",
                (bvid, page_number),
            )
            connection.execute(
                """DELETE FROM library
                   WHERE bvid = ? AND page_number = ? AND is_standalone = 0""",
                (bvid, page_number),
            )

    def remove_library_collection(self, bvid: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM library WHERE bvid = ? AND is_standalone = 0", (bvid,)
            )
            connection.execute("DELETE FROM removed_library_pages WHERE bvid = ?", (bvid,))
            return cursor.rowcount

    def remove(
        self,
        bvid: str,
        page_number: int | None = None,
        is_standalone: bool | None = None,
    ) -> None:
        with self._connect() as connection:
            if page_number is None:
                connection.execute("DELETE FROM library WHERE bvid = ?", (bvid,))
            elif is_standalone is None:
                connection.execute(
                    "DELETE FROM library WHERE bvid = ? AND page_number = ?",
                    (bvid, page_number),
                )
            else:
                connection.execute(
                    """DELETE FROM library
                       WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                    (bvid, page_number, int(is_standalone)),
                )

    def rename(
        self,
        bvid: str,
        title: str,
        page_number: int = 1,
        is_standalone: bool = False,
        *,
        artist: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE library SET title = ?, artist = COALESCE(?, artist)
                   WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                (title, artist, bvid, page_number, int(is_standalone)),
            )

    def rename_video(self, bvid: str, title: str, *, artist: str | None = None) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE library
                   SET video_title = ?,
                       is_video_title_renamed = 1,
                       artist = COALESCE(?, artist),
                       title = CASE WHEN part_title = '' THEN ? ELSE title END
                   WHERE bvid = ? AND is_standalone = 0""",
                (title, artist, title, bvid),
            )

    def rename_library_page(self, bvid: str, page_number: int, title: str, *, artist: str | None = None) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE library
                   SET title = ?, part_title = ?, is_part_title_renamed = 1, artist = COALESCE(?, artist)
                   WHERE bvid = ? AND page_number = ? AND is_standalone = 0""",
                (title, title, artist, bvid, page_number),
            )

    def get_track(self, track: Track) -> Track | None:
        with self._connect() as connection:
            row = connection.execute(
                f"""SELECT {_TRACK_COLUMNS} FROM library
                    WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                track.playlist_id,
            ).fetchone()
        return _track_from_row(row) if row is not None else None

    def list_collection_tracks(self, bvid: str) -> list[Track]:
        return self._list_tracks("library", "bvid = ? AND is_standalone = 0", (bvid,))

    def list_artists(self) -> list[str]:
        with self._connect() as connection:
            return [name for (name,) in connection.execute(f"SELECT DISTINCT {_ARTIST_NAME} FROM library")]

    def list_artist_tracks(self, artist: str) -> list[Track]:
        return self._list_tracks("library", f"{_ARTIST_NAME} = ?", (artist,))

    def count_artist_tracks(self, artist: str) -> int:
        with self._connect() as connection:
            return connection.execute(
                f"SELECT COUNT(*) FROM library WHERE {_ARTIST_NAME} = ?", (artist,)
            ).fetchone()[0]

    def list_tracks(self, query: str = "") -> list[Track]:
        return self._list_tracks("library", query=query)

    def count_tracks(self, playlist_id: int | None = None) -> int:
        """Count saved audio without constructing or sorting Track objects."""
        with self._connect() as connection:
            if playlist_id is None:
                return connection.execute("SELECT COUNT(*) FROM library").fetchone()[0]
            return connection.execute(
                f"SELECT COUNT(*) FROM {_PLAYLIST_LIBRARY} WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchone()[0]

    def saved_track_ids(self) -> set[tuple[str, int]]:
        with self._connect() as connection:
            return set(connection.execute("SELECT bvid, page_number FROM library"))

    def saved_playlist_ids(self, bvid: str | Iterable[str] | None = None) -> set[tuple[str, int, bool]]:
        query = "SELECT bvid, page_number, is_standalone FROM library"
        with self._connect() as connection:
            if bvid is None:
                return set(connection.execute(query))
            ids = [bvid] if isinstance(bvid, str) else list(dict.fromkeys(bvid))
            result = set()
            # Stay within SQLite's parameter limit even for large favorites lists.
            for start in range(0, len(ids), 900):
                batch = ids[start:start + 900]
                placeholders = ",".join("?" for _ in batch)
                result.update(connection.execute(f"{query} WHERE bvid IN ({placeholders})", batch))
            return result

    def contains(self, track: Track) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT 1 FROM library
                   WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                track.playlist_id,
            ).fetchone()
        return row is not None

    def create_playlist(self, name: str, *, favorites: bool = False, favorite_tracks: list[Track] | None = None) -> int:
        name = name.strip()
        if not name:
            raise ValueError("收藏夹名称不能为空。" if favorites else "歌单名称不能为空。")
        table = "favorite_folders" if favorites else "playlists"
        with self._connect() as connection:
            cursor = connection.execute(
                f"INSERT INTO {table} (name) VALUES (?)", (name,)
            )
            playlist_id = int(cursor.lastrowid)
            if favorites and favorite_tracks:
                self._write_favorites(connection, favorite_tracks, playlist_id)
            return playlist_id

    def list_playlists(self, *, favorites: bool = False) -> list[tuple[int, str]]:
        table = "favorite_folders" if favorites else "playlists"
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT id, name FROM {table} ORDER BY {COLLECTION_ORDER_SQL}"
            ).fetchall()
        return [(int(playlist_id), name) for playlist_id, name in rows]

    def reorder_playlists(self, playlist_ids: list[int], *, favorites: bool = False) -> bool:
        table = "favorite_folders" if favorites else "playlists"
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = {row[0] for row in connection.execute(f"SELECT id FROM {table}")}
            if len(playlist_ids) != len(existing) or set(playlist_ids) != existing:
                return False
            connection.executemany(
                f"UPDATE {table} SET sort_order = ? WHERE id = ?",
                enumerate(playlist_ids),
            )
            return True

    def rename_playlist(self, playlist_id: int, name: str, *, favorites: bool = False) -> None:
        name = name.strip()
        if not name:
            raise ValueError("收藏夹名称不能为空。" if favorites else "歌单名称不能为空。")
        table = "favorite_folders" if favorites else "playlists"
        with self._connect() as connection:
            connection.execute(
                f"UPDATE {table} SET name = ? WHERE id = ?",
                (name, playlist_id),
            )

    def delete_playlist(self, playlist_id: int, *, favorites: bool = False) -> None:
        table = "favorite_folders" if favorites else "playlists"
        with self._connect() as connection:
            connection.execute(f"DELETE FROM {table} WHERE id = ?", (playlist_id,))

    def add_favorite(self, track: Track, folder_id: int | None = None) -> bool:
        return bool(self.add_favorites([track], folder_id))

    def add_favorites(self, tracks: list[Track], folder_id: int | None = None) -> int:
        with self._connect() as connection:
            return self._write_favorites(connection, tracks, folder_id)

    @staticmethod
    def _write_favorites(connection: sqlite3.Connection, tracks: list[Track], folder_id: int | None) -> int:
        cursor = connection.executemany(
            """INSERT INTO favorites (bvid, page_number, is_standalone, payload)
               VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING""",
            ((*track.playlist_id, json.dumps(asdict(track), ensure_ascii=False)) for track in tracks),
        )
        if folder_id is not None:
            cursor = connection.executemany(
                """INSERT INTO favorite_folder_tracks (folder_id, bvid, page_number, is_standalone)
                   VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                ((folder_id, *track.playlist_id) for track in tracks),
            )
        return cursor.rowcount

    def favorite_progress(self, favorite: Track) -> tuple[int, int] | None:
        with self._connect() as connection:
            return connection.execute(
                """SELECT last_page, position_ms FROM favorite_progress
                   WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                favorite.playlist_id,
            ).fetchone()

    def save_favorite_progress(self, favorite: Track, page: int, position_ms: int) -> None:
        with self._connect() as connection:
            if not position_ms and page == favorite.page_number:
                connection.execute(
                    """DELETE FROM favorite_progress
                       WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                    favorite.playlist_id,
                )
                return
            # Playback may outlive the favorite. Never recreate a removed entry.
            connection.execute(
                """INSERT INTO favorite_progress
                   SELECT bvid, page_number, is_standalone, ?, ? FROM favorites
                   WHERE bvid = ? AND page_number = ? AND is_standalone = ?
                   ON CONFLICT DO UPDATE SET last_page = excluded.last_page,
                                             position_ms = excluded.position_ms""",
                (page, position_ms, *favorite.playlist_id),
            )

    def get_favorite(self, track: Track) -> Track | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT payload FROM favorites
                   WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                track.playlist_id,
            ).fetchone()
        return Track(**json.loads(row[0])) if row else None

    def update_favorite_page_count(self, bvid: str, page_count: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE favorites SET payload = json_set(payload, '$.page_count', ?)
                   WHERE bvid = ? AND is_standalone = 0""",
                (page_count, bvid),
            )

    def rename_favorite(self, track: Track, title: str, *, page_count: int | None = None) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE favorites SET payload = json_set(
                       payload, '$.video_title',
                       COALESCE(NULLIF(json_extract(payload, '$.video_title'), ''), json_extract(payload, '$.title')),
                       '$.title', ?,
                       '$.page_count', COALESCE(?, json_extract(payload, '$.page_count'))
                   ) WHERE bvid = ? AND page_number = ? AND is_standalone = ?""",
                (title, page_count, *track.playlist_id),
            )
            return bool(cursor.rowcount)

    def list_favorites(self, folder_id: int | None = None) -> list[Track]:
        with self._connect() as connection:
            if folder_id is None:
                rows = connection.execute("SELECT payload FROM favorites").fetchall()
            else:
                rows = connection.execute(
                    """SELECT payload FROM favorites JOIN favorite_folder_tracks
                       USING (bvid, page_number, is_standalone) WHERE folder_id = ?""",
                    (folder_id,),
                ).fetchall()
        return [Track(**json.loads(payload)) for (payload,) in rows]

    def remove_favorites(self, tracks: list[Track], folder_id: int | None = None) -> int:
        with self._connect() as connection:
            if folder_id is None:
                cursor = connection.executemany(
                    "DELETE FROM favorites WHERE bvid = ? AND page_number = ? AND is_standalone = ?",
                    (track.playlist_id for track in tracks),
                )
            else:
                cursor = connection.executemany(
                    """DELETE FROM favorite_folder_tracks
                       WHERE folder_id = ? AND bvid = ? AND page_number = ? AND is_standalone = ?""",
                    ((folder_id, *track.playlist_id) for track in tracks),
                )
            return cursor.rowcount

    def add_track_to_playlist(self, playlist_id: int, track: Track) -> bool:
        return bool(self.add_tracks_to_playlist(playlist_id, [track]))

    def add_tracks_to_playlist(self, playlist_id: int, tracks: list[Track]) -> int:
        with self._connect() as connection:
            return self._insert_playlist_tracks(connection, playlist_id, tracks)

    @staticmethod
    def _insert_playlist_tracks(connection: sqlite3.Connection, playlist_id: int, tracks: list[Track]) -> int:
        cursor = connection.executemany(
            """INSERT OR IGNORE INTO playlist_tracks (
                   playlist_id, bvid, page_number, is_standalone
               ) VALUES (?, ?, ?, ?)""",
            ((playlist_id, *track.playlist_id) for track in tracks),
        )
        return cursor.rowcount

    def remove_track_from_playlist(self, playlist_id: int, track: Track) -> None:
        with self._connect() as connection:
            connection.execute(
                """DELETE FROM playlist_tracks
                   WHERE playlist_id = ? AND bvid = ? AND page_number = ?
                     AND is_standalone = ?""",
                (playlist_id, *track.playlist_id),
            )

    def list_playlist_tracks(
        self, playlist_id: int, query: str = ""
    ) -> list[Track]:
        return self._list_tracks(_PLAYLIST_LIBRARY, "playlist_id = ?", (playlist_id,), query=query)

    def _list_tracks(
        self, source: str, condition: str = "", parameters: tuple = (), *, query: str = ""
    ) -> list[Track]:
        if query:
            condition = f"{condition} AND {_TRACK_FILTER}" if condition else _TRACK_FILTER
            parameters += (f"%{query}%",) * 5
        where = f"WHERE {condition}" if condition else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"""SELECT {_TRACK_COLUMNS} FROM {source} {where}
                   ORDER BY library.added_at DESC""",
                parameters,
            )
            return [_track_from_row(row) for row in rows]
