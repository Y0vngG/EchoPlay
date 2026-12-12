"""Read playlist sources and prepare local or Bilibili tracks for import."""

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from html import unescape
from hashlib import sha256
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
from threading import Event
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from mutagen import File as read_audio
from mutagen import MutagenError

from echoplay.models import LOCAL_TRACK_PREFIX, Track, duration_text
from echoplay.services.bilibili import (
    BilibiliError, HOME_URL, NAV_URL, SEARCH_PAUSE_MESSAGES, WEB_HEADERS, fetch_video_from_url,
    fetch_video_pages, normalize_video_id, search_keyword_candidates, search_videos,
)


AUDIO_EXTENSIONS = ("mp3", "flac", "m4a", "aac", "ogg", "opus", "wav", "aif", "aiff", "ape", "mpc", "wv")
_MAX_SONGS = 5000
_HI_RES_TITLE = re.compile(r"(?<![a-z0-9])hi\s*[-‐‑–—－]\s*res", re.IGNORECASE)
_FAVORITE_PAGE_SIZE = 20
_FAVORITE_RATE_CODES = {-352, -412, -509, -799}
_FAVORITE_PAUSED = "B 站暂时限制读取，已保留读取成功的内容，请稍后重试。"
_ONLINE_HOSTS = {
    "music.163.com", "y.music.163.com", "163cn.tv",
    "y.qq.com", "i.y.qq.com", "c.y.qq.com", "u.y.qq.com",
}


@dataclass(frozen=True, slots=True)
class ImportSong:
    title: str
    artist: str = ""
    duration: int = 0


@dataclass(frozen=True)
class PlaylistPreview:
    name: str
    matches: tuple[tuple[str, Track | None], ...]


@dataclass(frozen=True)
class BiliFavoriteFolder:
    id: int
    title: str
    count: int | None = None


@dataclass(frozen=True)
class BiliFavoritePreview:
    folder: BiliFavoriteFolder
    matches: tuple[tuple[str, Track | None], ...] = ()
    error: str = ""


@dataclass
class BiliFavoritePreviewCache:
    pages: dict[tuple[int, int], tuple[tuple[tuple[str, Track | None], ...], bool]] = field(default_factory=dict)
    parts: dict[str, tuple[Track, ...]] = field(default_factory=dict)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


class _IncompleteFavoritePage(ValueError):
    pass


def _read_json(endpoint, params, referer, cookies=None):
    headers = {"User-Agent": WEB_HEADERS["User-Agent"], "Accept": "application/json", "Referer": referer}
    if cookies:
        headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
    url = f"{endpoint}?{urlencode(params)}" if params else endpoint
    request = Request(url, headers=headers)
    with build_opener(_NoRedirect()).open(request, timeout=15) as response:
        return json.load(response)


def _check_cancelled(cancelled):
    if cancelled.is_set():
        raise InterruptedError("导入已取消。")


