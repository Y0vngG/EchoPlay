from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, Request, build_opener, urlopen
import html
import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace
import json
import re
import ssl
import time

from echoplay.models import Track, duration_text
from echoplay.services.stream_quality import has_active_vip
from echoplay.services.wbi import mixin_key, sign_query


SEARCH_API_URL = "https://api.bilibili.com/x/web-interface/search/type"
SEARCH_PAGE_URL = "https://search.bilibili.com/all"
SEARCH_SUGGEST_URL = "https://s.search.bilibili.com/main/suggest"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
HOME_URL = "https://www.bilibili.com/"
SEARCH_VERIFICATION_MESSAGE = "B 站要求验证本次搜索请求，请稍后重试。"
SEARCH_BLOCKED_MESSAGE = "B 站暂时限制了搜索请求，请稍后重试。"
SEARCH_RATE_LIMIT_MESSAGE = "B 站限制了搜索请求频率，请稍后重试。"
SEARCH_PAUSE_MESSAGES = frozenset((
    SEARCH_VERIFICATION_MESSAGE, SEARCH_BLOCKED_MESSAGE, SEARCH_RATE_LIMIT_MESSAGE,
))
_SEARCH_VERIFICATION_HEADER = "x-bili-gaia-vvoucher"

WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://search.bilibili.com/",
    "Origin": "https://search.bilibili.com",
}


class BilibiliError(RuntimeError):
    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code


class SearchResults(list[Track]):
    def __init__(self, tracks: list[Track], *, has_more: bool | None, total: int | None = None):
        super().__init__(tracks)
        self.has_more = has_more
        self.total = total


class _SearchVerificationRequired(BilibiliError):
    def __init__(self):
        super().__init__(SEARCH_VERIFICATION_MESSAGE)


def _get_json(url: str, headers: dict[str, str] | None = None) -> dict:
    request = Request(url, headers={"User-Agent": "EchoPlay/0.1", **(headers or {})})
    try:
        with urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise BilibiliError(f"请求 B 站失败：{exc}") from exc
    if payload.get("code") != 0:
        code = payload.get("code")
        raise BilibiliError(payload.get("message") or f"B 站返回错误码 {code}", code=code)
    return payload.get("data") or {}


@dataclass(frozen=True)
class MusicChartEntry:
    rank: int
    song: str
    heat: int
    track: Track


def fetch_music_chart() -> tuple[int, list[MusicChartEntry]]:
    base = "https://api.bilibili.com/x/copyright-music-publicity/toplist"
    headers = {**WEB_HEADERS, "Referer": "https://www.bilibili.com/v/popular/music",
               "Origin": "https://www.bilibili.com"}
    periods = _get_json(f"{base}/all_period?list_type=1", headers).get("list") or {}
    now = time.time()
    latest = max(
        (item for year in periods.values() for item in year
         if item.get("ID") and 0 < int(item.get("publish_time") or 0) <= now),
        key=lambda item: int(item["publish_time"]), default=None,
    )
    if latest is None:
        raise BilibiliError("未找到已发布的音乐榜")
    data = _get_json(f"{base}/music_list?list_id={int(latest['ID'])}", headers)
    entries = []
    for item in data.get("list") or []:
        bvid = item.get("creation_bvid")
        if not bvid:
            continue
        song = item.get("music_title") or item["creation_title"]
        title = item.get("creation_title") or song
        track = Track(
            bvid=bvid, title=title, video_title=title, artist=item.get("singer"),
            author=item.get("creation_nickname") or "", uploader_id=_uploader_id(item.get("creation_up")),
            duration=duration_text(int(item.get("creation_duration") or 0)),
            cover_url=(item.get("creation_cover") or item.get("mv_cover") or "").replace("http://", "https://", 1),
            page_url=f"https://www.bilibili.com/video/{bvid}",
        )
        entries.append(MusicChartEntry(int(item["rank"]), song, int(item.get("heat") or 0), track))
    if not entries:
        raise BilibiliError("暂无可播放的榜单视频")
    # Bilibili spells the period number "priod" in all_period.
    return int(latest["priod"]), sorted(entries, key=lambda entry: entry.rank)


def fetch_account_profile(cookies: dict[str, str]) -> tuple[str, str, bool]:
    headers = dict(WEB_HEADERS)
    headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
    data = _get_json(NAV_URL, headers)
    if not data.get("isLogin"):
        raise BilibiliError("B 站登录会话已失效，请重新登录。")
    nickname = str(data.get("uname") or "").strip()
    if not nickname:
        raise BilibiliError("B 站未返回当前账号昵称。")
    avatar_url = str(data.get("face") or "").strip()
    return nickname, avatar_url, has_active_vip(data)


