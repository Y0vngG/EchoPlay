from dataclasses import dataclass


LOCAL_TRACK_PREFIX = "local-"


@dataclass(frozen=True)
class CreatorSubscription:
    uploader_id: int
    name: str
    avatar_url: str = ""
    followers: int | None = None


@dataclass(frozen=True)
class VideoChapter:
    start_ms: int
    end_ms: int
    title: str


@dataclass(frozen=True)
class Track:
    bvid: str
    title: str
    author: str
    duration: str
    cover_url: str
    page_url: str
    page_number: int = 1
    part_title: str = ""
    is_standalone: bool = False
    video_title: str = ""
    is_video_title_renamed: bool = False
    is_part_title_renamed: bool = False
    artist: str | None = None
    page_count: int | None = None
    uploader_id: int | None = None
    published_at: int | None = None

    @property
    def is_local(self) -> bool:
        return self.bvid.startswith(LOCAL_TRACK_PREFIX)

    @property
    def display_artist(self) -> str:
        return self.author if self.artist is None else self.artist

    @property
    def track_id(self) -> tuple[str, int]:
        return self.bvid, self.page_number

    @property
    def playlist_id(self) -> tuple[str, int, bool]:
        return self.bvid, self.page_number, self.is_standalone

    @property
    def playback_id(self) -> str:
        return f"{self.bvid}:{self.page_number}:{int(self.is_standalone)}"