def _seconds(value):
    parts = str(value or "").split(":")
    if not all(part.isdecimal() for part in parts):
        return 0
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def _identity(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def _song_list(text):
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or re.match(r"^共\s*\d+\s*首", line):
            continue
        if normalize_video_id(line) or re.fullmatch(r"(?:https?://)?(?:www\.|m\.)?(?:bilibili\.com|b23\.tv)/\S+", line):
            yield line
            continue
        line = re.sub(r"^\d{1,4}\s*[.、．:：]\s*|^0\d\s+", "", line)
        line, _, duration = re.sub(r"\s+(\d{1,2}:\d{2})$", r"\t\1", line).partition("\t")
        title, *artists = re.split(r"\s+[-–—－]\s*|\s*[-–—－]\s+", line, maxsplit=1)
        if not artists:
            title, *artists = re.split(r"[-–—－]", line, maxsplit=1)
        title = title.strip(' 「」《》“”"')
        if title:
            yield ImportSong(title, artists[0].strip() if artists else "", _seconds(duration))


def _file_song(path):
    stem = re.sub(r"^\d{1,3}\s*[.、]\s*|^0\d\s+", "", path.stem).strip()
    artist, separator, title = stem.partition(" - ")
    if not separator:
        title, artist = artist, ""
    try:
        audio = read_audio(path, easy=True)
    except (OSError, MutagenError):
        audio = None
    if audio is None:
        return ImportSong(title, artist)
    tags = audio.tags or {}
    tagged_title = getattr(tags.get("TIT2"), "text", None)
    tagged_artist = getattr(tags.get("TPE1"), "text", None)
    return ImportSong(
        str((tags.get("title") or tagged_title or [title])[0]).strip() or title,
        str((tags.get("artist") or tagged_artist or [artist])[0]).strip() or artist,
        round(getattr(audio.info, "length", 0)),
    )


def _local_playlist(files, cancelled):
    tracks = {}
    for filename in files:
        _check_cancelled(cancelled)
        path = Path(filename)
        if path.suffix[1:].lower() not in AUDIO_EXTENSIONS or not path.is_file():
            continue
        try:
            path = path.resolve(strict=True)
        except OSError:
            continue
        track_id = LOCAL_TRACK_PREFIX + sha256(os.fsencode(os.path.normcase(path))).hexdigest()
        if track_id in tracks:
            continue
        if len(tracks) >= _MAX_SONGS:
            raise ValueError("一次最多导入 5000 首歌曲。")
        song = _file_song(path)
        title = song.title or path.stem
        track = Track(
            bvid=track_id, title=title, author="", artist=song.artist,
            duration=duration_text(song.duration) if song.duration > 0 else "",
            cover_url="", page_url=path.as_uri(), video_title=title, page_count=1,
        )
        label = f"{title} · {song.artist}" if song.artist else title
        tracks[track_id] = (label, track)
    if not tracks:
        raise ValueError("没有找到可读取的本地音频文件。")
    return PlaylistPreview("本地音乐", tuple(tracks.values()))


def fetch_bili_favorite_folders(cookies, cancelled: Event):
    if not cookies.get("SESSDATA"):
        raise BilibiliError("请先在 EchoPlay 设置中登录 B 站账号。")
    _check_cancelled(cancelled)
    profile = _read_json(NAV_URL, {}, HOME_URL, cookies)
    account = profile.get("data") or {}
    uid = account.get("mid")
    if profile.get("code") != 0 or not account.get("isLogin") or type(uid) is not int or uid <= 0:
        raise BilibiliError("B 站登录会话已失效，请重新登录。")
    _check_cancelled(cancelled)
    response = _read_json("https://api.bilibili.com/x/v3/fav/folder/created/list-all",
                          {"up_mid": uid}, HOME_URL, cookies)
    if response.get("code") != 0:
        raise BilibiliError(response.get("message") or "无法读取 B 站收藏夹。")
    folders = {}
    for item in (response.get("data") or {}).get("list") or []:
        folder_id = item.get("id")
        title = str(item.get("title") or "").strip()
        if type(folder_id) is int and folder_id > 0 and title:
            count = item.get("media_count")
            folders.setdefault(folder_id, BiliFavoriteFolder(folder_id, title, count if type(count) is int else None))
    return tuple(folders.values())


def _favorite_track(item):
    title = item.get("title") or "不可用视频"
    bvid = normalize_video_id(str(item.get("bvid") or item.get("bv_id") or ""))
    if not bvid or not bvid.startswith("BV") or (item.get("attr") or 0) & 1:
        return title, None
    owner = item.get("upper") or {}
    cover = str(item.get("cover") or "")
    if cover.startswith("//"):
        cover = f"https:{cover}"
    duration = item.get("duration")
    page_count = item.get("page")
    uploader_id = owner.get("mid")
    published_at = item.get("pubtime")
    return title, Track(
        bvid=bvid, title=title, author=str(owner.get("name") or ""),
        duration=duration_text(duration if type(duration) is int and duration > 0 else 0),
        cover_url=cover, page_url=f"https://www.bilibili.com/video/{bvid}", video_title=title,
        page_count=page_count if type(page_count) is int and page_count > 0 else None,
        uploader_id=uploader_id if type(uploader_id) is int and uploader_id > 0 else None,
        published_at=published_at if type(published_at) is int and published_at > 0 else None,
    )


def _favorite_paused(error):
    cause = error.__cause__ or error
    return (isinstance(cause, HTTPError) and cause.code in (412, 429)
            or getattr(error, "code", None) in _FAVORITE_RATE_CODES or str(error) in SEARCH_PAUSE_MESSAGES)


def _favorite_transient(error):
    cause = error.__cause__ or error
    if isinstance(cause, HTTPError):
        return cause.code in (408, 500, 502, 503, 504)
    return (isinstance(cause, (URLError, TimeoutError, ConnectionError, IncompleteRead,
                              json.JSONDecodeError, _IncompleteFavoritePage))
            or getattr(error, "code", None) in (-500, -502, -503, -504))


def _retry_favorite_read(request, cancelled, progress, before_request=None):
    for attempt in range(2):
        _check_cancelled(cancelled)
        if before_request is not None:
            before_request()
        try:
            result = request()
        except (BilibiliError, OSError, ValueError, IncompleteRead) as exc:
            if attempt or not _favorite_transient(exc):
                raise
            if progress is not None:
                progress("B 站请求暂时失败，正在重试…")
            cancelled.wait(0.5)
        else:
            _check_cancelled(cancelled)
            return result


def _favorite_page(folder_id, page, cookies):
    response = _read_json("https://api.bilibili.com/x/v3/fav/resource/list",
                          {"media_id": folder_id, "pn": page, "ps": _FAVORITE_PAGE_SIZE,
                           "order": "mtime", "type": 0}, HOME_URL, cookies)
    code = response.get("code")
    if code != 0:
        raise BilibiliError(response.get("message") or "无法读取收藏夹，请检查权限或登录状态。", code=code)
    data = response.get("data")
    if not isinstance(data, dict) or "medias" not in data:
        raise _IncompleteFavoritePage("B 站未返回完整的收藏夹内容。")
    items = data.get("medias") or []
    if not items and data.get("has_more"):
        raise _IncompleteFavoritePage("收藏夹返回了空页，请稍后重试。")
    return tuple(_favorite_track(item) for item in items), bool(data.get("has_more"))


def _read_favorite_folder(folder, cookies, cancelled, cache, progress, job, *, expand_parts):
    seen = set()
    matches = []
    detail_failures = 0
    paused = False
    try:
        for page in range(1, 501):
            _check_cancelled(cancelled)
            key = (folder.id, page)
            checkpoint_key = f"folder:{folder.id}:{page}"
            cached = job.read(checkpoint_key) if job is not None else None
            if cached is not None:
                rows, has_more = cached
                cache.pages[key] = (tuple((label, Track(**data) if data else None) for label, data in rows), has_more)
            if key not in cache.pages:
                if paused:
                    return BiliFavoritePreview(folder, tuple(matches), _FAVORITE_PAUSED), True
                if progress is not None:
                    progress(f"正在读取「{folder.title}」第 {page} 页 · 已处理 {len(matches)} 条")
                cache.pages[key] = _retry_favorite_read(
                    lambda: _favorite_page(folder.id, page, cookies), cancelled, progress,
                    job.before_request if job is not None else None,
                )
                if job is not None:
                    rows, has_more = cache.pages[key]
                    job.save(checkpoint_key, ([(label, asdict(track) if track else None)
                                               for label, track in rows], has_more))
            items, has_more = cache.pages[key]
            for title, track in items:
                _check_cancelled(cancelled)
                if track is None:
                    matches.append((title, None))
                    continue
                if track.bvid in seen:
                    continue
                seen.add(track.bvid)
                if not expand_parts or track.page_count == 1:
                    matches.append((title, track))
                    continue
                try:
                    if not paused and track.bvid not in cache.parts:
                        parts_key = f"parts:{track.bvid}"
                        saved_parts = job.read(parts_key) if job is not None else None
                        if saved_parts is not None:
                            cache.parts[track.bvid] = tuple(Track(**data) for data in saved_parts)
                        else:
                            if progress is not None:
                                progress(f"正在读取「{folder.title}」的分 P · 已处理 {len(matches)} 条")
                            cache.parts[track.bvid] = tuple(_retry_favorite_read(
                                lambda: fetch_video_pages(track), cancelled, progress,
                                job.before_detail if job is not None else None,
                            ))
                            if job is not None:
                                job.save(parts_key, [asdict(part) for part in cache.parts[track.bvid]])
                except InterruptedError:
                    raise
                except (BilibiliError, OSError, ValueError, IncompleteRead) as exc:
                    if job is not None and (_favorite_paused(exc) or _favorite_transient(exc)):
                        raise
                    if _favorite_paused(exc):
                        paused = True
                    elif _favorite_transient(exc):
                        detail_failures += 1
                    else:
                        cache.parts[track.bvid] = ()
                        if job is not None:
                            job.save(f"parts:{track.bvid}", [])
                parts = cache.parts.get(track.bvid, ())
                if parts:
                    matches.extend((part.title, part) for part in parts)
                else:
                    matches.append((title, None))
            if job is not None:
                job.count_page(checkpoint_key, len(items))
            if not has_more:
                error = _FAVORITE_PAUSED if paused else (
                    f"{detail_failures} 个视频的分 P 暂未读到，可再次点击预览重试。" if detail_failures else ""
                )
                return BiliFavoritePreview(folder, tuple(matches), error), paused
        raise ValueError("收藏夹超出单次可读取的范围。")
    except InterruptedError:
        raise
    except (BilibiliError, OSError, ValueError, IncompleteRead) as exc:
        if job is not None:
            raise
        paused = _favorite_paused(exc)
        error = _FAVORITE_PAUSED if paused else str(exc)
        return BiliFavoritePreview(folder, tuple(matches), error), paused


def prepare_bili_favorite_import(folders, cookies, cancelled: Event, cache=None, progress=None, job=None,
                                *, expand_parts=True):
    if cache is None:
        cache = BiliFavoritePreviewCache()
    previews = []
    paused = False
    for folder in folders:
        _check_cancelled(cancelled)
        if paused:
            previews.append(BiliFavoritePreview(folder, error="B 站暂时限制读取，尚未读取此收藏夹。"))
            continue
        preview, paused = _read_favorite_folder(folder, cookies, cancelled, cache, progress, job,
                                               expand_parts=expand_parts)
        previews.append(preview)
    return tuple(previews)


def _online_identity(text, cancelled):
    link = re.search(r"https?://[^\s<>“”]+", text)
    if not link:
        raise ValueError("请粘贴网易云音乐或 QQ 音乐的歌单分享链接。")
    url = link[0].rstrip("，。；）),")
    opener = build_opener(_NoRedirect())
    for _ in range(6):
        _check_cancelled(cancelled)
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or parts.hostname not in _ONLINE_HOSTS
                or parts.username or parts.password or parts.port not in (None, 80, 443)):
            break
        route = urlsplit(parts.fragment) if parts.fragment.startswith("/") else parts
        query = parse_qs(route.query)
        path_id = re.search(r"/playlist/(\d+)(?:[./]|$)", route.path)
        if "playlist" in route.path or "taoge" in route.path:
            playlist_id = (query.get("id") or query.get("disstid") or [path_id[1] if path_id else ""])[0]
            if playlist_id.isascii() and playlist_id.isdecimal():
                return ("netease" if parts.hostname.endswith("163.com") else "qq", playlist_id)
        try:
            with opener.open(Request(url, headers={"User-Agent": WEB_HEADERS["User-Agent"]}), timeout=15):
                break
        except HTTPError as exc:
            with exc:
                destination = exc.headers.get("Location")
                if not 300 <= exc.code < 400 or not destination:
                    break
            url = urljoin(url, destination)
    raise ValueError("未识别到在线歌单，请复制网易云音乐或 QQ 音乐的完整歌单链接。")


