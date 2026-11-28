import sys

import aiohttp
from lxml import etree

from . import mpd


def _select(reps: list[etree._Element], media_type: str) -> str:
    sorted_reps = sorted(reps, key=lambda r: int(r.get("bandwidth", 0)), reverse=True)
    print(f"\n--- Available {media_type.capitalize()} Streams ---")
    for i, rep in enumerate(sorted_reps):
        print(f"[{i + 1}] {mpd.format_rep_info(rep, media_type)}")
    while True:
        try:
            choice = input(f"Select a {media_type} stream (enter number, press Enter for best): ")
            if not choice:
                selected_id = sorted_reps[0].get("id")
                print(f"Defaulting to best {media_type} stream: {selected_id}")
                return selected_id

            index = int(choice) - 1
            if 0 <= index < len(sorted_reps):
                selected_id = sorted_reps[index].get("id")
                print(f"Selected {media_type} stream: {selected_id}")
                return selected_id
            print(f"Invalid selection. Please enter a number between 1 and {len(sorted_reps)}.")
        except ValueError:
            print("Invalid input. Please enter a number.")
        except (KeyboardInterrupt, EOFError):
            print("\nSelection cancelled.")
            sys.exit(0)


async def interactive_stream_selection(mpd_url: str) -> dict[str, str | None]:
    print("Fetching stream information for interactive selection...")
    try:
        async with aiohttp.ClientSession() as session:
            root, _ = await mpd.fetch_and_parse_mpd(session, mpd_url, retries=5, retry_delay=1.0)
            if root is None:
                raise RuntimeError("Could not fetch or parse manifest from URL.")
    except aiohttp.ClientError as e:
        raise RuntimeError(f"Could not fetch manifest from URL. {e}") from e

    video_reps = root.xpath('//mpd:Representation[@mimeType="video/mp4"]', namespaces=mpd.NS)
    audio_reps = root.xpath('//mpd:Representation[@mimeType="audio/mp4"]', namespaces=mpd.NS)

    if not video_reps:
        raise RuntimeError("No video streams found in the manifest.")

    selected_video_id: str | None = None
    if len(video_reps) == 1:
        selected_video_id = video_reps[0].get("id")
        print(f"\n--- Video Stream ---\nOnly one video stream found. Automatically selecting: ID='{selected_video_id}'")
    else:
        selected_video_id = _select(video_reps, "video")

    selected_audio_id: str | None = None
    if not audio_reps:
        print("\nWarning: No audio streams found in the manifest.")
    elif len(audio_reps) == 1:
        selected_audio_id = audio_reps[0].get("id")
        print(f"\n--- Audio Stream ---\nOnly one audio stream found. Automatically selecting: ID='{selected_audio_id}'")
    else:
        selected_audio_id = _select(audio_reps, "audio")

    return {"video_id": selected_video_id, "audio_id": selected_audio_id}
