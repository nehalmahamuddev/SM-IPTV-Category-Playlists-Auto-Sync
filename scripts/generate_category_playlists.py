#!/usr/bin/env python3
"""
SM IPTV Category Playlists Generator
Fetches live channels and sports from SM IPTV APIs and generates:
1. Individual .m3u files for each channel category in `playlists/`
2. Dedicated `playlists/live_sports.m3u` for live match feeds
3. Master `playlists/all.m3u` with all categories and live feeds
4. Index catalog in `playlists/README.md` with raw GitHub links and channel counts
5. Metadata index in `playlists/categories.json`
"""

import os
import re
import sys
import json
import time
import unicodedata
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any

try:
    import requests
except ImportError:
    print("Error: 'requests' is required. Run 'pip install requests'.", file=sys.stderr)
    sys.exit(1)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from channel_filter import is_promotional_channel


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
DEFAULT_WORKER_URL = os.environ.get("SM_WORKER_URL", "https://ck.sm-monirulislam-exp.workers.dev/").strip()
if not DEFAULT_WORKER_URL.endswith("/"):
    DEFAULT_WORKER_URL += "/"

BOOTSTRAP_URLS = [
    "https://bb.sm-monirul.xyz/cc/exp/",
]
SECURITY_KEY = os.environ.get("SM_SECURITY_KEY", "VFMFLPzAIv")
DEFAULT_USER_AGENT = "okhttp/4.12.0"
OUTPUT_DIR = os.environ.get("PLAYLISTS_DIR", "playlists")
GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "nehalmahamuddev/SM-IPTV-Category-Playlists-Auto-Sync")
GITHUB_BRANCH = os.environ.get("GITHUB_REF_NAME", "main")
RAW_BASE_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/{OUTPUT_DIR}"


def set_github_output(name: str, value: str):
    """Sets a step output parameter in GitHub Actions if running in GHA."""
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        try:
            with open(output_file, "a", encoding="utf-8") as f:
                f.write(f"{name}={value}\n")
        except Exception:
            pass


def generate_signature(timestamp: str) -> str:
    """
    Generates the dynamic X-Signature required by SM IPTV v2.0 API gateway.
    XORs each millisecond timestamp character with SECURITY_KEY and formats as hex.
    """
    key_bytes = SECURITY_KEY.encode()
    ts_bytes = timestamp.encode()
    return "".join(
        f"{b ^ key_bytes[i % len(key_bytes)]:02x}"
        for i, b in enumerate(ts_bytes)
    )


def slugify_category(name: str) -> str:
    """
    Converts category names to clean filesystem-safe slugs.
    Handles math/stylized Unicode (e.g. bold serif 𝐌𝐮𝐬𝐢𝐜 -> music).
    """
    # Normalize unicode (compatibility decomposition turns math bold letters into standard ASCII)
    normalized = unicodedata.normalize("NFKD", name)
    clean = re.sub(r"[^\w\s-]", "", normalized).strip().lower()
    clean = re.sub(r"[-\s]+", "_", clean)
    if not clean:
        clean = "other"
    return clean