@dataclass(frozen=True)
class MusicChart:
    id: int
    name: str
    frequency: str
    updated_ms: int
    plays: int
    description: str
    group: str
    total: int = 0
    period: str = ""


def fetch_netease_charts():
    response = _read_json("https://music.163.com/api/toplist", {}, "https://music.163.com/")
    charts = [
        MusicChart(int(item["id"]), item["name"], item.get("updateFrequency") or "",
                   int(item.get("updateTime") or 0), int(item.get("playCount") or 0),
                   item.get("description") or "", "云音乐特色榜" if i < 5 else "全球媒体榜")
        for i, item in enumerate(response.get("list") or []) if item.get("id") and item.get("name")
    ]
    if response.get("code") != 200 or not charts:
        raise ValueError("无法读取网易云音乐排行榜。")
    return charts


QQ_RISING_CHART_ID = 62


def fetch_qq_chart(chart_id=QQ_RISING_CHART_ID, cancelled=None):
    if cancelled is not None:
        _check_cancelled(cancelled)
    url = f"https://y.qq.com/n/ryqq_v2/toplist/{int(chart_id)}"
    request = Request(url, headers={"User-Agent": WEB_HEADERS["User-Agent"]})
    with build_opener(_NoRedirect()).open(request, timeout=15) as response:
        page = response.read().decode("utf-8")
    charts, songs = _parse_qq_chart(page, chart_id)
    chart = next(item for item in charts if item.id == chart_id)
    _complete_qq_chart(chart, songs, cancelled)
    return charts, songs


