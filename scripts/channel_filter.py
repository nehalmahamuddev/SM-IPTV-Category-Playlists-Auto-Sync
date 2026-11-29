#!/usr/bin/env python3
"""
Promotional & Non-Live Channel Filter

Detects and blocks promotional videos (e.g. SM_IPTV_Promo.mp4), static video files,
and advertisement/Telegram redirect entries so they are excluded from generated playlists.

Can be imported by playlist generators or run directly as a CLI scanner/cleaner:
    python scripts/channel_filter.py playlists/sm_latest/
    python scripts/channel_filter.py playlists/sm_latest/ --clean
"""

import argparse
import os
import re
import sys
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse


# Static video file extensions that are never live IPTV streams
BLOCKED_VIDEO_EXTENSIONS = (
    ".mp4",
    ".mkv",
    ".avi",
    ".mov",
    ".webm",
    ".flv",
    ".m4v",
)

# URL regex patterns (case-insensitive) for promotional / ad / non-stream links
BLOCKED_URL_PATTERNS = [
    re.compile(r"sm[_-]?iptv[_-]?promo", re.IGNORECASE),
    re.compile(r"(?:^|[/_.-])promo(?:[/_.-]|$)", re.IGNORECASE),
    re.compile(r"advertisement", re.IGNORECASE),
    re.compile(r"join[_-]?telegram", re.IGNORECASE),
    re.compile(r"(?:^|//)(?:t\.me|telegram\.me|telegram\.dog)/", re.IGNORECASE),
    re.compile(r"intro[_-]?video", re.IGNORECASE),
]

# Channel name regex patterns (case-insensitive) for promotional entries
BLOCKED_NAME_PATTERNS = [
    re.compile(r"\bsm\s*iptv\s*promo\b", re.IGNORECASE),
    re.compile(r"\bpromo\b", re.IGNORECASE),
    re.compile(r"\badvertisement\b", re.IGNORECASE),
    re.compile(r"\bjoin\s+telegram\b", re.IGNORECASE),
    re.compile(r"\bsubscribe\s+now\b", re.IGNORECASE),
]


def is_promotional_channel(name: str, stream_url: str) -> Tuple[bool, str]:
    """
    Checks whether a channel entry is a promotional video or non-live ad.

    Returns:
        (is_blocked, reason)
    """
    clean_url = (stream_url or "").strip()
    clean_name = (name or "").strip()

    if clean_url:
        parsed = urlparse(clean_url)
        url_path = parsed.path.lower()

        for ext in BLOCKED_VIDEO_EXTENSIONS:
            if url_path.endswith(ext):
                return True, f"blocked static video extension '{ext}'"

        for pattern in BLOCKED_URL_PATTERNS:
            if pattern.search(clean_url):
                return True, f"blocked URL pattern '{pattern.pattern}'"

    if clean_name:
        for pattern in BLOCKED_NAME_PATTERNS:
            if pattern.search(clean_name):
                return True, f"blocked name pattern '{pattern.pattern}'"

    return False, ""


def filter_channels(
    channels: List[Dict[str, Any]],
    log_prefix: str = "   [Filter]",
    verbose: bool = True,
) -> List[Dict[str, Any]]:
    """Filters out promotional entries from a list of channel dicts."""
    kept: List[Dict[str, Any]] = []
    for ch in channels:
        name = (ch.get("name") or ch.get("raw_title") or "").strip()
        stream_url = (ch.get("stream_url") or "").strip()
        blocked, reason = is_promotional_channel(name, stream_url)
        if blocked:
            if verbose:
                print(f"{log_prefix} Blocked '{name}' ({stream_url}) -> {reason}")
            continue
        kept.append(ch)
    return kept


def scan_or_clean_m3u(filepath: str, clean: bool = False) -> int:
    """Scans an M3U file for promotional entries; removes them if clean=True."""
    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()

    new_lines: List[str] = []
    blocked_count = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("#EXTINF:"):
            # Collect any #EXTVLCOPT / #KODIPROP lines between #EXTINF and URL
            block = [line]
            j = i + 1
            while j < len(lines) and lines[j].strip().startswith("#") and not lines[j].strip().startswith("#EXTINF:"):
                block.append(lines[j])
                j += 1

            url_line = lines[j].strip() if j < len(lines) else ""
            comma_idx = stripped.rfind(",")
            name = stripped[comma_idx + 1:].strip() if comma_idx != -1 else ""

            blocked, reason = is_promotional_channel(name, url_line)
            if blocked:
                blocked_count += 1
                print(f"   [Blocked] {os.path.basename(filepath)}: '{name}' ({url_line}) -> {reason}")
                i = j + 1 if j < len(lines) else j
                continue

            new_lines.extend(block)
            if j < len(lines):
                new_lines.append(lines[j])
                i = j + 1
            else:
                i = j
            continue

        new_lines.append(line)
        i += 1

    if clean and blocked_count > 0:
        with open(filepath, "w", encoding="utf-8", newline="\n") as f:
            f.writelines(new_lines)
        print(f"   [Cleaned] Removed {blocked_count} promotional entry(ies) from {filepath}")

    return blocked_count


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect and block promotional IPTV channels.")
    parser.add_argument("target", help="Path to an .m3u file or directory of .m3u files")
    parser.add_argument("--clean", action="store_true", help="Remove detected promotional entries from .m3u files")
    args = parser.parse_args()

    target = args.target
    if not os.path.exists(target):
        print(f"Error: Target not found: {target}", file=sys.stderr)
        return 1

    files: List[str] = []
    if os.path.isdir(target):
        for name in sorted(os.listdir(target)):
            if name.endswith(".m3u"):
                files.append(os.path.join(target, name))
    else:
        files.append(target)

    total_blocked = 0
    for fp in files:
        total_blocked += scan_or_clean_m3u(fp, clean=args.clean)

    print(f"Scan complete: {total_blocked} promotional entry(ies) detected across {len(files)} file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
