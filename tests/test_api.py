from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.extractor import _extract_douyin_id, extract_url_from_text, format_bytes, format_duration, sanitize_filename
from backend.main import app

client = TestClient(app)


def test_health_endpoint():
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["service"] == "weini-media-downloader"
    assert body["ffmpeg_available"] is True


def test_root_serves_html():
    res = client.get("/")
    assert res.status_code == 200
    assert "WEINI" in res.text
    assert "/logo.png" in res.text


def test_ssrf_blocks_localhost_and_private_ips():
    for bad_url in [
        "http://localhost:8000/api/health",
        "http://127.0.0.1/secret",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "ftp://example.com/file.mp4",
    ]:
        res = client.post("/api/inspect", json={"url": bad_url})
        assert res.status_code == 400, f"Expected 400 for {bad_url}, got {res.status_code}"


def test_format_helpers():
    import re

    assert format_bytes(None) == "Không rõ"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1024 * 1024 * 5) == "5.0 MB"
    assert format_duration(65) == "1:05"
    assert format_duration(3661) == "1:01:01"
    generated = sanitize_filename('My Video: "Test" / 2026?', "MP4")
    assert re.fullmatch(r"weini\d{6}\.mp4", generated) is not None


def test_inspect_dash_8k_4k_2k_1080p_720p_youtube():
    fake_info = {
        "webpage_url": "https://www.youtube.com/watch?v=demo8k",
        "extractor_key": "YouTube",
        "title": "8K Nature Showcase",
        "uploader": "Demo Channel",
        "duration": 185,
        "view_count": 42500,
        "thumbnail": "https://example.com/thumb.jpg",
        "formats": [
            {"format_id": "571", "url": "https://ex/8k.mp4", "ext": "mp4", "vcodec": "av01", "acodec": "none", "width": 7680, "height": 4320, "fps": 60, "filesize": 900_000_000},
            {"format_id": "313", "url": "https://ex/4k.webm", "ext": "webm", "vcodec": "vp9", "acodec": "none", "width": 3840, "height": 2160, "fps": 60, "filesize": 400_000_000},
            {"format_id": "271", "url": "https://ex/2k.webm", "ext": "webm", "vcodec": "vp9", "acodec": "none", "width": 2560, "height": 1440, "fps": 60, "filesize": 200_000_000},
            {"format_id": "137", "url": "https://ex/1080.mp4", "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none", "width": 1920, "height": 1080, "fps": 30, "filesize": 80_000_000},
            {"format_id": "22", "url": "https://ex/720.mp4", "ext": "mp4", "vcodec": "avc1.64001F", "acodec": "mp4a.40.2", "width": 1280, "height": 720, "fps": 30, "filesize": 35_000_000},
            {"format_id": "140", "url": "https://ex/audio.m4a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128, "filesize": 3_000_000},
        ],
    }

    with patch("backend.extractor.validate_public_url", side_effect=lambda u: u), patch(
        "backend.extractor._extract_with_ytdlp", return_value=fake_info
    ):
        res = client.post("/api/inspect", json={"url": "https://www.youtube.com/watch?v=demo8k"})
        assert res.status_code == 200
        body = res.json()
        labels = [v["quality_label"] for v in body["videos"]]
        assert labels == ["8K (4320p)", "4K (2160p)", "2K (1440p)", "1080p Full HD", "720p HD"]
        # 8K/4K/2K/1080p require merge/normalization to MP4 H.264
        assert all(v["ext"] == "mp4" for v in body["videos"])
        assert body["videos"][0]["requires_merge"] is True
        assert body["videos"][4]["requires_merge"] is False  # 720p progressive H.264 + AAC


def test_prefers_h264_and_normalizes_hevc_only_1080p_tiktok():
    fake_tiktok = {
        "webpage_url": "https://www.tiktok.com/@demo/video/123",
        "extractor_key": "TikTok",
        "title": "TikTok Codec Test",
        "duration": 60,
        "formats": [
            {
                "format_id": "bytevc1_1080p",
                "url": "https://example.com/1080_hevc.mp4",
                "ext": "mp4",
                "vcodec": "bytevc1",
                "acodec": "aac",
                "width": 1080,
                "height": 1920,
                "tbr": 3200,
                "filesize": 15_000_000,
            },
            {
                "format_id": "bytevc1_576p",
                "url": "https://example.com/576_hevc.mp4",
                "ext": "mp4",
                "vcodec": "bytevc1",
                "acodec": "aac",
                "width": 576,
                "height": 1024,
                "tbr": 2200,
                "filesize": 9_000_000,
            },
            {
                "format_id": "h264_576p",
                "url": "https://example.com/576_h264.mp4",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "aac",
                "width": 576,
                "height": 1024,
                "tbr": 1500,
                "filesize": 7_500_000,
            },
        ],
    }

    with patch("backend.extractor.validate_public_url", side_effect=lambda u: u), patch(
        "backend.extractor._extract_with_ytdlp", return_value=fake_tiktok
    ):
        res = client.post("/api/inspect", json={"url": "https://www.tiktok.com/@demo/video/123"})
        assert res.status_code == 200
        body = res.json()
        assert len(body["videos"]) == 2
        # 1080p HEVC-only must be routed through H.264 auto-normalization (requires_merge=True)
        assert body["videos"][0]["quality_label"] == "1080p Full HD"
        assert body["videos"][0]["requires_merge"] is True
        assert "Không lỗi HEVC" in body["videos"][0]["note"]
        # 576p picks H.264 over HEVC
        assert body["videos"][1]["format_id"] == "h264_576p"
        assert body["videos"][1]["requires_merge"] is False


def test_extract_url_from_mobile_share_text():
    douyin_share = "4.89 复制打开抖音，看看【测试视频】 https://v.douyin.com/iRNBho6M/ 复制此链接"
    assert extract_url_from_text(douyin_share) == "https://v.douyin.com/iRNBho6M/"
    bili_share = "【超清视频】 https://b23.tv/BV1xx411c7mD"
    assert extract_url_from_text(bili_share) == "https://b23.tv/BV1xx411c7mD"


def test_filesize_estimation_and_head_probe_when_missing():
    fake_twitter = {
        "webpage_url": "https://x.com/user/status/123",
        "extractor_key": "Twitter",
        "title": "Twitter Missing Filesize Test",
        "duration": 20,
        "formats": [
            {
                "format_id": "http-2176",
                "url": "https://video.twimg.com/ext_tw_video/720p.mp4",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "width": 1280,
                "height": 720,
                "tbr": 2000,
                # No filesize or filesize_approx!
            },
            {
                "format_id": "hls-832",
                "url": "https://video.twimg.com/ext_tw_video/360p.m3u8",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "width": 640,
                "height": 360,
                "tbr": 800,
            },
        ],
    }

    def fake_probe(url, headers=None):
        if "720p.mp4" in url:
            return 5_242_880  # 5.0 MB exact from HEAD
        return None

    with patch("backend.extractor.validate_public_url", side_effect=lambda u: u), patch(
        "backend.extractor._extract_with_ytdlp", return_value=fake_twitter
    ), patch("backend.extractor._probe_content_length", side_effect=fake_probe):
        res = client.post("/api/inspect", json={"url": "https://x.com/user/status/123"})
        assert res.status_code == 200
        body = res.json()
        assert body["videos"][0]["filesize_text"] == "5.0 MB"  # exact from HEAD probe
        assert body["videos"][1]["filesize_text"].startswith("~")  # estimated from bitrate x duration
        assert body["videos"][1]["filesize_text"] != "Không rõ"


def test_douyin_id_extraction_mobile_and_web():
    assert _extract_douyin_id("https://www.douyin.com/video/7456789012345678901") == ("7456789012345678901", False)
    assert _extract_douyin_id("https://www.douyin.com/note/7456789012345678902") == ("7456789012345678902", True)
    assert _extract_douyin_id("https://www.douyin.com/jingxuan?modal_id=7456789012345678903") == ("7456789012345678903", False)
    assert _extract_douyin_id("https://www.iesdouyin.com/share/video/7456789012345678904/") == ("7456789012345678904", False)


