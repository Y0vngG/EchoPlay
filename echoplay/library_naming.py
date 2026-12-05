from dataclasses import dataclass, replace
import re
from unicodedata import category

from echoplay.models import Track


@dataclass(frozen=True)
class TitleSuggestions:
    title: str
    artist: str
    phrases: list[str]


_BRACKETED = re.compile(r"\[[^\[\]]*\]|【[^【】]*】|\([^()]*\)|（[^（）]*）")
_LISTENING_PROMO = r"(?:[数千百十\d]+万级)?装备试听|(?:耳机|音响|无损|高音质)试听"
_AUDIO_QUALITY = re.compile(
    r"\b(?:hi[-\s]?res|flac|alac|wav|dsd|\d+(?:\.\d+)?\s*(?:khz|hz|bits?|kbps)|[48]k)\b"
    rf"|无损|高音质|{_LISTENING_PROMO}",
    re.IGNORECASE,
)
_LEADING_PROMO = re.compile(rf"^(?:{_LISTENING_PROMO})(?:\s*[:：]\s*|\s+)")
# The standard library's re module has no equivalent of Kotlin's \p{IsHan}.
_HAN = (
    r"\u2e80-\u2e99\u2e9b-\u2ef3\u2f00-\u2fd5\u3005\u3007\u3021-\u3029\u3038-\u303b"
    r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufa6d\ufa70-\ufad9"
    r"\U00016fe2-\U00016fe3\U00016ff0-\U00016ff6"
    r"\U00020000-\U0002a6df\U0002a700-\U0002b81d\U0002b820-\U0002cead"
    r"\U0002ceb0-\U0002ebe0\U0002ebf0-\U0002ee5d\U0002f800-\U0002fa1d"
    r"\U00030000-\U0003134a\U00031350-\U00033479"
)
_TITLE_SEPARATOR = re.compile(
    r"\s*[|｜／—]+\s*|\s+[-–−－/·•]+\s*|\s*[-–−－/·•]+\s+"
    rf"|(?<=[{_HAN}])[-–−－](?=[{_HAN}])"
)
_QUOTED = re.compile(r"《(?P<book>[^《》]+)》|「(?P<single>[^「」]+)」|『(?P<double>[^『』]+)』")
_TITLE_LABEL = re.compile(r"^(?:歌曲名称|歌曲名|曲名|song|title)\s*[:：]\s*(.+)$", re.IGNORECASE)
_ARTIST_LABEL = re.compile(r"^(?:歌手|演唱|原唱|artist|vocals?)\s*[:：]\s*(.+)$", re.IGNORECASE)
_PHRASE_SEPARATOR = re.compile(r"[.【】“”\-]")


def _normalized_phrases(phrases: list[str]) -> list[str]:
    unique = {}
    for phrase in phrases:
        phrase = phrase.strip()
        if phrase and not _AUDIO_QUALITY.fullmatch(phrase):
            unique.setdefault(phrase.lower(), phrase)
    return list(unique.values())


def _separated_phrases(phrases: list[str]) -> list[str]:
    return [segment.strip() for phrase in phrases
            for segment in _PHRASE_SEPARATOR.split(phrase) if segment.strip()]


def library_add_phrases(phrases: list[str]) -> list[str]:
    segments = _separated_phrases(phrases)
    words = [word for segment in segments for word in segment.split(" ")]
    return [
        phrase for phrase in _normalized_phrases(phrases + segments + words)
        if len(phrase) != 1 or category(phrase)[0] not in "PS"
    ]


def _unquote(value: str) -> str:
    match = _QUOTED.fullmatch(value)
    return match.group(match.lastgroup).strip() if match else value


