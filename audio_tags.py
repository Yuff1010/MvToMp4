import mimetypes
from dataclasses import dataclass
from pathlib import Path

from mutagen import File as MutagenFile
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, COMM, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK, ID3, ID3NoHeaderError
from mutagen.wave import WAVE


SUPPORTED_AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac"}
SUPPORTED_COVER_EXTENSIONS = {".jpg", ".jpeg", ".png"}
COVER_EXTENSION_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
}


@dataclass
class AudioMetadata:
    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    track_number: str = ""
    year: str = ""
    genre: str = ""
    comment: str = ""


@dataclass
class AudioFileInfo:
    format_name: str = ""
    size_bytes: int = 0
    duration_seconds: float = 0.0
    has_cover: bool = False
    cover_mime: str = ""


@dataclass
class CoverArtInfo:
    has_cover: bool = False
    mime: str = ""


@dataclass
class EmbeddedCover:
    data: bytes
    mime: str

    @property
    def extension(self) -> str:
        return COVER_EXTENSION_BY_MIME.get(self.mime.lower(), ".bin")


def ensure_supported_audio_file(file_path: str | Path) -> Path:
    path = Path(file_path).expanduser()
    if path.suffix.lower() not in SUPPORTED_AUDIO_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_AUDIO_EXTENSIONS))
        raise ValueError(f"当前只支持编辑以下音频格式: {supported}")
    if not path.exists():
        raise FileNotFoundError(f"文件不存在: {path}")
    return path


def ensure_supported_cover_file(file_path: str | Path) -> Path:
    path = Path(file_path).expanduser()
    if path.suffix.lower() not in SUPPORTED_COVER_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_COVER_EXTENSIONS))
        raise ValueError(f"当前只支持以下封面图片格式: {supported}")
    if not path.exists():
        raise FileNotFoundError(f"封面文件不存在: {path}")
    return path


def load_audio_metadata(file_path: str | Path) -> AudioMetadata:
    path = ensure_supported_audio_file(file_path)
    suffix = path.suffix.lower()
    if suffix == ".flac":
        return _load_flac_metadata(path)
    return _load_id3_metadata(path, suffix)


def get_audio_file_info(file_path: str | Path) -> AudioFileInfo:
    path = ensure_supported_audio_file(file_path)
    suffix = path.suffix.lower()
    if suffix == ".flac":
        audio = FLAC(path)
        cover_info = _get_flac_cover_info(audio)
    else:
        tags = _load_id3_tags(path, suffix, create=False)
        audio = WAVE(path) if suffix == ".wav" else MutagenFile(path)
        cover_info = _get_id3_cover_info(tags)

    duration = getattr(getattr(audio, "info", None), "length", 0.0) if audio is not None else 0.0
    return AudioFileInfo(
        format_name=suffix.removeprefix(".").upper(),
        size_bytes=path.stat().st_size,
        duration_seconds=float(duration or 0.0),
        has_cover=cover_info.has_cover,
        cover_mime=cover_info.mime,
    )


def get_embedded_cover(file_path: str | Path) -> EmbeddedCover | None:
    path = ensure_supported_audio_file(file_path)
    suffix = path.suffix.lower()
    if suffix == ".flac":
        audio = FLAC(path)
        return _get_flac_cover(audio)

    tags = _load_id3_tags(path, suffix, create=False)
    return _get_id3_cover(tags)


def export_embedded_cover(file_path: str | Path, destination: str | Path) -> Path:
    path = ensure_supported_audio_file(file_path)
    cover = get_embedded_cover(path)
    if cover is None:
        raise RuntimeError("当前音频文件没有嵌入封面。")

    output_path = Path(destination).expanduser()
    if output_path.suffix.lower() != cover.extension:
        output_path = output_path.with_suffix(cover.extension)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(cover.data)
    return output_path


def save_audio_metadata(
    file_path: str | Path,
    metadata: AudioMetadata,
    *,
    cover_image_path: str | Path | None = None,
    remove_cover: bool = False,
) -> None:
    path = ensure_supported_audio_file(file_path)
    suffix = path.suffix.lower()
    cover_path = ensure_supported_cover_file(cover_image_path) if cover_image_path else None
    if suffix == ".flac":
        _save_flac_metadata(path, metadata, cover_path=cover_path, remove_cover=remove_cover)
        return
    _save_id3_metadata(path, metadata, suffix, cover_path=cover_path, remove_cover=remove_cover)