class SmIptvClient:
    def __init__(self, session: Optional[requests.Session] = None):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": DEFAULT_USER_AGENT})
        self.worker_url: Optional[str] = DEFAULT_WORKER_URL
        self.token: Optional[str] = None
        self.token_expires_at: float = 0.0

    def get_worker_url(self, force_refresh: bool = False) -> str:
        if self.worker_url and not force_refresh:
            return self.worker_url

        if "SM_WORKER_URL" in os.environ:
            env_url = os.environ["SM_WORKER_URL"].strip()
            if not env_url.endswith("/"):
                env_url += "/"
            self.worker_url = env_url
            return self.worker_url

        if force_refresh:
            for b_url in BOOTSTRAP_URLS:
                try:
                    resp = self.session.get(b_url, timeout=12)
                    resp.raise_for_status()
                    url = resp.json().get("url", "").strip()
                    if url.startswith("https://"):
                        if not url.endswith("/"):
                            url += "/"
                        self.worker_url = url
                        return self.worker_url
                except Exception:
                    continue

        self.worker_url = DEFAULT_WORKER_URL
        return self.worker_url

    def get_token(self, force_refresh: bool = False) -> str:
        now = time.time()
        if self.token and not force_refresh and now < (self.token_expires_at - 60):
            return self.token

        worker = self.get_worker_url(force_refresh=force_refresh)
        resp = self.session.post(f"{worker}token", timeout=12)
        resp.raise_for_status()
        data = resp.json()
        self.token = data["token"]
        expires_in = data.get("expires_in", 1800)
        self.token_expires_at = now + expires_in
        return self.token

    def _auth_request(self, method: str, endpoint: str, max_retries: int = 3) -> Dict[str, Any]:
        """
        Executes an authenticated request with:
        1. Dynamic X-Signature & X-Timestamp headers
        2. Automatic retry with exponential backoff on network errors, 5xx, 429, 401/403, and empty/invalid JSON
        3. Automatic gateway & token refreshing on failure
        """
        delays = [3, 6, 12]
        last_error = None

        for attempt in range(max_retries):
            try:
                worker = self.get_worker_url()
                token = self.get_token()
                ts = str(int(time.time() * 1000))
                sig = generate_signature(ts)
                headers = {
                    "Authorization": f"Bearer {token}",
                    "User-Agent": DEFAULT_USER_AGENT,
                    "X-Timestamp": ts,
                    "X-Signature": sig
                }
                url = f"{worker}{endpoint.lstrip('/')}"
                resp = self.session.request(method, url, headers=headers, timeout=15)

                if resp.status_code in (401, 403):
                    print(f"   [Attempt {attempt + 1}/{max_retries}] Auth challenge ({resp.status_code}). Refreshing token & gateway...")
                    self.get_token(force_refresh=True)
                    if attempt < max_retries - 1:
                        time.sleep(delays[attempt])
                    continue

                if resp.status_code in (429, 500, 502, 503, 504):
                    print(f"   [Attempt {attempt + 1}/{max_retries}] Upstream returned HTTP {resp.status_code}. Retrying...")
                    self.get_worker_url(force_refresh=True)
                    self.get_token(force_refresh=True)
                    if attempt < max_retries - 1:
                        time.sleep(delays[attempt])
                    continue

                resp.raise_for_status()

                # Verify body is not empty and is valid JSON
                text = resp.text.strip()
                if not text:
                    raise ValueError(f"Empty response body received from {url}")

                return resp.json()

            except Exception as e:
                last_error = e
                print(f"   [Attempt {attempt + 1}/{max_retries}] Request to '{endpoint}' failed: {e}")
                if attempt < max_retries - 1:
                    try:
                        self.get_worker_url(force_refresh=True)
                        self.get_token(force_refresh=True)
                    except Exception:
                        pass
                    delay = delays[attempt]
                    print(f"   Waiting {delay}s before next attempt...")
                    time.sleep(delay)

        raise RuntimeError(f"All {max_retries} attempts failed for endpoint '{endpoint}'. Last error: {last_error}")

    def get_channels(self) -> Dict[str, Any]:
        return self._auth_request("GET", "channels")

    def get_sports(self) -> Dict[str, Any]:
        return self._auth_request("GET", "sports")


def format_channel_m3u(ch: Dict[str, Any], group_title: str) -> List[str]:
    """Formats a single channel item into M3U Plus directives."""
    lines = []
    ch_id = ch.get("id", "")
    name = ch.get("name", "Unknown Channel").strip()
    logo = ch.get("logo", "").strip()
    stream_url = (ch.get("stream_url") or "").strip()
    if not stream_url:
        return []

    blocked, reason = is_promotional_channel(name, stream_url)
    if blocked:
        print(f"   [Filter] Blocked '{name}' ({stream_url}) -> {reason}")
        return []

    cookie = ch.get("cookie")
    referer = ch.get("referer")
    origin = ch.get("origin")
    user_agent = ch.get("user_agent")
    kid = ch.get("kid")
    key = ch.get("key")

    # If origin is provided but not referer, ensure referer is set as well
    if origin and not referer:
        referer = origin if origin.endswith("/") else f"{origin}/"

    extinf = f'#EXTINF:-1 tvg-id="{ch_id}" tvg-name="{name}" tvg-logo="{logo}" group-title="{group_title}"'
    if user_agent:
        extinf += f' http-user-agent="{user_agent}"'
    if referer:
        extinf += f' http-referrer="{referer}"'
    if origin:
        extinf += f' http-origin="{origin}"'
    extinf += f',{name}'

    lines.append(extinf)
    if user_agent:
        lines.append(f'#EXTVLCOPT:http-user-agent={user_agent}')
    if referer:
        lines.append(f'#EXTVLCOPT:http-referrer={referer}')
    if origin:
        lines.append(f'#EXTVLCOPT:http-origin={origin}')
    if cookie:
        lines.append(f'#EXTVLCOPT:http-cookie={cookie}')
    if kid and key:
        lines.append('#KODIPROP:inputstream.adaptive.license_type=org.w3.clearkey')
        lines.append(f'#KODIPROP:inputstream.adaptive.license_key={kid}:{key}')

    lines.append(stream_url)
    return lines