def fetch_account_avatar(url: str) -> bytes:
    if not url:
        raise BilibiliError("B 站未返回当前账号头像地址。")
    if url.startswith("//"):
        url = f"https:{url}"
    if urlparse(url).scheme not in {"http", "https"} or not urlparse(url).netloc:
        raise BilibiliError("B 站返回的账号头像地址无效。")
    request = Request(
        url,
        headers={
            "User-Agent": WEB_HEADERS["User-Agent"],
            "Referer": HOME_URL,
        },
    )
    try:
        with urlopen(request, timeout=10) as response:
            image_data = response.read(4 * 1024 * 1024 + 1)
    except Exception as exc:
        raise BilibiliError(f"下载 B 站账号头像失败：{exc}") from exc
    if len(image_data) > 4 * 1024 * 1024:
        raise BilibiliError("B 站账号头像文件超过 4 MB。")
    if not image_data:
        raise BilibiliError("B 站返回了空账号头像。")
    return image_data


def normalize_video_id(value: str) -> str | None:
    if re.fullmatch(r"(?i:bv)[0-9A-Za-z]{10}", value):
        return "BV" + value[2:]
    if re.fullmatch(r"(?i:av)[0-9]+", value):
        return value.lower()
    return None


def search_keyword_candidates(keyword: str) -> tuple[str, ...]:
    keyword = keyword.strip()
    if normalize_video_id(keyword) is not None:
        return (keyword,)
    compact = "".join(keyword.split())
    return tuple(dict.fromkeys((keyword, compact, keyword.upper(), compact.upper())))


def is_video_link(value: str) -> bool:
    return value.lower().startswith((
        "http://", "https://", "b23.tv/", "bilibili.com/", "www.bilibili.com/", "m.bilibili.com/",
    ))


def _video_link_url(value: str):
    try:
        url = urlparse(value)
        if url.scheme in {"http", "https"} and url.hostname and url.netloc.lower() == url.hostname:
            return url
    except ValueError:
        pass
    raise BilibiliError("请输入有效的 B 站视频链接。")


class _ManualVideoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _resolve_video_link(value: str) -> str:
    url = _video_link_url(value)
    if url.hostname == "b23.tv":
        opener = build_opener(_ManualVideoRedirect())
        for _ in range(3):
            request = Request(url.geturl(), headers={"User-Agent": WEB_HEADERS["User-Agent"]})
            try:
                with opener.open(request, timeout=5):
                    break
            except HTTPError as exc:
                location = exc.headers.get("Location")
                exc.close()
                if exc.code not in {301, 302, 303, 307, 308} or not location:
                    break
                url = _video_link_url(urljoin(url.geturl(), location))
                if url.hostname != "b23.tv":
                    break
            except URLError as exc:
                raise BilibiliError("无法读取 B 站短链接，请检查网络后重试。") from exc
    if url.hostname != "bilibili.com" and not url.hostname.endswith(".bilibili.com"):
        raise BilibiliError("请输入有效的 B 站视频链接。")
    video_id = normalize_video_id(url.path.removeprefix("/video/").rstrip("/"))
    if not url.path.startswith("/video/") or video_id is None:
        raise BilibiliError("无法识别该视频链接，请使用 B 站视频播放页链接。")
    return video_id


def fetch_video_from_url(video_url: str) -> Track:
    video_url = video_url.strip()
    if "://" not in video_url:
        video_url = f"https://{video_url}"
    return _fetch_video_by_id(_resolve_video_link(video_url))


def _uploader_id(value) -> int | None:
    if type(value) is int and 0 < value < 2**63:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        number = int(value)
        return number if 0 < number < 2**63 else None
    return None


def _publication_timestamp(value) -> int | None:
    return value if type(value) is int and 0 < value < 253402272000 else None