def suggest_library_title(video_title: str) -> TitleSuggestions:
    cleaned = _BRACKETED.sub(
        lambda match: " " if _AUDIO_QUALITY.search(match[0]) else match[0], video_title
    )
    cleaned = _LEADING_PROMO.sub("", re.sub(r"\s+", " ", cleaned).strip())
    quotes = list(_QUOTED.finditer(cleaned))
    protected = [match.span() for match in quotes + list(_BRACKETED.finditer(cleaned))]
    parts = []
    start = 0
    for separator in _TITLE_SEPARATOR.finditer(cleaned):
        if any(left <= separator.start() < right for left, right in protected):
            continue
        parts.append(cleaned[start:separator.start()].strip())
        start = separator.end()
    parts.append(cleaned[start:].strip())

    named_title = named_artist = None
    quoted_phrases = [match.group(match.lastgroup).strip() for match in quotes]
    quoted_phrases = [phrase for phrase in quoted_phrases if phrase]
    phrases = quoted_phrases.copy()
    for part in parts:
        title = _TITLE_LABEL.fullmatch(part)
        artist = _ARTIST_LABEL.fullmatch(part)
        if title:
            if named_title is None:
                named_title = _unquote(title[1])
            phrases.append(_unquote(title[1]))
        elif artist:
            if named_artist is None:
                named_artist = artist[1]
            phrases.append(_unquote(artist[1]))
        else:
            start = 0
            for quote in _QUOTED.finditer(part):
                phrases.append(part[start:quote.start()])
                start = quote.end()
            phrases.append(part[start:])

    # A separator alone gives no indication of which phrase is the artist.
    if named_title is None:
        named_title = quoted_phrases[0] if len(quoted_phrases) == 1 else cleaned or video_title.strip()
    return TitleSuggestions(named_title, named_artist or "", _normalized_phrases(phrases))


def corresponding_suggestion(sample: list[str], phrases: list[str], suggestion: str) -> str | None:
    selected = suggestion.casefold()
    if len(sample) == len(phrases):
        for original, target in zip(sample, phrases):
            if original.casefold() == selected:
                return target

    sample_segments = _separated_phrases(sample)
    segments = _separated_phrases(phrases)
    if len(sample_segments) != len(segments):
        return None

    for original, target in zip(sample_segments, segments):
        if original.casefold() == selected:
            return target

    for original, target in zip(sample_segments, segments):
        words = original.split(" ")
        for index, word in enumerate(words):
            if word.casefold() != selected:
                continue
            # An edge word can correspond to a longer title in another part.
            prefix = " ".join(words[:index] + [""])
            suffix = " ".join([""] + words[index + 1:])
            end = len(target) - len(suffix)
            if (end > len(prefix) and target.casefold().startswith(prefix.casefold())
                    and target.casefold().endswith(suffix.casefold())):
                return target[len(prefix):end].strip()
            target_words = target.split(" ")
            if len(target_words) == len(words):
                return target_words[index]
            break
    return None


def name_collection_tracks(
    pages: list[Track], collection_title: str, title: str, artist: str,
    title_from_suggestion: bool, artist_overridden: bool, *, reference: Track | None = None,
) -> list[Track]:
    if reference is None or not any(page.page_number == reference.page_number for page in pages):
        reference = pages[0]
    sample = (suggest_library_title(reference.part_title or f"P{reference.page_number}").phrases
              if title_from_suggestion else [])

    named_pages = []
    for page in pages:
        if page.page_number == reference.page_number:
            named_pages.append(replace(
                page, title=title, part_title=title, artist=artist,
                video_title=collection_title, is_video_title_renamed=True, is_part_title_renamed=True,
            ))
            continue
        original_title = page.part_title or f"P{page.page_number}"
        phrases = suggest_library_title(original_title).phrases if title_from_suggestion else []
        part_title = corresponding_suggestion(sample, phrases, title) if title_from_suggestion else None
        part_artist = artist if artist_overridden and artist else page.artist
        named_pages.append(replace(
            page, title=part_title or original_title, artist=part_artist,
            part_title=part_title or page.part_title, video_title=collection_title,
            is_video_title_renamed=True, is_part_title_renamed=part_title is not None,
        ))
    return named_pages
