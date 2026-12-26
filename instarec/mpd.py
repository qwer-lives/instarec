import xml.etree.ElementTree as ET
from typing import Any

import aiohttp

from . import io, log, utils

NS = {"mpd": "urn:mpeg:dash:schema:mpd:2011"}


def format_rep_info(rep: ET.Element, media_name: str) -> str:
    info_parts = [f"ID='{rep.get('id')}'"]
    if media_name == "video":
        res = f"{rep.get('width', '?')}x{rep.get('height', '?')}"
        info_parts.append(f"Resolution={res}")
        if rep.get("frameRate"):
            info_parts.append(f"FrameRate='{rep.get('frameRate')}'")
    elif media_name == "audio":
        if rep.get("audioSamplingRate"):
            info_parts.append(f"SamplingRate='{rep.get('audioSamplingRate')}'")

    info_parts.append(f"Bandwidth={utils.format_bandwidth(rep.get('bandwidth'))}")
    info_parts.append(f"Codecs='{rep.get('codecs')}'")
    return ", ".join(info_parts)


async def fetch_and_parse_mpd(
    session: aiohttp.ClientSession, mpd_url: str, retries: int, retry_delay: float, retry_not_found: bool = False
) -> tuple[ET.Element | None, bool]:
    xml_content, headers = await io.fetch_url_content(
        session, mpd_url, retries, retry_delay, log.MPD, retry_not_found=retry_not_found
    )
    is_ended = bool(headers and "x-fb-video-broadcast-ended" in headers)
    if not xml_content:
        return None, is_ended
    try:
        return ET.fromstring(xml_content), is_ended  # noqa: S314 (expat >= 2.4 refuses entity amplification attacks)
    except ET.ParseError as e:
        log.MPD.warning(f"Failed to parse the MPD: {e}")
        return None, is_ended


def segment_timestamps(root: ET.Element) -> list[int]:
    timeline = root.find(".//mpd:SegmentTimeline", namespaces=NS)
    segments = timeline.findall("mpd:S", namespaces=NS) if timeline is not None else []
    return [int(t) for segment in segments if (t := segment.get("t", "")).isdecimal()]


ATTRIBUTES = {
    "video": ("id", "width", "height", "frameRate", "bandwidth", "codecs"),
    "audio": ("id", "audioSamplingRate", "bandwidth", "codecs"),
}


def _track_info(
    root: ET.Element, media_name: str, preferred_ids: list[str] | None
) -> tuple[dict[str, Any], ET.Element]:
    rep = select_representation(root, f"{media_name}/mp4", preferred_ids)
    template = rep.find("mpd:SegmentTemplate", namespaces=NS)
    if template is None or not template.get("initialization") or not template.get("media"):
        raise ValueError(f"The {media_name} representation '{rep.get('id')}' has no segment template.")
    info = {
        "init": template.get("initialization"),
        "media": template.get("media"),
        "attributes": {name: value for name in ATTRIBUTES[media_name] if (value := rep.get(name)) is not None},
    }
    return info, template


def parse_initial_stream_info(
    root: ET.Element, preferred_video_ids: list[str] | None, preferred_audio_ids: list[str] | None
) -> dict[str, Any]:
    video, video_template = _track_info(root, "video", preferred_video_ids)
    audio, _ = _track_info(root, "audio", preferred_audio_ids)

    timestamps = segment_timestamps(video_template)
    if not timestamps:
        raise ValueError("Could not find any segments in the MPD.")

    publish_frame_time = root.get("publishFrameTime")
    return {
        "video": video,
        "audio": audio,
        "publish_frame_time": int(publish_frame_time) if publish_frame_time else None,
        "initial_t": timestamps[-1],
    }


def select_representation(root: ET.Element, media_type: str, preferred_ids: list[str] | None) -> ET.Element:
    media_name = media_type.split("/", maxsplit=1)[0]  # "video" or "audio"

    all_reps = root.findall(f'.//mpd:Representation[@mimeType="{media_type}"]', NS)
    if not all_reps:
        raise ValueError(f"No representations found for mimeType '{media_type}'")

    if preferred_ids:
        for rep_id in preferred_ids:
            for rep in all_reps:
                if rep.get("id") == rep_id:
                    log.INIT.info(
                        f"Found user-specified {media_name} representation: {format_rep_info(rep, media_name)}"
                    )
                    return rep
        log.INIT.warning(
            f"None of the preferred {media_name} IDs found: {preferred_ids}. Falling back to highest bitrate."
        )

    log.INIT.debug(f"Selecting best {media_name} representation by highest bitrate.")
    best_rep = max(all_reps, key=lambda r: int(r.get("bandwidth", 0)))
    log.INIT.info(f"Selected {media_name} representation: {format_rep_info(best_rep, media_name)}")
    return best_rep