def _fetch_video_by_id(video_id: str) -> Track:
    query_key = "bvid" if video_id.startswith("BV") else "aid"
    query_value = video_id[2:] if query_key == "aid" else video_id
    query = urlencode({query_key: query_value})
    data = _get_json(f"https://api.bilibili.com/x/web-interface/view?{query}")
    bvid = str(data.get("bvid") or "")
    title = str(data.get("title") or "").strip()
    if not bvid or not title:
        raise BilibiliError("B 站未返回完整的视频信息，无法加入曲库。")

    cover_url = str(data.get("pic") or "")
    if cover_url.startswith("//"):
        cover_url = f"https:{cover_url}"
    duration_seconds = int(data.get("duration") or 0)
    duration = duration_text(duration_seconds)
    owner = data.get("owner") or {}
    pages = data.get("pages")
    return Track(
        bvid=bvid,
        title=title,
        author=str(owner.get("name") or ""),
        duration=duration,
        cover_url=cover_url,
        page_url=f"https://www.bilibili.com/video/{bvid}",
        video_title=title,
        page_count=len(pages) if isinstance(pages, list) and pages else None,
        uploader_id=_uploader_id(owner.get("mid")),
        published_at=_publication_timestamp(data.get("pubdate")),
    )


def fetch_video_pages(track: Track) -> list[Track]:
    data = _get_json(
        f"https://api.bilibili.com/x/web-interface/view?{urlencode({'bvid': track.bvid})}"
    )
    pages = data.get("pages") or []
    if not pages:
        raise BilibiliError("B 站未返回该视频的分 P 信息。")

    video_title = str(data.get("title") or track.title).strip()
    owner = data.get("owner") or {}
    author = str(owner.get("name") or track.author)
    uploader_id = _uploader_id(owner.get("mid")) or track.uploader_id
    published_at = _publication_timestamp(data.get("pubdate")) or track.published_at
    page_tracks: list[Track] = []
    for page_data in pages:
        page_number = int(page_data.get("page") or 0)
        part_title = str(page_data.get("part") or "").strip()
        if page_number < 1:
            continue
        title = f"{video_title} - P{page_number}"
        if part_title and part_title != video_title:
            title = f"{title} {part_title}"
        duration_seconds = int(page_data.get("duration") or 0)
        duration = duration_text(duration_seconds)
        page_tracks.append(
            Track(
                bvid=track.bvid,
                title=title,
                author=author,
                duration=duration,
                cover_url=track.cover_url,
                page_url=f"https://www.bilibili.com/video/{track.bvid}/?p={page_number}",
                page_number=page_number,
                part_title=part_title,
                video_title=video_title,
                uploader_id=uploader_id,
                published_at=published_at,
            )
        )
    if not page_tracks:
        raise BilibiliError("B 站返回的分 P 信息无效。")
    return [replace(page, page_count=len(page_tracks)) for page in page_tracks]


class _SearchSession:
    def __init__(self):
        self.lock = threading.Lock()
        self.opener = None
        self.cookies = CookieJar()
        self.creator_key: tuple[str, float] | None = None
        self.results: OrderedDict[tuple[str, int, int], tuple[float, dict]] = OrderedDict()


_SEARCH_SESSIONS = OrderedDict()
_SEARCH_SESSIONS_LOCK = threading.Lock()
_SEARCH_RESULTS_TTL = 30
_SEARCH_RESULTS_MAX_PAGES = 24
_SEARCH_TLS_RETRY_DELAY = 0.4
_COVER_CACHE = OrderedDict()
_COVER_CACHE_LOCK = threading.Lock()
_COVER_CACHE_BYTES = 16 * 1024 * 1024


def _search_session(cookies):
    identity = hashlib.sha256(json.dumps(cookies or {}, sort_keys=True).encode()).digest()
    with _SEARCH_SESSIONS_LOCK:
        session = _SEARCH_SESSIONS.pop(identity, None) or _SearchSession()
        _SEARCH_SESSIONS[identity] = session
        while len(_SEARCH_SESSIONS) > 4:
            _SEARCH_SESSIONS.popitem(last=False)
    return session


def cached_cover(url):
    with _COVER_CACHE_LOCK:
        data = _COVER_CACHE.pop(url, None)
        if data is not None:
            _COVER_CACHE[url] = data
        return data


def cover_cache_bytes() -> int:
    with _COVER_CACHE_LOCK:
        return sum(map(len, _COVER_CACHE.values()))


def clear_cover_cache() -> None:
    with _COVER_CACHE_LOCK:
        _COVER_CACHE.clear()


def _cache_cover(url, data):
    with _COVER_CACHE_LOCK:
        _COVER_CACHE.pop(url, None)
        _COVER_CACHE[url] = data
        total = sum(len(value) for value in _COVER_CACHE.values())
        while total > _COVER_CACHE_BYTES or len(_COVER_CACHE) > 128:
            _, removed = _COVER_CACHE.popitem(last=False)
            total -= len(removed)