def format_sport_stream_m3u(match: Dict[str, Any], stream: Dict[str, Any], idx: int) -> List[str]:
    """Formats a live sports event stream into M3U Plus directives."""
    lines = []
    category = match.get("Category", "Sports Event")
    event_name = match.get("event_name", "Live Match")
    event_info = match.get("eventInfo") or {}
    event_logo = event_info.get("event_logo") or event_info.get("teamAFlag") or ""

    ch_name = stream.get("channel_name") or f"Feed {idx+1}"
    stream_url = (stream.get("stream_url") or "").strip()
    if not stream_url:
        return []

    display_name = f"[Live] {event_name} - {ch_name}"
    user_agent = stream.get("user_agent")
    referer = stream.get("referer")
    origin = stream.get("origin")
    cookie = stream.get("cookie")
    kid = stream.get("kid")
    key = stream.get("key")

    if origin and not referer:
        referer = origin if origin.endswith("/") else f"{origin}/"

    extinf = f'#EXTINF:-1 tvg-name="{display_name}" tvg-logo="{event_logo}" group-title="Live Sports | {category}"'
    if user_agent:
        extinf += f' http-user-agent="{user_agent}"'
    if referer:
        extinf += f' http-referrer="{referer}"'
    if origin:
        extinf += f' http-origin="{origin}"'
    extinf += f',{display_name}'

    lines.append(extinf)
    if user_agent:
        lines.append(f'#EXTVLCOPT:http-user-agent={user_agent}')
    if referer:
        lines.append(f'#EXTVLCOPT:http-referrer={referer}')
    if origin:
        lines.append(f'#EXTVLCOPT:http-origin={origin}')
    if cookie:
        lines.append(f'#EXTVLCOPT:http-cookie={cookie}')
    if kid and key:
        lines.append('#KODIPROP:inputstream.adaptive.license_type=org.w3.clearkey')
        lines.append(f'#KODIPROP:inputstream.adaptive.license_key={kid}:{key}')

    lines.append(stream_url)
    return lines


def prune_orphan_playlists(output_dir: str, active_filenames: set):
    """
    Deletes any category .m3u files in output_dir that are no longer reported by the source.
    Protects master files ('all.m3u'), external provider playlists ('toffee.m3u'), and non-m3u files.
    """
    protected_files = {"all.m3u", "toffee.m3u"}
    if not os.path.exists(output_dir):
        return
    for fname in os.listdir(output_dir):
        if fname.endswith(".m3u") and fname not in protected_files and fname not in active_filenames:
            orphan_path = os.path.join(output_dir, fname)
            try:
                os.remove(orphan_path)
                print(f"   [Prune] Removed obsolete category playlist: {fname}")
            except Exception as e:
                print(f"   [Prune Warning] Could not delete {fname}: {e}")


