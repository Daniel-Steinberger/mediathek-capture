"""Session-Persistenz: Ordnerlayout, session.json, Segmentlisten, lokale Playlists.

Layout eines Session-Ordners:
    <recordings>/sessions/<id>/
        session.json
        segments_video.json / segments_audio.json
        segments/video/*.ts  segments/audio/*.aac ...
        local_video.m3u8 / local_audio.m3u8
        preview.mkv
        export/
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from ..models import Channel, RecordingSession, Rendition, SegmentRef, TrackState
from ..storage.paths import atomic_write_text


def _slug(text: str) -> str:
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip()
    return re.sub(r"[\s_-]+", "-", text)[:60] or "aufnahme"


def segment_ext(url: str) -> str:
    suffix = Path(urlsplit(url).path).suffix
    return suffix if suffix else ".ts"


def local_name_for(n: int, url: str) -> str:
    return f"{n:010d}{segment_ext(url)}"


class SessionStore:
    def __init__(self, recordings_dir: Path):
        self.base = recordings_dir / "sessions"

    def path(self, session_id: str) -> Path:
        return self.base / session_id

    def create(
        self,
        channel: Channel,
        title: str,
        master_url: str,
        video: Rendition | None,
        audio: Rendition | None,
        target_start: datetime | None = None,
        target_end: datetime | None = None,
        epg_ref: dict | None = None,
    ) -> RecordingSession:
        created = datetime.now().astimezone()
        base_id = f"{created:%Y%m%d-%H%M%S}_{channel.id}_{_slug(title)}"
        session_id = base_id
        i = 1
        while self.path(session_id).exists():
            i += 1
            session_id = f"{base_id}-{i}"
        session = RecordingSession(
            id=session_id,
            channel_id=channel.id,
            channel_name=channel.name,
            title=title,
            created_at=created,
            master_url=master_url,
            video=TrackState(rendition=video) if video else None,
            audio=TrackState(rendition=audio) if audio else None,
            target_start=target_start,
            target_end=target_end,
            epg_ref=epg_ref,
        )
        for kind, _ in session.tracks:
            self.segment_dir(session_id, kind).mkdir(parents=True, exist_ok=True)
        (self.path(session_id) / "export").mkdir(parents=True, exist_ok=True)
        self.save(session)
        return session

    def save(self, session: RecordingSession) -> None:
        atomic_write_text(
            self.path(session.id) / "session.json",
            session.model_dump_json(indent=2),
        )

    def load(self, session_id: str) -> RecordingSession:
        raw = (self.path(session_id) / "session.json").read_text("utf-8")
        return RecordingSession.model_validate_json(raw)

    def resolve(self, id_fragment: str) -> RecordingSession:
        """Session per (Teil-)ID finden, bequem für die CLI."""
        if (self.path(id_fragment) / "session.json").exists():
            return self.load(id_fragment)
        matches = [s for s in self.list_ids() if id_fragment in s]
        if len(matches) == 1:
            return self.load(matches[0])
        if not matches:
            raise KeyError(f"Keine Session zu {id_fragment!r}")
        raise KeyError(f"Mehrdeutig ({id_fragment!r}): {', '.join(matches)}")

    def list_ids(self) -> list[str]:
        if not self.base.exists():
            return []
        return sorted(
            p.name for p in self.base.iterdir() if (p / "session.json").exists()
        )

    def list_sessions(self) -> list[RecordingSession]:
        return [self.load(sid) for sid in self.list_ids()]

    # --- Segmente ---

    def segment_dir(self, session_id: str, kind: str) -> Path:
        return self.path(session_id) / "segments" / kind

    def _segments_file(self, session_id: str, kind: str) -> Path:
        return self.path(session_id) / f"segments_{kind}.json"

    def load_segments(self, session_id: str, kind: str) -> dict[int, SegmentRef]:
        f = self._segments_file(session_id, kind)
        if not f.exists():
            return {}
        data = json.loads(f.read_text("utf-8"))
        segs = [SegmentRef(**entry) for entry in data]
        return {s.n: s for s in segs}

    def save_segments(self, session_id: str, kind: str, segs: dict[int, SegmentRef]) -> None:
        data = [segs[n].model_dump(mode="json") for n in sorted(segs)]
        atomic_write_text(self._segments_file(session_id, kind), json.dumps(data, indent=1))

    # --- Lokale VOD-Playlist für ffmpeg/mpv ---

    def write_local_playlist(
        self, session: RecordingSession, kind: str, segs: dict[int, SegmentRef]
    ) -> Path:
        track = session.video if kind == "video" else session.audio
        assert track is not None
        done = [segs[n] for n in sorted(segs) if segs[n].state == "done"]
        max_dur = max((s.duration or 6.0 for s in done), default=6.0)

        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:6",
            f"#EXT-X-TARGETDURATION:{int(max_dur) + 1}",
            "#EXT-X-PLAYLIST-TYPE:VOD",
            "#EXT-X-MEDIA-SEQUENCE:0",
        ]
        if track.init_local_name:
            lines.append(f'#EXT-X-MAP:URI="segments/{kind}/{track.init_local_name}"')
        prev_n = None
        for seg in done:
            # Lücke (fehlende Segmente) oder markierte Discontinuity
            if seg.discontinuity or (prev_n is not None and seg.n != prev_n + 1):
                lines.append("#EXT-X-DISCONTINUITY")
            lines.append(f"#EXTINF:{seg.duration or 6.0:.5f},")
            lines.append(f"segments/{kind}/{seg.local_name}")
            prev_n = seg.n
        lines.append("#EXT-X-ENDLIST")

        out = self.path(session.id) / f"local_{kind}.m3u8"
        atomic_write_text(out, "\n".join(lines) + "\n")
        return out

    def coverage(self, session_id: str, kind: str) -> tuple[int, int, int]:
        """(done, missing, gesamt) für eine Spur."""
        segs = self.load_segments(session_id, kind)
        done = sum(1 for s in segs.values() if s.state == "done")
        missing = sum(1 for s in segs.values() if s.state == "missing")
        return done, missing, len(segs)