def search_videos(
    keyword: str,
    limit: int = 20,
    cookies: dict[str, str] | None = None,
    page: int = 1,
) -> SearchResults:
    if page < 1:
        raise ValueError("搜索页码必须大于零。")
    keyword = keyword.strip()
    if not keyword:
        raise ValueError("请输入搜索关键词。")
    limit = min(max(limit, 1), 50)
    video_id = normalize_video_id(keyword)
    if video_id is not None:
        tracks = [_fetch_video_by_id(video_id)] if page == 1 else []
        return SearchResults(tracks, has_more=False, total=1)
    session = _search_session(cookies)
    cache_key = (keyword, limit, page)

    try:
        request_headers = dict(WEB_HEADERS, Referer=HOME_URL, Origin=HOME_URL.rstrip("/"))
        if cookies:
            request_headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
        with session.lock:
            cached = session.results.get(cache_key)
            if cached is not None and time.monotonic() < cached[0]:
                session.results.move_to_end(cache_key)
                data = cached[1]
            else:
                data = _request_search_page(session, keyword, limit, page, request_headers)
                session.results[cache_key] = (time.monotonic() + _SEARCH_RESULTS_TTL, data)
                session.results.move_to_end(cache_key)
                while len(session.results) > _SEARCH_RESULTS_MAX_PAGES:
                    session.results.popitem(last=False)
    except HTTPError as exc:
        if exc.code == 412:
            raise BilibiliError(SEARCH_BLOCKED_MESSAGE) from exc
        if exc.code == 429:
            raise BilibiliError(SEARCH_RATE_LIMIT_MESSAGE) from exc
        raise BilibiliError(f"B 站搜索请求失败：HTTP {exc.code}") from exc
    except URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError):
            raise BilibiliError("无法连接 B 站搜索服务，请检查网络或系统代理后重试。") from exc
        raise BilibiliError(f"请求 B 站搜索服务失败：{exc.reason}") from exc
    except BilibiliError:
        raise
    except Exception as exc:
        raise BilibiliError(f"无法准备 B 站访客搜索请求：{exc}") from exc

    results = data.get("result") or []
    tracks: dict[str, Track] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        bvid = item.get("bvid")
        if not isinstance(bvid, str) or not re.fullmatch(r"BV[0-9A-Za-z]+", bvid) or bvid in tracks:
            continue
        title = html.unescape(re.sub(
            r"</?em\b[^>]*>", "", str(item.get("title") or ""), flags=re.I,
        )).strip() or bvid
        duration = str(item.get("duration") or "")
        cover = str(item.get("pic") or "").strip()
        if cover.startswith("//"):
            cover = f"https:{cover}"
        tracks[bvid] = Track(
            bvid=bvid,
            title=title,
            author=str(item.get("author") or "").strip(),
            duration=duration,
            cover_url=cover,
            page_url=f"https://www.bilibili.com/video/{bvid}",
            video_title=title,
            uploader_id=_uploader_id(item.get("mid")),
            published_at=_publication_timestamp(item.get("pubdate")),
        )
    total = data.get("numResults")
    return SearchResults(
        list(tracks.values()), has_more=_search_page_has_more(data, page),
        total=total if type(total) is int and total >= 0 else None,
    )


def fetch_search_suggestions(keyword: str) -> list[str]:
    query = urlencode({
        "term": keyword, "main_ver": "v1", "func": "suggest", "suggest_type": "accurate",
        "sub_type": "tag", "tag_num": 8, "highlight": "",
    })
    request = Request(f"{SEARCH_SUGGEST_URL}?{query}", headers={
        "User-Agent": WEB_HEADERS["User-Agent"], "Referer": WEB_HEADERS["Referer"],
    })
    try:
        with urlopen(request, timeout=3) as response:
            payload = json.loads(response.read(64 * 1024))
        if payload.get("code") != 0:
            return []
        tags = (payload.get("result") or {}).get("tag") or []
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(tags, list):
        return []
    words = {}
    for tag in tags:
        if isinstance(tag, dict):
            word = tag.get("value") or tag.get("term")
            if isinstance(word, str) and 0 < len(word.strip()) <= 100:
                words.setdefault(word.strip(), None)
                if len(words) == 8:
                    break
    return list(words)


