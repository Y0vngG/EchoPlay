from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen
import html
import hashlib
import threading
from collections import OrderedDict
from dataclasses import replace
import json
import re
import ssl
import time

from echoplay.models import Track
from echoplay.services.stream_quality import has_active_vip
from echoplay.services.wbi import mixin_key, sign_query


WBI_SEARCH_URL = "https://api.bilibili.com/x/web-interface/wbi/search/type"
SEARCH_PAGE_URL = "https://search.bilibili.com/all"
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
    pass


class SearchResults(list[Track]):
    def __init__(self, tracks: list[Track], *, has_more: bool | None):
        super().__init__(tracks)
        self.has_more = has_more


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
        raise BilibiliError(payload.get("message") or f"B 站返回错误码 {payload.get('code')}")
    return payload.get("data") or {}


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


def fetch_video_from_url(video_url: str) -> Track:
    parsed_url = urlparse(video_url.strip())
    hostname = (parsed_url.hostname or "").lower()
    if (
        parsed_url.scheme not in {"http", "https"}
        or not (hostname == "bilibili.com" or hostname.endswith(".bilibili.com"))
    ):
        raise BilibiliError("请输入有效的 B 站视频链接。")

    match = re.fullmatch(r"/video/(BV[0-9A-Za-z]{10}|av[0-9]+)/?", parsed_url.path)
    if not match:
        raise BilibiliError("无法识别该视频链接，请使用 B 站视频播放页链接。")

    video_id = match.group(1)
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
    hours, remainder = divmod(duration_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    duration = (
        f"{hours}:{minutes:02d}:{seconds:02d}"
        if hours
        else f"{minutes}:{seconds:02d}"
    )
    owner = data.get("owner") or {}
    return Track(
        bvid=bvid,
        title=title,
        author=str(owner.get("name") or ""),
        duration=duration,
        cover_url=cover_url,
        page_url=f"https://www.bilibili.com/video/{bvid}",
        video_title=title,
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
        hours, remainder = divmod(duration_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        duration = (
            f"{hours}:{minutes:02d}:{seconds:02d}"
            if hours
            else f"{minutes}:{seconds:02d}"
        )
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
            )
        )
    if not page_tracks:
        raise BilibiliError("B 站返回的分 P 信息无效。")
    return [replace(page, page_count=len(page_tracks)) for page in page_tracks]


class _SearchSession:
    def __init__(self):
        self.lock = threading.Lock()
        self.opener = None
        self.key = None
        self.expires_at = 0
        self.results: OrderedDict[tuple[str, int, int], tuple[float, dict]] = OrderedDict()


_SEARCH_SESSIONS = OrderedDict()
_SEARCH_SESSIONS_LOCK = threading.Lock()
_SEARCH_SESSION_TTL = 600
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
    limit: int = 30,
    cookies: dict[str, str] | None = None,
    page: int = 1,
) -> SearchResults:
    if page < 1:
        raise ValueError("搜索页码必须大于零。")
    session = _search_session(cookies)
    cache_key = (keyword, limit, page)

    try:
        request_headers = dict(WEB_HEADERS)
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
        session.expires_at = 0
        if exc.code == 412:
            raise BilibiliError(SEARCH_BLOCKED_MESSAGE) from exc
        if exc.code == 429:
            raise BilibiliError(SEARCH_RATE_LIMIT_MESSAGE) from exc
        raise BilibiliError(f"B 站搜索请求失败：HTTP {exc.code}") from exc
    except URLError as exc:
        session.expires_at = 0
        if isinstance(exc.reason, ConnectionRefusedError):
            raise BilibiliError("无法连接 B 站搜索服务，请检查网络或系统代理后重试。") from exc
        raise BilibiliError(f"请求 B 站搜索服务失败：{exc.reason}") from exc
    except _SearchVerificationRequired:
        raise
    except BilibiliError:
        session.expires_at = 0
        raise
    except Exception as exc:
        session.expires_at = 0
        raise BilibiliError(f"无法准备 B 站访客搜索请求：{exc}") from exc

    results = data.get("result") or []
    tracks: list[Track] = []
    for item in results:
        bvid = item.get("bvid")
        if not bvid:
            continue
        title = html.unescape(re.sub(r"</?em[^>]*>", "", str(item.get("title", ""))))
        duration = str(item.get("duration", ""))
        cover = str(item.get("pic", ""))
        if cover.startswith("//"):
            cover = f"https:{cover}"
        tracks.append(Track(
            bvid=bvid,
            title=title,
            author=str(item.get("author", "")),
            duration=duration,
            cover_url=cover,
            page_url=f"https://www.bilibili.com/video/{bvid}",
        ))
    return SearchResults(tracks, has_more=_search_page_has_more(data, page))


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
    if session.opener is None or time.monotonic() >= session.expires_at:
        session.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        _read_search_response(session.opener, Request(HOME_URL, headers=headers), max_bytes=4096)
        session.key = mixin_key(_open_nav_data(session.opener, headers))
        session.expires_at = time.monotonic() + _SEARCH_SESSION_TTL
    params = {
        "search_type": "video",
        "keyword": keyword,
        "page": page,
        "page_size": limit,
        "order": "totalrank",
        "web_location": 1550101,
        "wts": int(time.time()),
    }
    query = sign_query(params, session.key, clean_values=False)
    return _open_api_json(session.opener, f"{WBI_SEARCH_URL}?{query}", headers)


def _read_search_response(opener, request: Request, *, max_bytes: int = -1, check_verification: bool = False) -> bytes:
    for attempt in range(2):
        try:
            with opener.open(request, timeout=15) as response:
                if check_verification and response.headers.get(_SEARCH_VERIFICATION_HEADER):
                    raise _SearchVerificationRequired()
                return response.read(max_bytes)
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


def _open_api_json(opener, url: str, headers: dict[str, str] | None = None) -> dict:
    request = Request(url, headers=headers or WEB_HEADERS)
    try:
        body = _read_search_response(opener, request, check_verification=True)
        payload = json.loads(body.decode("utf-8"))
    except HTTPError as exc:
        if exc.headers is not None and exc.headers.get(_SEARCH_VERIFICATION_HEADER):
            raise _SearchVerificationRequired() from exc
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
    if code != 0:
        if code in (-352, -412):
            raise BilibiliError(SEARCH_BLOCKED_MESSAGE)
        if code == -429:
            raise BilibiliError(SEARCH_RATE_LIMIT_MESSAGE)
        raise BilibiliError(payload.get("message") or f"B 站返回错误码 {code}")
    return data


def _open_nav_data(opener, headers: dict[str, str] | None = None) -> dict:
    request = Request(NAV_URL, headers=headers or WEB_HEADERS)
    try:
        payload = json.loads(_read_search_response(opener, request).decode("utf-8"))
    except HTTPError as exc:
        if exc.code in (412, 429):
            raise
        raise BilibiliError(f"获取 B 站搜索签名信息失败：HTTP {exc.code}") from exc
    except (URLError, BilibiliError):
        raise
    except Exception as exc:
        raise BilibiliError(f"获取 B 站搜索签名信息失败：{exc}") from exc
    data = payload.get("data") or {}
    if not data.get("wbi_img"):
        raise BilibiliError("B 站未返回 WBI 搜索签名信息。")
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