def _complete_qq_chart(chart, songs, cancelled):
    # The public HTML contains only the leading rows. Keep those if detail loading fails.
    while chart.period and len(songs) < chart.total:
        if cancelled is not None:
            _check_cancelled(cancelled)
        offset = len(songs)
        params = {"topid": chart.id, "period": chart.period, "offset": offset,
                  "num": min(300, chart.total - offset)}
        request = {
            "detail": {"module": "musicToplist.ToplistInfoServer", "method": "GetDetail", "param": params},
            "comm": {"ct": 24, "cv": 0},
        }
        try:
            response = _read_json("https://u.y.qq.com/cgi-bin/musicu.fcg",
                                  {"format": "json", "data": json.dumps(request, separators=(",", ":"))},
                                  "https://y.qq.com/")
            detail = response["detail"]["data"]
            board = detail["data"]
            ranks = board["song"]
            if (not ranks or len(ranks) > params["num"] or int(board["topId"]) != chart.id
                    or board["period"] != chart.period
                    or any(int(row["rank"]) != i for i, row in enumerate(ranks, offset + 1))):
                return
            songs.extend(_qq_ranked_songs(ranks, detail.get("songInfoList")))
        except (OSError, IncompleteRead, ValueError, TypeError, KeyError):
            return


def _parse_qq_chart(page, chart_id):
    # Read the server-rendered data only. QQ uses JS undefined for missing highlights.
    state = re.search(r"window\.__INITIAL_DATA__\s*=\s*", page)
    if not state:
        raise ValueError("未找到 QQ 音乐排行榜数据。")
    source = page[state.end():].split("</script>", 1)[0]
    data, _ = json.JSONDecoder().raw_decode(re.sub(r':\s*undefined(?=\s*[,}])', ':null', source))
    if int(data["currentToplistId"]) != chart_id:
        raise ValueError("QQ 音乐返回的榜单与选择不符。")
    charts = []
    for group in data["topNavData"]:
        for item in group["toplist"]:
            key = int(item["topId"])
            if key == chart_id:
                item = data["data"]
            try:
                date = datetime.strptime(item["updateTime"], "%Y-%m-%d")
                updated = int(date.replace(tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)
            except (KeyError, TypeError, ValueError):
                updated = 0
            charts.append(MusicChart(
                key, unescape(item["title"]), item.get("updateTips") or "", updated,
                int(item.get("listenNum") or 0), unescape(re.sub("<[^>]+>", "\n", item.get("intro") or "")),
                group["groupName"], int(item.get("totalNum") or 0), item.get("period") or "",
            ))
    songs = _qq_ranked_songs(data["rankList"], data.get("songInfoList"))
    if not songs or not any(chart.id == chart_id for chart in charts):
        raise ValueError("QQ 音乐排行榜暂无数据。")
    return charts, songs


def _qq_ranked_songs(ranks, song_info):
    # The MV chart has rank entries but no songInfoList.
    details = {song["id"]: song for song in song_info or []}
    songs = []
    for rank in ranks:
        song = details.get(rank.get("songId"), {})
        artist = " / ".join(s["name"] for s in song.get("singer") or [] if s.get("name"))
        songs.append(ImportSong(unescape(song.get("title") or rank["title"]),
                                unescape(artist or rank.get("singerName") or ""), int(song.get("interval") or 0)))
    return songs


def fetch_netease_chart_songs(chart_id, cancelled):
    _check_cancelled(cancelled)
    _, songs = _netease_songs(chart_id, cancelled, chart=True)
    if not any(songs):
        raise ValueError("暂时无法读取该榜单曲目。")
    return songs


def _netease_songs(playlist_id, cancelled, *, chart=False):
    base = "https://music.163.com"
    ref = f"{base}/"
    params = {"id": playlist_id}
    if chart:
        params["n"] = 1000
    response = _read_json(f"{base}/api/v6/playlist/detail", params, ref)
    playlist = response.get("playlist")
    if response.get("code") != 200 or not playlist:
        raise ValueError("无法读取网易云歌单，请确认歌单已公开。")
    tracks = playlist.get("tracks") or []
    ids = list(dict.fromkeys(item["id"] for item in playlist.get("trackIds") or tracks if item.get("id")))
    if len(ids) > _MAX_SONGS:
        raise ValueError("一次最多导入 5000 首歌曲。")
    def parse_song(song):
        artist = " / ".join(item["name"] for item in song.get("ar", []) if item.get("name"))
        return ImportSong(song["name"], artist, (song.get("dt") or 0) // 1000)

    songs = {item["id"]: parse_song(item) for item in tracks if item.get("id") and item.get("name")} if chart else {}
    missing = [key for key in ids if key not in songs]
    for offset in range(0, len(missing), 100):
        _check_cancelled(cancelled)
        refs = json.dumps([{"id": item} for item in missing[offset:offset + 100]], separators=(",", ":"))
        details = _read_json(f"{base}/api/v3/song/detail", {"c": refs}, ref)
        if details.get("code") != 200:
            raise ValueError("网易云歌单曲目读取失败，请稍后重试。")
        for song in details.get("songs", []):
            if song.get("name"):
                songs[song.get("id")] = parse_song(song)
    return playlist.get("name") or "网易云音乐歌单", [songs.get(item) for item in ids]


def _qq_songs(playlist_id, cancelled):
    items = {}
    name = "QQ 音乐歌单"
    for offset in range(0, _MAX_SONGS, 100):
        _check_cancelled(cancelled)
        params = {"type": 1, "json": 1, "utf8": 1, "onlysong": 0, "nosign": 1,
                  "disstid": playlist_id, "format": "json", "g_tk": 5381, "platform": "yqq",
                  "song_begin": offset, "song_num": 100}
        response = _read_json("https://i.y.qq.com/qzone-music/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg",
                              params, "https://y.qq.com/")
        playlists = response.get("cdlist") or []
        if response.get("code") != 0 or response.get("subcode") or not playlists:
            raise ValueError("无法读取 QQ 音乐歌单，请确认歌单已公开。")
        playlist = playlists[0]
        name = playlist.get("dissname") or name
        total = int(playlist.get("total_song_num") or playlist.get("songnum") or 0)
        if total > _MAX_SONGS:
            raise ValueError("一次最多导入 5000 首歌曲。")
        batch = playlist.get("songlist") or []
        prior = len(items)
        for index, item in enumerate(batch):
            song = item.get("musicData") or item
            title = song.get("songname") or song.get("name")
            key = song.get("songmid") or song.get("songid") or offset + index
            artist = " / ".join(entry["name"] for entry in song.get("singer", []) if entry.get("name"))
            items[key] = ImportSong(title, artist, int(song.get("interval") or 0)) if title else None
        if len(items) == prior or len(batch) < 100 or (total and offset + len(batch) >= total):
            break
    return name, list(items.values())


def _search_import_keyword(keyword, cancelled, before_request=None):
    last_error = None
    for index, candidate in enumerate(search_keyword_candidates(keyword)):
        _check_cancelled(cancelled)
        if before_request is not None:
            before_request(first_keyword=index == 0)
        try:
            results = search_videos(candidate, page=1)
        except BilibiliError as exc:
            if str(exc) in SEARCH_PAUSE_MESSAGES:
                raise
            last_error = exc
        else:
            if results or getattr(results, "has_more", False):
                return results
    if last_error is not None:
        raise last_error
    return []


def _without_parentheses(text):
    parts = []
    start = depth = 0
    for index, char in enumerate(text):
        if char in "(（":
            if depth == 0:
                parts.append(text[start:index])
                start = index
            depth += 1
        elif char in ")）" and depth:
            depth -= 1
            if depth == 0:
                start = index + 1
    parts.append(text[start:])
    cleaned = "".join(parts)
    return " ".join(cleaned.split()) if cleaned != text else text


def _online_song_result(song, cancelled, used_tracks, before_request, *, retry_unmatched=False):
    keyword = "·".join(part for part in (song.title, song.artist) if part)
    title = _without_parentheses(song.title)
    artist = _without_parentheses(song.artist)
    fallback = "·".join(part for part in (title, artist) if part)
    keywords = (keyword, fallback) if title and fallback != keyword else (keyword,)
    start = 1 if retry_unmatched else 0
    for index, candidate in enumerate(keywords[start:], start):
        _check_cancelled(cancelled)
        if before_request is not None:
            before_request(first_keyword=index == 0)
        results = search_videos(candidate, page=1)
        if results:
            track = results[0]
            if track.playlist_id in used_tracks:
                continue
            used_tracks.add(track.playlist_id)
            return replace(track, title=song.title, artist=song.artist or None,
                           is_part_title_renamed=True, is_video_title_renamed=True)
    return None


def _song_list_result(song, cancelled, used_tracks, page_counts, before_request=None, before_detail=None):
    keyword = f"{song.title} - {song.artist}" if song.artist else song.title
    results = [track for track in _search_import_keyword(keyword, cancelled, before_request)
               if track.playlist_id not in used_tracks]
    if not results:
        return None
    selected = results[0]
    for track in results:
        if not _HI_RES_TITLE.search(track.title) or "合集" in track.title:
            continue
        _check_cancelled(cancelled)
        count = track.page_count
        if count is None:
            if track.bvid not in page_counts:
                try:
                    if before_detail is not None:
                        before_detail()
                    page_counts[track.bvid] = fetch_video_from_url(track.page_url).page_count
                except BilibiliError as exc:
                    if _favorite_paused(exc):
                        if before_detail is not None:
                            raise
                        break
                    page_counts[track.bvid] = None
            count = page_counts[track.bvid]
        if count == 1:
            selected = replace(track, page_count=count)
            break
    used_tracks.add(selected.playlist_id)
    return replace(selected, title=song.title, artist=song.artist or None,
                   is_part_title_renamed=True, is_video_title_renamed=(selected.page_count or 1) == 1)


def _video_from_list(value, before_detail=None):
    video_id = normalize_video_id(value)
    url = f"https://www.bilibili.com/video/{video_id}" if video_id else value
    if before_detail is not None:
        before_detail()
    track = fetch_video_from_url(url)
    page = parse_qs(urlsplit(url).query).get("p", ["1"])[0]
    if page.isascii() and page.isdecimal() and int(page) > 1:
        if before_detail is not None:
            before_detail()
        return next((part for part in fetch_video_pages(track) if part.page_number == int(page)), None)
    return track


def read_online_playlist(text, cancelled):
    if len(text) > 1_000_000:
        raise ValueError("输入内容过长，请分批导入。")
    provider, playlist_id = _online_identity(text, cancelled)
    read_songs = _netease_songs if provider == "netease" else _qq_songs
    return read_songs(playlist_id, cancelled)


def prepare_playlist_import(source, text, files, cancelled: Event, job=None):
    if source == "files":
        return _local_playlist(files, cancelled)
    if len(text) > 1_000_000:
        raise ValueError("输入内容过长，请分批导入。")
    saved_source = job.read("songs") if job is not None else None
    if saved_source is not None:
        name, rows = saved_source
        songs = [ImportSong(**song) if isinstance(song, dict) else song for song in rows]
    elif source == "online":
        name, songs = read_online_playlist(text, cancelled)
    else:
        name, songs = "导入的歌单", _song_list(text)
    if job is not None:
        if saved_source is None:
            songs = list(songs)
            job.save("songs", (name, [asdict(song) if isinstance(song, ImportSong) else song for song in songs]))
        job.set_total(len(songs))
    matches = []
    seen = set()
    saved_matches = job.read_matches() if job is not None else {}
    used_tracks = {Track(**row[1]).playlist_id for row in saved_matches.values() if row[1] is not None}
    page_counts = {}
    before_request = job.before_request if job is not None else None
    before_detail = job.before_detail if job is not None else None
    for index, song in enumerate(songs):
        _check_cancelled(cancelled)
        if job is not None:
            job.report(index, "正在匹配 B 站音源…")
        if song is None:
            matches.append(("来源未返回歌曲资料", None))
            continue
        key = song if isinstance(song, str) else (_identity(song.title), _identity(song.artist))
        if key in seen:
            continue
        seen.add(key)
        row_key = f"match:{index}"
        saved = saved_matches.get(row_key)
        # Older online checkpoints did not run the fallback for an already-used result.
        retry_unmatched = source == "online" and saved is not None and saved[1] is None and len(saved) == 2
        if saved is not None and not retry_unmatched:
            label, data = saved[:2]
            track = Track(**data) if data else None
            matches.append((label, track))
            continue
        if isinstance(song, str):
            try:
                match = _video_from_list(song, before_detail)
            except BilibiliError as exc:
                if _favorite_paused(exc) or (job is not None and _favorite_transient(exc)):
                    raise
                match = None
            if match is not None:
                used_tracks.add(match.playlist_id)
            matches.append((song, match))
        else:
            label = f"{song.title} · {song.artist}" if song.artist else song.title
            if source == "text":
                match = _song_list_result(song, cancelled, used_tracks, page_counts, before_request, before_detail)
            else:
                match = _online_song_result(song, cancelled, used_tracks, before_request,
                                            retry_unmatched=retry_unmatched)
            matches.append((label, match))
        if len(matches) > _MAX_SONGS:
            raise ValueError("一次最多导入 5000 首歌曲。")
        if job is not None:
            label, track = matches[-1]
            saved_row = (label, asdict(track) if track else None)
            job.save(row_key, (*saved_row, True) if source == "online" else saved_row)
    if not matches:
        raise ValueError("没有找到可读取的歌曲。")
    return PlaylistPreview(name, tuple(matches))