def _search_page_has_more(data: dict, page: int) -> bool | None:
    total_pages = data.get("numPages")
    if isinstance(total_pages, int) and total_pages > 0:
        return page < total_pages
    page_size = data.get("pagesize")
    total_results = data.get("numResults")
    if isinstance(page_size, int) and page_size > 0 and isinstance(total_results, int) and total_results >= 0:
        return page * page_size < total_results
    return None


def _request_search_page(session: _SearchSession, keyword: str, limit: int, page: int, headers: dict[str, str]) -> dict:
    opener = _prepare_public_session(session, headers)
    query = urlencode({
        "search_type": "video",
        "keyword": keyword,
        "page": page,
        "pagesize": limit,
    })
    return _open_api_json(opener, f"{SEARCH_API_URL}?{query}", headers)


def _prepare_public_session(session: _SearchSession, headers: dict[str, str]):
    if session.opener is None:
        opener = build_opener(HTTPCookieProcessor(session.cookies))
        homepage = Request(HOME_URL, headers=dict(headers, Accept="text/html"))
        _read_search_response(opener, homepage, max_bytes=0, check_verification=True)
        session.opener = opener
    return session.opener


def fetch_creator_profile(uploader_id: int) -> tuple[str, str, int | None]:
    session = _search_session(None)
    headers = dict(WEB_HEADERS, Referer=HOME_URL, Origin=HOME_URL.rstrip("/"))
    query = urlencode({"mid": uploader_id})
    with session.lock:
        opener = _prepare_public_session(session, headers)
        data = _open_api_json(opener, f"https://api.bilibili.com/x/web-interface/card?{query}", headers)
    card = data.get("card") or {}
    followers = data.get("follower", card.get("fans"))
    return str(card.get("name") or ""), str(card.get("face") or ""), (
        followers if type(followers) is int and followers >= 0 else None
    )


def fetch_creator_videos(
    uploader_id: int, page: int, order: str, author: str, cookies: dict[str, str] | None = None,
    *, keyword: str = "",
) -> SearchResults:
    session = _search_session(cookies)
    headers = dict(WEB_HEADERS, Referer=HOME_URL, Origin=HOME_URL.rstrip("/"))
    page_size = 30
    with session.lock:
        opener = _prepare_public_session(session, headers)
        if cookies:
            request = Request(NAV_URL)
            session.cookies.add_cookie_header(request)
            visitor = request.get_header("Cookie", "")
            session_cookies = dict(field.strip().split("=", 1) for field in visitor.split(";") if "=" in field)
            session_cookies.update(cookies)
            headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in session_cookies.items())
        key = session.creator_key
        if key is None or key[1] <= time.monotonic():
            nav = _open_api_json(opener, NAV_URL, headers, allow_guest_nav=True)
            key = (mixin_key(nav), time.monotonic() + 600)
            session.creator_key = key
        params = {
            "mid": uploader_id, "pn": page, "ps": page_size,
            "order": "click" if order == "click" else "pubdate",
        }
        if term := keyword.strip():
            params["keyword"] = term
        query = sign_query(params, key[0])
        try:
            data = _open_api_json(opener, f"https://api.bilibili.com/x/space/wbi/arc/search?{query}", headers)
        except HTTPError as exc:
            if exc.code == 412:
                raise BilibiliError(SEARCH_BLOCKED_MESSAGE) from exc
            if exc.code == 429:
                raise BilibiliError(SEARCH_RATE_LIMIT_MESSAGE) from exc
            raise
    videos = (data.get("list") or {}).get("vlist") or []
    tracks = []
    for video in videos:
        bvid = normalize_video_id(str(video.get("bvid") or ""))
        if bvid is None or not bvid.startswith("BV"):
            continue
        title = str(video.get("title") or bvid)
        cover = str(video.get("pic") or "")
        tracks.append(Track(
            bvid, title, str(video.get("author") or author), str(video.get("length") or ""),
            f"https:{cover}" if cover.startswith("//") else cover,
            f"https://www.bilibili.com/video/{bvid}", video_title=title, uploader_id=uploader_id,
            published_at=_publication_timestamp(video.get("created")),
        ))
    total = (data.get("page") or {}).get("count")
    total = total if type(total) is int and total >= 0 else None
    return SearchResults(tracks, has_more=bool(videos) and (
        page * page_size < total if total is not None else len(videos) >= page_size
    ), total=total)


