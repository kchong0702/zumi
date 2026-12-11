import json
from collections.abc import Sequence
from importlib.metadata import version

from youtube_transcript_api import (
    CouldNotRetrieveTranscript,
    FetchedTranscript,
    NoTranscriptFound,
    YouTubeTranscriptApi,
)

from src.infrastructure.persistence import SourceKind
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.lines import flat
from src.infrastructure.sources.types import Extracted


def youtube_transcript(video: str, languages: Sequence[str]) -> FetchedTranscript:
    """The captions of a YouTube video in the first of languages it has, else in its
    first language; raises SourceUnreadable when it has none"""
    try:
        listed = YouTubeTranscriptApi().list(video)
        try:
            transcript = listed.find_transcript(languages)
        except NoTranscriptFound:
            transcript = next(iter(listed))
        return transcript.fetch()
    except (CouldNotRetrieveTranscript, StopIteration, OSError) as error:
        raise SourceUnreadable(
            f"YouTube gave no captions for the video {video}"
        ) from error


def _clock(seconds: float) -> str:
    """seconds as m:ss, or h:mm:ss from an hour on"""
    minutes, second = divmod(int(seconds), 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours}:{minute:02}:{second:02}" if hours else f"{minute}:{second:02}"


def caption_lines(fetched: FetchedTranscript) -> tuple[Extracted, bytes]:
    """A video's captions, one line each starting with its time, such as [1:23], and
    the captions as the site gave them, as JSON"""
    return (
        Extracted(
            kind=SourceKind.transcript,
            lines=tuple(
                f"[{_clock(caption.start)}] {flat(caption.text)}"
                for caption in fetched
                if flat(caption.text)
            ),
            extractor=f"youtube-transcript-api {version('youtube-transcript-api')}",
            title=f"YouTube video {fetched.video_id}, captions in {fetched.language}",
            canonical_url=f"https://www.youtube.com/watch?v={fetched.video_id}",
        ),
        json.dumps(fetched.to_raw_data()).encode(),
    )
