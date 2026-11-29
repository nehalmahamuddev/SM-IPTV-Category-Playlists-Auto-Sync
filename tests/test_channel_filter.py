from scripts.channel_filter import (
    filter_channels,
    is_promotional_channel,
    scan_or_clean_m3u,
)


def test_blocks_sm_iptv_promo_mp4():
    blocked, reason = is_promotional_channel(
        "G-Series",
        "https://2nd.sm-monirul.top/@sm_iptv_bd/SM_IPTV_Promo.mp4",
    )
    assert blocked is True
    assert ".mp4" in reason


def test_blocks_static_video_extensions_with_query_string():
    for ext in (".mp4", ".mkv", ".avi", ".mov", ".webm"):
        blocked, _ = is_promotional_channel(
            "Some Channel",
            f"https://example.com/videos/intro{ext}?token=abc123",
        )
        assert blocked is True


def test_blocks_promo_and_telegram_urls():
    urls = [
        "https://example.com/live/promo/index.m3u8",
        "https://t.me/sm_iptv_bd",
        "https://telegram.me/sm_iptv_bd",
        "https://example.com/advertisement/banner.m3u8",
    ]
    for url in urls:
        blocked, _ = is_promotional_channel("Test", url)
        assert blocked is True


def test_blocks_promo_names():
    for name in ("SM IPTV Promo", "Channel Promo", "Join Telegram", "Subscribe Now"):
        blocked, _ = is_promotional_channel(name, "https://example.com/live/stream.m3u8")
        assert blocked is True


def test_allows_legitimate_live_channels():
    valid = [
        ("Star Movie", "http://sm-monirul.xyz/@sm_iptv_bd/live.php?id=STAR.MOVIES.HD&sm=.m3u8"),
        ("Durunto", "http://103.114.11.37:8081/Duronto/index.m3u8?token=sbox"),
        ("Cartoon Network", "https://toffee.sm-monirul-islam-rs.workers.dev/cartoon_network/index.m3u8"),
        ("T Sports", "https://example.com/live/tsports/manifest.mpd"),
    ]
    for name, url in valid:
        blocked, reason = is_promotional_channel(name, url)
        assert blocked is False, f"Unexpectedly blocked {name}: {reason}"


def test_filter_channels_removes_only_promos():
    channels = [
        {"name": "G-Series", "stream_url": "https://2nd.sm-monirul.top/@sm_iptv_bd/SM_IPTV_Promo.mp4"},
        {"name": "Durunto", "stream_url": "http://103.114.11.37:8081/Duronto/index.m3u8"},
    ]
    result = filter_channels(channels, verbose=False)
    assert len(result) == 1
    assert result[0]["name"] == "Durunto"


def test_scan_or_clean_m3u_strips_promo_entry(tmp_path):
    m3u = tmp_path / "bangla.m3u"
    m3u.write_text(
        '#EXTM3U name="Test"\n'
        '#EXTINF:-1 tvg-id="1" tvg-name="G-Series" group-title="Bangla",G-Series\n'
        'https://2nd.sm-monirul.top/@sm_iptv_bd/SM_IPTV_Promo.mp4\n'
        '#EXTINF:-1 tvg-id="2" tvg-name="Somoy TV" group-title="Bangla",Somoy TV\n'
        'http://bd.sm-monirul.xyz/live/somoy/index.m3u8\n',
        encoding="utf-8",
    )
    removed = scan_or_clean_m3u(str(m3u), clean=True)
    assert removed == 1
    content = m3u.read_text(encoding="utf-8")
    assert "SM_IPTV_Promo.mp4" not in content
    assert "G-Series" not in content
    assert "Somoy TV" in content