def check_creator_updates(targets, cookies, cancelled, report):
    """Count public uploads since each subscription was last viewed."""
    for uploader_id, author, since in targets:
        if cancelled.is_set():
            return
        page = 1
        checked = set()
        unread = set()
        try:
            while not cancelled.is_set():
                results = fetch_creator_videos(uploader_id, page, "pubdate", author, cookies)
                if cancelled.is_set():
                    return
                ids = {track.bvid for track in results}
                if results.has_more and not (ids - checked):
                    break
                checked.update(ids)
                dated = [track for track in results if track.published_at is not None]
                unread.update(track.bvid for track in dated if track.published_at > since)
                if not results.has_more or any(track.published_at <= since for track in dated):
                    report((uploader_id, since, len(unread)))
                    break
                page += 1
                if cancelled.wait(0.5):
                    return
        except BilibiliError as exc:
            if str(exc) in SEARCH_PAUSE_MESSAGES:
                return
        except HTTPError as exc:
            if exc.code in (412, 429):
                return
        except OSError:
            pass
        if cancelled.wait(0.5):
            return


def search_creator_public_videos(uploader_id: int, author: str, page: int, *, keyword: str = "") -> SearchResults:
    keyword = keyword.strip()
    video_id = normalize_video_id(keyword)
    query = keyword if video_id else f"{author} {keyword}".strip()
    results = search_videos(query, page=page)
    terms = keyword.casefold().split() if video_id is None else []
    return SearchResults(
        [track for track in results
         if track.uploader_id == uploader_id and all(term in track.title.casefold() for term in terms)],
        has_more=results.has_more,
    )


def _read_search_response(opener, request: Request, *, max_bytes: int = -1, check_verification: bool = False) -> bytes:
    for attempt in range(2):
        try:
            with opener.open(request, timeout=15) as response:
                if check_verification and response.headers.get(_SEARCH_VERIFICATION_HEADER):
                    raise _SearchVerificationRequired()
                return response.read(max_bytes)
        except HTTPError as exc:
            if check_verification and exc.headers is not None and exc.headers.get(_SEARCH_VERIFICATION_HEADER):
                raise _SearchVerificationRequired() from exc
            raise
        except OSError as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if not isinstance(reason, ssl.SSLEOFError) and not (
                isinstance(reason, ssl.SSLError)
                and getattr(reason, "reason", None) == "UNEXPECTED_EOF_WHILE_READING"
            ):
                raise
            if attempt:
                raise BilibiliError("与 B 站的 HTTPS 连接中途断开，请检查网络或系统代理后重试。") from exc
            time.sleep(_SEARCH_TLS_RETRY_DELAY)


def _open_api_json(opener, url: str, headers: dict[str, str] | None = None, *, allow_guest_nav=False) -> dict:
    request = Request(url, headers=headers or WEB_HEADERS)
    try:
        body = _read_search_response(opener, request, check_verification=True)
        payload = json.loads(body.decode("utf-8"))
    except HTTPError as exc:
        if exc.code in (412, 429):
            raise
        raise BilibiliError(f"B 站接口返回 HTTP {exc.code}") from exc
    except (URLError, BilibiliError):
        raise
    except Exception as exc:
        raise BilibiliError(f"请求 B 站搜索接口失败：{exc}") from exc
    data = payload.get("data") or {}
    if isinstance(data, dict) and "v_voucher" in data:
        raise _SearchVerificationRequired()
    code = payload.get("code")
    if allow_guest_nav and code == -101 and isinstance(data.get("wbi_img"), dict):
        return data
    if code != 0:
        if code in (-352, -412):
            raise BilibiliError(SEARCH_BLOCKED_MESSAGE, code=code)
        if code in (-429, -509, -799):
            raise BilibiliError(SEARCH_RATE_LIMIT_MESSAGE, code=code)
        raise BilibiliError(payload.get("message") or f"B 站返回错误码 {code}")
    return data


def fetch_cover(track: Track, *, refresh: bool = False) -> tuple[str, bytes]:
    url = track.cover_url.strip()
    if url.startswith("//"):
        url = f"https:{url}"
    if not url:
        return track.bvid, b""
    existing = None if refresh else cached_cover(url)
    if existing is not None:
        return track.bvid, existing
    try:
        request = Request(
            url,
            headers={"User-Agent": WEB_HEADERS["User-Agent"], "Referer": HOME_URL},
        )
        with urlopen(request, timeout=10) as response:
            image_data = response.read(4 * 1024 * 1024 + 1)
        if len(image_data) > 4 * 1024 * 1024:
            image_data = b""
        if image_data:
            _cache_cover(url, image_data)
        return track.bvid, image_data
    except Exception:
        return track.bvid, b""