def main():
    print(f"[{datetime.now(timezone.utc).isoformat()}] Starting SM IPTV Category Playlists Generator...")
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    client = SmIptvClient()
    try:
        print("1. Connecting to worker gateway...")
        worker = client.get_worker_url()
        print(f"   Active Gateway: {worker}")

        print("2. Fetching session token...")
        token = client.get_token()
        print(f"   Session Token Acquired (valid for 30m): {token[:20]}...")

        # Fetch Channels
        print("3. Fetching linear channels catalog...")
        channels_data = client.get_channels()
        categories = channels_data.get("categories", [])
        print(f"   Found {len(categories)} categories.")

        # Fetch Sports
        print("4. Fetching live sports events...")
        sports_data = client.get_sports()
        matches = sports_data.get("matches", [])
        print(f"   Found {len(matches)} matches.")
    except Exception as e:
        print(f"::warning::Upstream SM IPTV API temporarily unavailable: {e}")
        print(f"[FALLBACK MODE] Preserving existing playlists in '{OUTPUT_DIR}'. Skipping update safely.")
        set_github_output("fallback", "true")
        return

    category_stats = []
    all_playlist_lines = [
        '#EXTM3U name="SM IPTV - All Channels & Live Sports"',
        f'# Generated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}',
        ''
    ]

    # Process each category
    for cat in categories:
        raw_name = cat.get("name", "Other")
        # Display name normalized for math unicode
        display_name = unicodedata.normalize("NFKD", raw_name)
        slug = slugify_category(raw_name)
        filename = f"{slug}.m3u"
        filepath = os.path.join(OUTPUT_DIR, filename)

        cat_lines = [
            f'#EXTM3U name="SM IPTV - {display_name}"',
            f'# Category: {display_name}',
            f'# Updated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}',
            ''
        ]

        valid_channels = 0
        for ch in cat.get("channels", []):
            formatted = format_channel_m3u(ch, group_title=display_name)
            if formatted:
                valid_channels += 1
                cat_lines.extend(formatted)
                all_playlist_lines.extend(formatted)

        with open(filepath, "w", encoding="utf-8") as f:
            f.write("\n".join(cat_lines) + "\n")

        print(f"   [Category] {display_name} -> {filename} ({valid_channels} channels)")
        category_stats.append({
            "name": display_name,
            "slug": slug,
            "filename": filename,
            "count": valid_channels,
            "type": "linear_tv",
            "raw_url": f"{RAW_BASE_URL}/{filename}"
        })

    # Process Live Sports into separate playlist
    live_sports_lines = [
        '#EXTM3U name="SM IPTV - Live Sports Events"',
        f'# Updated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}',
        ''
    ]
    live_sports_count = 0
    for match in matches:
        for idx, stream in enumerate(match.get("streams", [])):
            formatted = format_sport_stream_m3u(match, stream, idx)
            if formatted:
                live_sports_count += 1
                live_sports_lines.extend(formatted)
                all_playlist_lines.extend(formatted)

    live_sports_file = "live_sports.m3u"
    live_sports_path = os.path.join(OUTPUT_DIR, live_sports_file)
    with open(live_sports_path, "w", encoding="utf-8") as f:
        f.write("\n".join(live_sports_lines) + "\n")

    print(f"   [Sports Events] Live Sports -> {live_sports_file} ({live_sports_count} feeds)")
    category_stats.append({
        "name": "Live Sports Events",
        "slug": "live_sports",
        "filename": live_sports_file,
        "count": live_sports_count,
        "type": "live_events",
        "raw_url": f"{RAW_BASE_URL}/{live_sports_file}"
    })

    # Save Master Playlist
    master_file = "all.m3u"
    master_path = os.path.join(OUTPUT_DIR, master_file)
    total_items = sum(c["count"] for c in category_stats)
    with open(master_path, "w", encoding="utf-8") as f:
        f.write("\n".join(all_playlist_lines) + "\n")
    print(f"   [Master] All Channels -> {master_file} ({total_items} total streams)")

    # Save categories.json metadata
    categories_json_path = os.path.join(OUTPUT_DIR, "categories.json")
    with open(categories_json_path, "w", encoding="utf-8") as f:
        json.dump({
            "app_name": "SM IPTV",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "total_categories": len(category_stats),
            "total_channels": total_items,
            "master_playlist": f"{RAW_BASE_URL}/{master_file}",
            "categories": category_stats
        }, f, indent=2, ensure_ascii=False)

    # Prune obsolete category playlists not present in active categories
    active_filenames = {c["filename"] for c in category_stats}
    prune_orphan_playlists(OUTPUT_DIR, active_filenames)

    # Generate README.md index with direct raw links
    readme_path = os.path.join(OUTPUT_DIR, "README.md")
    updated_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    readme_content = f"""# SM IPTV Category Playlists

> **Auto-generated and refreshed every 30 minutes via GitHub Actions.**  
> **Last Synchronized:** `{updated_str}`  
> **Total Channels & Feeds:** `{total_items}`  

---

## Master Playlist (All Categories + Live Sports)

| Playlist | Channels | Direct Raw Link (Copy into IPTV Player) |
|---|---|---|
| **All Channels & Sports** | **{total_items}** | [`{RAW_BASE_URL}/all.m3u`]({RAW_BASE_URL}/all.m3u) |

---

## Category Playlists

| Category | Streams | Raw Playlist URL |
|---|---|---|
"""
    for item in category_stats:
        readme_content += f"| **{item['name']}** | `{item['count']}` | [`{item['raw_url']}`]({item['raw_url']}) |\n"

    readme_content += """
---

## Compatible IPTV Players & Setup

These M3U playlists include standard channel metadata (`tvg-id`, `tvg-name`, `tvg-logo`, `group-title`), stream-specific HTTP headers (`User-Agent`, `Referer`), and ClearKey DRM tags (`org.w3.clearkey`).

### Recommended Players:
* **Android / Fire TV / Google TV:** [TiviMate IPTV Player](https://play.google.com/store/apps/details?id=ar.tvplayer.tv), [OTT Navigator](https://play.google.com/store/apps/details?id=studio.scillarium.ottnavigator), [Televizo](https://play.google.com/store/apps/details?id=com.televizo.tv)
* **Windows / macOS / Linux:** [VLC Media Player](https://www.videolan.org/vlc/), [IPTVnator](https://github.com/4ray/iptvnator), [Kodi](https://kodi.tv/)
* **iOS / Apple TV:** [IPTVX](https://iptvx.app/), [Smarters Player Lite](https://apps.apple.com/app/smarters-player-lite/id1628995509)

### How to use:
1. Copy the desired **Raw Playlist URL** from the table above.
2. Open your IPTV Player and choose **Add Playlist** -> **M3U Playlist URL**.
3. Paste the URL and set the refresh frequency to **Daily** or **Every 6 hours**.
"""

    with open(readme_path, "w", encoding="utf-8") as f:
        f.write(readme_content)

    print(f"5. Saved playlists/README.md and playlists/categories.json catalog successfully.")
    set_github_output("fallback", "false")
    print("Done!")


if __name__ == "__main__":
    main()