def _join_values(value: list[str] | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(str(item) for item in value if item)
    return str(value)


def _cover_mime_from_path(cover_path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(cover_path.name)
    return mime_type or "image/jpeg"


def _load_id3_tags(path: Path, suffix: str, *, create: bool) -> ID3:
    if suffix == ".mp3":
        try:
            return ID3(path)
        except ID3NoHeaderError:
            return ID3()
    if suffix == ".wav":
        audio = WAVE(path)
        if audio.tags is None:
            if create:
                audio.add_tags()
            else:
                return ID3()
        return audio.tags if audio.tags is not None else ID3()
    raise ValueError(f"不支持的音频格式: {suffix}")


def _get_id3_text(tags: ID3, frame_name: str) -> str:
    frames = tags.getall(frame_name)
    if not frames:
        return ""
    return _join_values(getattr(frames[0], "text", ""))


def _set_id3_text(tags: ID3, frame_name: str, value: str) -> None:
    frame_map = {
        "TIT2": TIT2,
        "TPE1": TPE1,
        "TALB": TALB,
        "TPE2": TPE2,
        "TRCK": TRCK,
        "TDRC": TDRC,
        "TCON": TCON,
    }
    tags.delall(frame_name)
    cleaned = value.strip()
    if not cleaned:
        return
    tags.add(frame_map[frame_name](encoding=3, text=[cleaned]))


def _get_id3_cover(tags: ID3) -> EmbeddedCover | None:
    apic_frames = tags.getall("APIC")
    if not apic_frames:
        return None
    frame = apic_frames[0]
    return EmbeddedCover(data=frame.data, mime=frame.mime or "image/jpeg")


def _get_id3_cover_info(tags: ID3) -> CoverArtInfo:
    cover = _get_id3_cover(tags)
    if cover is None:
        return CoverArtInfo()
    return CoverArtInfo(has_cover=True, mime=cover.mime)


def _set_id3_cover(tags: ID3, cover_path: Path | None, *, remove_cover: bool) -> None:
    if not remove_cover and cover_path is None:
        return

    tags.delall("APIC")
    if remove_cover or cover_path is None:
        return

    tags.add(
        APIC(
            encoding=3,
            mime=_cover_mime_from_path(cover_path),
            type=3,
            desc="Cover",
            data=cover_path.read_bytes(),
        )
    )


def _load_id3_metadata(path: Path, suffix: str) -> AudioMetadata:
    tags = _load_id3_tags(path, suffix, create=False)
    comment_frames = tags.getall("COMM")
    comment = _join_values(comment_frames[0].text) if comment_frames else ""
    return AudioMetadata(
        title=_get_id3_text(tags, "TIT2"),
        artist=_get_id3_text(tags, "TPE1"),
        album=_get_id3_text(tags, "TALB"),
        album_artist=_get_id3_text(tags, "TPE2"),
        track_number=_get_id3_text(tags, "TRCK"),
        year=_get_id3_text(tags, "TDRC"),
        genre=_get_id3_text(tags, "TCON"),
        comment=comment,
    )


def _save_id3_metadata(
    path: Path,
    metadata: AudioMetadata,
    suffix: str,
    *,
    cover_path: Path | None,
    remove_cover: bool,
) -> None:
    tags = _load_id3_tags(path, suffix, create=True)

    _set_id3_text(tags, "TIT2", metadata.title)
    _set_id3_text(tags, "TPE1", metadata.artist)
    _set_id3_text(tags, "TALB", metadata.album)
    _set_id3_text(tags, "TPE2", metadata.album_artist)
    _set_id3_text(tags, "TRCK", metadata.track_number)
    _set_id3_text(tags, "TDRC", metadata.year)
    _set_id3_text(tags, "TCON", metadata.genre)

    tags.delall("COMM")
    if metadata.comment.strip():
        tags.add(COMM(encoding=3, lang="eng", desc="", text=[metadata.comment.strip()]))

    _set_id3_cover(tags, cover_path, remove_cover=remove_cover)
    tags.update_to_v23()
    tags.save(path, v2_version=3)


def _load_flac_metadata(path: Path) -> AudioMetadata:
    audio = FLAC(path)
    return AudioMetadata(
        title=_join_values(audio.get("title")),
        artist=_join_values(audio.get("artist")),
        album=_join_values(audio.get("album")),
        album_artist=_join_values(audio.get("albumartist")),
        track_number=_join_values(audio.get("tracknumber")),
        year=_join_values(audio.get("date")),
        genre=_join_values(audio.get("genre")),
        comment=_join_values(audio.get("comment")),
    )


def _set_flac_text(audio: FLAC, key: str, value: str) -> None:
    cleaned = value.strip()
    if cleaned:
        audio[key] = [cleaned]
    else:
        audio.pop(key, None)


def _select_flac_picture(audio: FLAC) -> Picture | None:
    if not audio.pictures:
        return None
    for picture in audio.pictures:
        if picture.type == 3:
            return picture
    return audio.pictures[0]


def _get_flac_cover(audio: FLAC) -> EmbeddedCover | None:
    picture = _select_flac_picture(audio)
    if picture is None:
        return None
    return EmbeddedCover(data=picture.data, mime=picture.mime or "image/jpeg")


def _get_flac_cover_info(audio: FLAC) -> CoverArtInfo:
    cover = _get_flac_cover(audio)
    if cover is None:
        return CoverArtInfo()
    return CoverArtInfo(has_cover=True, mime=cover.mime)


def _set_flac_cover(audio: FLAC, cover_path: Path | None, *, remove_cover: bool) -> None:
    if not remove_cover and cover_path is None:
        return

    audio.clear_pictures()
    if remove_cover or cover_path is None:
        return

    picture = Picture()
    picture.mime = _cover_mime_from_path(cover_path)
    picture.type = 3
    picture.desc = "Cover"
    picture.data = cover_path.read_bytes()
    audio.add_picture(picture)


def _save_flac_metadata(
    path: Path,
    metadata: AudioMetadata,
    *,
    cover_path: Path | None,
    remove_cover: bool,
) -> None:
    audio = FLAC(path)
    if audio.tags is None:
        audio.add_tags()

    _set_flac_text(audio, "title", metadata.title)
    _set_flac_text(audio, "artist", metadata.artist)
    _set_flac_text(audio, "album", metadata.album)
    _set_flac_text(audio, "albumartist", metadata.album_artist)
    _set_flac_text(audio, "tracknumber", metadata.track_number)
    _set_flac_text(audio, "date", metadata.year)
    _set_flac_text(audio, "genre", metadata.genre)
    _set_flac_text(audio, "comment", metadata.comment)
    _set_flac_cover(audio, cover_path, remove_cover=remove_cover)
    audio.save()
