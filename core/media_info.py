"""
Media information extractor - extracts technical details from video files
using MediaInfo (pymediainfo).

Every field is converted defensively: one unparsable value (e.g. a string
bitrate) must not discard the rest of the extracted metadata.
"""

import logging
from typing import Dict, Optional

log = logging.getLogger(__name__)

try:
    from pymediainfo import MediaInfo
    MEDIAINFO_AVAILABLE = True
except ImportError:
    MEDIAINFO_AVAILABLE = False


def _safe_int(value) -> Optional[int]:
    """Best-effort int conversion; returns None instead of raising."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError):
            log.debug("Could not convert media-info value %r to int", value)
            return None


def _safe_str(value, default: str = "") -> str:
    try:
        return str(value).strip() if value is not None else default
    except Exception:
        return default


class MediaInfoExtractor:
    """Extracts technical metadata from media files"""

    def __init__(self):
        self.available = MEDIAINFO_AVAILABLE
        if not self.available:
            log.warning("pymediainfo not installed. Media info extraction disabled. "
                        "Install with: pip install pymediainfo")

    def extract_info(self, file_path: str) -> Dict[str, str]:
        """Extract media information from file.

        Returns a dict of the fields that could be converted; a failure in one
        field never discards the others.
        """
        if not self.available:
            return {}

        try:
            media_info = MediaInfo.parse(file_path)
        except Exception as e:
            log.error("Error extracting media info: %s", e)
            return {}

        info: Dict[str, str] = {}

        self._extract_video(media_info, info)
        self._extract_audio(media_info, info)
        self._extract_general(media_info, info)

        return info

    # ── Per-track extraction ──────────────────────────────────────────────────

    def _extract_video(self, media_info, info: Dict[str, str]):
        try:
            tracks = [t for t in media_info.tracks if t.track_type == "Video"]
        except Exception as e:
            log.debug("Could not iterate video tracks: %s", e)
            return
        if not tracks:
            return

        track = tracks[0]
        try:
            width = _safe_int(getattr(track, "width", None))
            height = _safe_int(getattr(track, "height", None))
            if height:
                if height >= 2160:
                    resolution = "2160p"
                elif height >= 1440:
                    resolution = "1440p"
                elif height >= 1080:
                    resolution = "1080p"
                elif height >= 720:
                    resolution = "720p"
                elif height >= 480:
                    resolution = "480p"
                else:
                    resolution = f"{height}p"
                info["resolution"] = resolution
                info["vf"] = resolution
        except Exception as e:
            log.debug("Could not read video resolution: %s", e)

        try:
            codec = _safe_str(
                getattr(track, "codec_id", None)
                or getattr(track, "codec", None)
                or getattr(track, "format", None)
            )
            if codec:
                info["vc"] = info["video_codec"] = self._video_codec_label(codec)
        except Exception as e:
            log.debug("Could not read video codec: %s", e)

        try:
            bit_depth = _safe_int(getattr(track, "bit_depth", None))
            if bit_depth:
                info["bit_depth"] = f"{bit_depth}bit"
        except Exception as e:
            log.debug("Could not read bit depth: %s", e)

    @staticmethod
    def _video_codec_label(codec: str) -> str:
        codec_upper = codec.upper()
        if "AVC" in codec_upper or "H264" in codec_upper or "X264" in codec_upper:
            return "AVC"
        if "HEVC" in codec_upper or "H265" in codec_upper or "X265" in codec_upper:
            return "HEVC"
        if "AV1" in codec_upper or "AOM" in codec_upper:
            return "AV1"
        if "VP9" in codec_upper:
            return "VP9"
        if "VP8" in codec_upper:
            return "VP8"
        if "VC-1" in codec_upper or "VC1" in codec_upper or "WMV3" in codec_upper:
            return "VC1"
        if "MPEG" in codec_upper:
            return "MPEG"
        return codec

    def _extract_audio(self, media_info, info: Dict[str, str]):
        try:
            tracks = [t for t in media_info.tracks if t.track_type == "Audio"]
        except Exception as e:
            log.debug("Could not iterate audio tracks: %s", e)
            return
        if not tracks:
            return

        track = tracks[0]

        try:
            codec = _safe_str(
                getattr(track, "codec_id", None)
                or getattr(track, "codec", None)
                or getattr(track, "format", None)
            )
            commercial = _safe_str(getattr(track, "commercial_name", None)).upper()
            if codec or commercial:
                label = self._audio_codec_label(codec, commercial)
                info["ac"] = info["audio_codec"] = label
        except Exception as e:
            log.debug("Could not read audio codec: %s", e)

        try:
            channels_raw = getattr(track, "channel_s", None)
            if channels_raw is not None and str(channels_raw).strip():
                channels = str(channels_raw).strip()
                channel_map = {"2": "2.0", "6": "5.1", "8": "7.1"}
                info["channels"] = channel_map.get(channels, channels)
        except Exception as e:
            log.debug("Could not read audio channels: %s", e)

        try:
            bit_rate = _safe_int(getattr(track, "bit_rate", None))
            if bit_rate:
                info["audio_bitrate"] = f"{bit_rate // 1000}kbps"
        except Exception as e:
            log.debug("Could not read audio bitrate: %s", e)

    @staticmethod
    def _audio_codec_label(codec: str, commercial: str) -> str:
        codec_upper = codec.upper()
        if "TRUEHD" in codec_upper or "TRUE HD" in commercial or "TRUEHD" in commercial:
            return "TrueHD"
        if "ATMOS" in commercial:
            return "Atmos"
        if ("DTS-HD MA" in commercial or "DTS-HD MASTER" in commercial
                or ("MA" in commercial and "DTS" in codec_upper)):
            return "DTS-MA"
        if "DTS-HD" in commercial or "DTS-HD" in codec_upper or "DTSHD" in codec_upper:
            return "DTS-HD"
        if "DTS" in codec_upper:
            return "DTS"
        if ("EAC3" in codec_upper or "E-AC" in codec_upper
                or "E-AC-3" in commercial or "EAC3" in commercial):
            return "EAC3"
        if ("AC3" in codec_upper or "AC-3" in commercial
                or ("DOLBY" in commercial and "PLUS" not in commercial)):
            return "AC3"
        if "AAC" in codec_upper:
            return "AAC"
        if "MP3" in codec_upper or "MPEG AUDIO" in commercial:
            return "MP3"
        if "FLAC" in codec_upper:
            return "FLAC"
        if "OPUS" in codec_upper:
            return "OPUS"
        if "PCM" in codec_upper or "LPCM" in codec_upper:
            return "LPCM"
        return codec

    def _extract_general(self, media_info, info: Dict[str, str]):
        try:
            tracks = [t for t in media_info.tracks if t.track_type == "General"]
        except Exception as e:
            log.debug("Could not iterate general tracks: %s", e)
            return
        if not tracks:
            return

        track = tracks[0]

        try:
            file_size = _safe_int(getattr(track, "file_size", None))
            if file_size:
                info["file_size"] = f"{file_size // (1024 * 1024)}MB"
        except Exception as e:
            log.debug("Could not read file size: %s", e)

        try:
            duration = _safe_int(getattr(track, "duration", None))
            if duration:
                info["duration"] = f"{duration // 60000}min"
        except Exception as e:
            log.debug("Could not read duration: %s", e)
