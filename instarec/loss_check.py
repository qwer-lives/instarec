from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .downloader import StreamDownloader


def _track_summary(name: str, results: list[tuple[int, bool]], bytes_written: int) -> dict:
    ordered = sorted(results)
    missing = [index for index, (_, ok) in enumerate(ordered) if not ok]
    ranges: list[list[int]] = []
    for index in missing:
        if ranges and ranges[-1][1] == index - 1:
            ranges[-1][1] = index
        else:
            ranges.append([index, index])
    return {
        "name": name,
        "bytes": bytes_written,
        "expected": len(ordered),
        "written": len(ordered) - len(missing),
        "missing_ranges": ranges,
        "first_t": ordered[0][0] if ordered else None,
        "last_t": ordered[-1][0] if ordered else None,
    }


def json_summary(downloader: "StreamDownloader") -> dict:
    return {
        "version": 1,
        "output": downloader.output_path.name,
        "started_at": downloader.started_at,
        "ended_at": downloader.ended_at,
        "representations": {
            kind: downloader.stream_info.get(kind, {}).get("attributes", {}) for kind in ("video", "audio")
        },
        "tracks": [
            _track_summary(name, downloader.segment_results[name], downloader.bytes_written[name])
            for name in ("past", "live")
        ],
        "merge": downloader.merge_result,
    }
