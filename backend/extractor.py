import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx
import yt_dlp
from bs4 import BeautifulSoup

from backend.schemas import FormatOption, ImageItem, InspectResponse

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

MOBILE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.0 Mobile/15E148 Safari/604.1"
)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".mkv"}
AUDIO_EXTS = {".mp3", ".m4a", ".ogg", ".wav", ".flac", ".aac", ".opus"}


class ExtractionError(Exception):
    """Raised when URL validation or media extraction fails."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def get_ffmpeg_path() -> Optional[str]:
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return None


def is_ffmpeg_available() -> bool:
    return get_ffmpeg_path() is not None


def format_bytes(size: Optional[int]) -> str:
    if not size or size <= 0:
        return "Không rõ"
    units = ["B", "KB", "MB", "GB"]
    val = float(size)
    for unit in units:
        if val < 1024 or unit == units[-1]:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return "Không rõ"


def format_duration(seconds: Optional[float]) -> Optional[str]:
    if seconds is None or seconds < 0:
        return None
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def sanitize_filename(name: str = "", ext: str = "mp4") -> str:
    """Generate a clean, short WEINI filename like weini482915.mp4."""
    safe_ext = re.sub(r"[^a-zA-Z0-9]+", "", ext or "mp4").lower()[:8] or "mp4"
    digits = "".join(str(secrets.randbelow(10)) for _ in range(6))
    return f"weini{digits}.{safe_ext}"


def extract_url_from_text(raw_text: str) -> str:
    """Extract the first http(s) URL from pasted mobile share text (e.g., Douyin/Bilibili/TikTok)."""
    text = (raw_text or "").strip()
    if not text:
        return ""
    if text.startswith(("http://", "https://")) and " " not in text:
        return text
    match = re.search(r"https?://[^\s<>'\"）)】，,]+", text)
    return match.group(0) if match else text


def validate_public_url(raw_url: str) -> str:
    url = extract_url_from_text(raw_url)
    if not url:
        raise ExtractionError("Vui lòng nhập đường dẫn URL hợp lệ.", 400)

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ExtractionError("Chỉ hỗ trợ liên kết bắt đầu bằng http:// hoặc https://.", 400)

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ExtractionError("URL không có tên miền hợp lệ.", 400)

    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith(".local"):
        raise ExtractionError("Không được phép truy cập địa chỉ nội bộ (localhost).", 400)

    try:
        ip = ipaddress.ip_address(hostname)
        _ensure_public_ip(ip)
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        except socket.gaierror as exc:
            raise ExtractionError(f"Không thể phân giải tên miền '{hostname}'.", 400) from exc
        if not infos:
            raise ExtractionError(f"Không tìm thấy địa chỉ IP cho '{hostname}'.", 400)
        for info in infos:
            ip_str = info[4][0]
            try:
                _ensure_public_ip(ipaddress.ip_address(ip_str))
            except ValueError:
                continue

    return url


def _ensure_public_ip(ip: ipaddress._BaseAddress) -> None:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise ExtractionError("Không được phép truy cập địa chỉ IP nội bộ hoặc riêng tư.", 400)


def _guess_platform(url: str, fallback: str = "Web") -> str:
    host = (urlparse(url).hostname or "").lower()
    mapping = [
        ("youtube.com", "YouTube"),
        ("youtu.be", "YouTube"),
        ("tiktok.com", "TikTok"),
        ("instagram.com", "Instagram"),
        ("facebook.com", "Facebook"),
        ("fb.watch", "Facebook"),
        ("twitter.com", "X (Twitter)"),
        ("x.com", "X (Twitter)"),
        ("pinterest.", "Pinterest"),
        ("pin.it", "Pinterest"),
        ("reddit.com", "Reddit"),
        ("vimeo.com", "Vimeo"),
        ("soundcloud.com", "SoundCloud"),
        ("bilibili.com", "Bilibili"),
        ("b23.tv", "Bilibili"),
        ("douyin.com", "Douyin"),
        ("iesdouyin.com", "Douyin"),
        ("xiaohongshu.com", "Xiaohongshu"),
        ("xhslink.com", "Xiaohongshu"),
        ("twitch.tv", "Twitch"),
    ]
    for needle, label in mapping:
        if needle in host:
            return label
    return fallback


def _ext_from_content_type(content_type: str, url: str, default: str = "bin") -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct:
        guessed = mimetypes.guess_extension(ct)
        if guessed:
            ext = guessed.lstrip(".")
            return "jpg" if ext == "jpe" else ext
    path_ext = os.path.splitext(urlparse(url).path)[1].lstrip(".").lower()
    if path_ext and len(path_ext) <= 5:
        return path_ext
    return default


def _inspect_direct_or_html(url: str) -> InspectResponse:
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"}
    try:
        with httpx.Client(follow_redirects=True, timeout=15.0, headers=headers) as client:
            resp = client.get(url)
            resp.raise_for_status()
            final_url = str(resp.url)
            validate_public_url(final_url)
            ct = (resp.headers.get("content-type") or "").lower()
            content_len = int(resp.headers["content-length"]) if resp.headers.get("content-length", "").isdigit() else None
            platform = _guess_platform(final_url, "Direct Media")

            if ct.startswith("image/"):
                ext = _ext_from_content_type(ct, final_url, "jpg")
                title = os.path.basename(urlparse(final_url).path) or f"image.{ext}"
                size = content_len or len(resp.content)
                return InspectResponse(
                    source_url=final_url,
                    platform=platform,
                    title=title,
                    thumbnail=final_url,
                    media_type="image",
                    ffmpeg_available=is_ffmpeg_available(),
                    images=[
                        ImageItem(
                            url=final_url,
                            ext=ext,
                            filesize=size,
                            filesize_text=format_bytes(size),
                            alt=title,
                        )
                    ],
                )

            if ct.startswith("video/"):
                ext = _ext_from_content_type(ct, final_url, "mp4")
                title = os.path.basename(urlparse(final_url).path) or f"video.{ext}"
                return InspectResponse(
                    source_url=final_url,
                    platform=platform,
                    title=title,
                    media_type="video",
                    ffmpeg_available=is_ffmpeg_available(),
                    videos=[
                        FormatOption(
                            format_id="direct",
                            kind="video",
                            ext=ext,
                            quality_label="Gốc (Direct)",
                            filesize=content_len,
                            filesize_text=format_bytes(content_len),
                            has_audio=True,
                            has_video=True,
                            direct_url=final_url,
                        )
                    ],
                )

            if ct.startswith("audio/"):
                ext = _ext_from_content_type(ct, final_url, "mp3")
                title = os.path.basename(urlparse(final_url).path) or f"audio.{ext}"
                return InspectResponse(
                    source_url=final_url,
                    platform=platform,
                    title=title,
                    media_type="audio",
                    ffmpeg_available=is_ffmpeg_available(),
                    audios=[
                        FormatOption(
                            format_id="direct",
                            kind="audio",
                            ext=ext,
                            quality_label="Âm thanh gốc",
                            filesize=content_len,
                            filesize_text=format_bytes(content_len),
                            has_audio=True,
                            has_video=False,
                            direct_url=final_url,
                        )
                    ],
                )

            if "text/html" in ct:
                return _parse_html_media(final_url, resp.text)

    except ExtractionError:
        raise
    except httpx.HTTPStatusError as exc:
        raise ExtractionError(
            f"Trang nguồn trả về lỗi HTTP {exc.response.status_code}. Liên kết có thể riêng tư hoặc bị giới hạn.",
            400,
        ) from exc
    except Exception as exc:
        raise ExtractionError(f"Không thể kết nối tới liên kết: {exc}", 400) from exc

    raise ExtractionError("Liên kết này không chứa video hoặc ảnh có thể tải xuống.", 400)


def _parse_html_media(base_url: str, html: str) -> InspectResponse:
    soup = BeautifulSoup(html, "html.parser")
    og_title = soup.find("meta", property="og:title")
    title = (
        (og_title.get("content") if og_title else None)
        or (soup.title.string.strip() if soup.title and soup.title.string else None)
        or _guess_platform(base_url, "Web Page")
    )

    seen_urls = set()
    images: List[ImageItem] = []

    def add_image(raw: Optional[str], alt: Optional[str] = None) -> None:
        if not raw or raw.startswith("data:"):
            return
        full = urljoin(base_url, raw.strip())
        parsed = urlparse(full)
        if parsed.scheme not in ("http", "https"):
            return
        if full in seen_urls:
            return
        lower = full.lower()
        if any(skip in lower for skip in ("favicon", "sprite", "1x1", "pixel.gif", "blank.gif")):
            return
        seen_urls.add(full)
        ext = os.path.splitext(parsed.path)[1].lstrip(".").lower()
        if ext not in ("jpg", "jpeg", "png", "webp", "gif", "avif"):
            ext = "jpg"
        images.append(ImageItem(url=full, ext=ext, alt=alt or title))

    for meta_prop in ("og:image", "og:image:secure_url", "twitter:image", "twitter:image:src"):
        for tag in soup.find_all("meta", attrs={"property": meta_prop}) + soup.find_all("meta", attrs={"name": meta_prop}):
            add_image(tag.get("content"), title)

    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-original")
        add_image(src, img.get("alt"))
        if len(images) >= 24:
            break

    if not images:
        raise ExtractionError(
            "Không tìm thấy video hoặc ảnh công khai tại liên kết này. Một số nền tảng yêu cầu bài viết ở chế độ công khai.",
            404,
        )

    return InspectResponse(
        source_url=base_url,
        platform=_guess_platform(base_url, "Web"),
        title=title.strip()[:160],
        thumbnail=images[0].url,
        media_type="gallery" if len(images) > 1 else "image",
        ffmpeg_available=is_ffmpeg_available(),
        images=images,
    )


def _get_writable_cookiefile() -> Optional[str]:
    """Return a writable copy of configured yt-dlp cookiefile (e.g. Render Secret File /etc/secrets/cookies.txt)."""
    candidates = [
        os.getenv("YTDLP_COOKIEFILE", "").strip(),
        "/etc/secrets/cookies.txt",
    ]
    src = next((p for p in candidates if p and os.path.isfile(p)), None)
    if not src:
        return None
    dst = os.path.join(tempfile.gettempdir(), "weini_ytdlp_cookies.txt")
    try:
        shutil.copyfile(src, dst)
        return dst
    except Exception:
        return src


def _extract_with_ytdlp(url: str) -> Dict[str, Any]:
    ydl_opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": False,
        "socket_timeout": 20,
        "js_runtimes": {"node": {}},
        "remote_components": ["ejs:github"],
        "http_headers": {"User-Agent": DEFAULT_USER_AGENT},
    }
    ffmpeg_path = get_ffmpeg_path()
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
    cookiefile = _get_writable_cookiefile()
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(url, download=False)


def _codec_info(vcodec: str, format_id: str = "") -> Tuple[int, str, bool]:
    """Return (priority, label, is_h264). Higher priority = better native compatibility."""
    vc = (vcodec or "").lower()
    fid = (format_id or "").lower()
    if "hev" in vc or "hvc" in vc or "h265" in vc or "265" in vc or "bytevc1" in vc or "bytevc1" in fid or "hevc" in fid:
        return 0, "HEVC", False
    if "avc" in vc or "h264" in vc or "264" in vc:
        return 3, "H.264", True
    if "vp9" in vc or "vp09" in vc:
        return 2, "VP9", False
    if "av01" in vc or "av1" in vc:
        return 1, "AV1", False
    return 1, vc.split(".")[0].upper() if vc and vc != "none" else "Auto", False


def _quality_tier(width: Optional[int], height: Optional[int], fallback_note: Optional[str] = None) -> Tuple[int, str]:
    """Compute canonical resolution tier (short side for vertical/horizontal video) and label."""
    if width and height:
        short_side = min(width, height)
    elif height:
        short_side = height
    else:
        return 0, fallback_note or "Standard"

    if short_side >= 4320:
        return 4320, "8K (4320p)"
    if short_side >= 2160:
        return 2160, "4K (2160p)"
    if short_side >= 1440:
        return 1440, "2K (1440p)"
    if short_side >= 1080:
        return 1080, "1080p Full HD"
    if short_side >= 720:
        return 720, "720p HD"
    if short_side >= 540:
        return 540, f"{short_side}p"
    if short_side >= 480:
        return 480, "480p SD"
    if short_side >= 360:
        return 360, "360p"
    return short_side, f"{short_side}p"


def _probe_content_length(url: str, extra_headers: Optional[Dict[str, str]] = None) -> Optional[int]:
    """Quick HTTP HEAD probe to get exact Content-Length for direct media URLs."""
    if not url or not url.startswith(("http://", "https://")):
        return None
    lower = url.lower()
    if ".m3u8" in lower or ".mpd" in lower:
        return None
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    if extra_headers:
        headers.update({k: v for k, v in extra_headers.items() if isinstance(k, str) and isinstance(v, str)})
    try:
        with httpx.Client(follow_redirects=True, timeout=1.5, headers=headers) as client:
            resp = client.head(url)
            if resp.status_code < 400:
                cl = resp.headers.get("content-length")
                if cl and cl.isdigit() and int(cl) > 0:
                    return int(cl)
    except Exception:
        return None
    return None


def _estimate_size_from_bitrate(f: Dict[str, Any], duration: Optional[float]) -> Optional[int]:
    if not duration or duration <= 0:
        return None
    kbps = f.get("tbr") or ((f.get("vbr") or 0) + (f.get("abr") or 0)) or f.get("vbr") or f.get("abr")
    if not kbps or kbps <= 0:
        return None
    return int((float(kbps) * 1000.0 / 8.0) * float(duration))


def _build_formats_from_info(info: Dict[str, Any], ffmpeg_ok: bool) -> Tuple[List[FormatOption], List[FormatOption], List[ImageItem]]:
    formats = info.get("formats") or []
    duration = info.get("duration") if isinstance(info.get("duration"), (int, float)) else None
    videos: List[FormatOption] = []
    audios: List[FormatOption] = []
    images: List[ImageItem] = []

    progressive = []
    video_only = []
    audio_only = []

    for f in formats:
        f_url = f.get("url")
        if not f_url:
            continue
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        ext = (f.get("ext") or "mp4").lower()
        protocol = (f.get("protocol") or "").lower()

        if ext in ("mhtml", "vtt", "srt", "ttml", "jpg", "jpeg", "png", "webp"):
            continue
        if vcodec != "none" and acodec != "none":
            progressive.append(f)
        elif vcodec != "none" and acodec == "none":
            if "m3u8" not in protocol or ffmpeg_ok:
                video_only.append(f)
        elif vcodec == "none" and acodec != "none":
            audio_only.append(f)
        elif vcodec == "none" and acodec == "none" and ext in ("mp4", "mov", "webm") and (f.get("height") or f.get("width")):
            progressive.append(f)

    best_audio = max(audio_only, key=lambda x: x.get("abr") or x.get("tbr") or 0, default=None)
    best_audio_size = 0
    if best_audio:
        best_audio_size = (
            best_audio.get("filesize")
            or best_audio.get("filesize_approx")
            or _estimate_size_from_bitrate(best_audio, duration)
            or 0
        )

    tier_best: Dict[int, Tuple[Tuple[int, int, float], FormatOption, Dict[str, Any], bool]] = {}

    def consider_candidate(f: Dict[str, Any], is_progressive: bool) -> None:
        if not is_progressive and not ffmpeg_ok:
            return
        width = f.get("width")
        height = f.get("height")
        tier_val, quality_label = _quality_tier(width, height, f.get("format_note"))
        if tier_val == 0 and not is_progressive:
            return

        fid = str(f.get("format_id") or "")
        codec_prio, codec_label, is_h264 = _codec_info(f.get("vcodec") or "", fid)
        acodec = (f.get("acodec") or "").lower()
        audio_is_aac = (not acodec) or acodec == "none" or "mp4a" in acodec or "aac" in acodec or "mp3" in acodec
        is_hevc_or_incompatible = codec_prio == 0 or ("vp9" in (f.get("vcodec") or "").lower()) or ("av01" in (f.get("vcodec") or "").lower())

        # Fast path: stream progressive MP4 directly if it's NOT known HEVC/VP9/AV1
        needs_processing = (not is_progressive) or (ffmpeg_ok and (is_hevc_or_incompatible or not audio_is_aac))

        v_size = f.get("filesize") or f.get("filesize_approx")
        estimated = False
        if not v_size:
            est = _estimate_size_from_bitrate(f, duration)
            if est:
                v_size = est
                estimated = True

        total_size = (v_size + best_audio_size) if (not is_progressive and v_size) else v_size
        size_text = f"~{format_bytes(total_size)}" if (total_size and estimated) else format_bytes(total_size)

        out_ext = "mp4" if needs_processing else (f.get("ext") or "mp4").lower()
        dl_format_id = fid if is_progressive else f"{fid}+bestaudio[ext=m4a]/{fid}+bestaudio[acodec^=mp4a]/{fid}+bestaudio/best"

        if not needs_processing:
            note = "Tải siêu nhanh • MP4 chuẩn"
        elif is_h264 and not is_progressive:
            note = "Ghép nhanh HD • MP4 (H.264)"
        else:
            note = "MP4 (H.264 chuẩn) • Không lỗi HEVC"

        # Prefer m4a/aac audio track for zero-reencode stream merging
        best_aac_audio = None
        for af in audio_only:
            ac = (af.get("acodec") or "").lower()
            if (af.get("ext") or "").lower() == "m4a" or "mp4a" in ac or "aac" in ac:
                if best_aac_audio is None or (af.get("abr") or af.get("tbr") or 0) > (best_aac_audio.get("abr") or best_aac_audio.get("tbr") or 0):
                    best_aac_audio = af
        chosen_audio = best_aac_audio or best_audio

        option = FormatOption(
            format_id=dl_format_id,
            kind="video",
            ext=out_ext,
            quality_label=quality_label,
            resolution=f"{width}x{height}" if width and height else None,
            fps=f.get("fps"),
            filesize=total_size,
            filesize_text=size_text,
            has_audio=True,
            has_video=True,
            requires_merge=needs_processing,
            direct_url=f.get("url"),
            audio_url=(chosen_audio.get("url") if (not is_progressive and chosen_audio) else None),
            is_h264=(is_h264 or not is_hevc_or_incompatible),
            note=note,
        )

        score = (1 if is_h264 else 0, 1 if is_progressive else 0, float(f.get("tbr") or f.get("vbr") or 0))
        existing = tier_best.get(tier_val)
        if existing is None or score > existing[0]:
            tier_best[tier_val] = (score, option, f, is_progressive)

    for f in progressive:
        consider_candidate(f, is_progressive=True)
    for f in video_only:
        consider_candidate(f, is_progressive=False)

    ordered_entries = [tier_best[k] for k in sorted(tier_best.keys(), reverse=True)][:10]

    # Parallel HTTP HEAD probe for any selected video still missing exact filesize
    probe_targets = [
        (idx, entry[2], entry[3])
        for idx, entry in enumerate(ordered_entries)
        if not entry[1].filesize or entry[1].filesize_text.startswith("~")
    ]
    if probe_targets:
        with ThreadPoolExecutor(max_workers=min(6, len(probe_targets))) as pool:
            futures = {
                pool.submit(_probe_content_length, raw_f.get("url") or "", raw_f.get("http_headers")): (idx, is_prog)
                for idx, raw_f, is_prog in probe_targets
            }
            for fut, (idx, is_prog) in futures.items():
                probed = fut.result()
                if probed:
                    total = probed + (best_audio_size if not is_prog else 0)
                    ordered_entries[idx][1].filesize = total
                    ordered_entries[idx][1].filesize_text = format_bytes(total)

    videos = [entry[1] for entry in ordered_entries]

    # Audio formats
    seen_audio_keys = set()
    audio_only.sort(key=lambda x: (x.get("abr") or x.get("tbr") or 0), reverse=True)
    for f in audio_only:
        ext = (f.get("ext") or "m4a").lower()
        abr = int(round(f.get("abr") or f.get("tbr") or 0))
        key = (ext, abr // 32)
        if key in seen_audio_keys:
            continue
        seen_audio_keys.add(key)

        size = f.get("filesize") or f.get("filesize_approx")
        est_flag = False
        if not size:
            size = _estimate_size_from_bitrate(f, duration)
            est_flag = bool(size)
        size_text = f"~{format_bytes(size)}" if (size and est_flag) else format_bytes(size)
        label = f"{abr} kbps ({ext.upper()})" if abr else f"Âm thanh ({ext.upper()})"
        audios.append(
            FormatOption(
                format_id=str(f.get("format_id")),
                kind="audio",
                ext=ext,
                quality_label=label,
                filesize=size,
                filesize_text=size_text,
                has_audio=True,
                has_video=False,
                requires_merge=False,
                direct_url=f.get("url"),
                note=f.get("acodec") or "Audio",
            )
        )
        if len(audios) >= 5:
            break

    # Thumbnails / images
    thumb = info.get("thumbnail")
    if thumb:
        images.append(ImageItem(url=thumb, ext="jpg", alt=info.get("title") or "Thumbnail"))

    return videos, audios, images


def _is_douyin_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(d in host for d in ("douyin.com", "iesdouyin.com"))


def _extract_douyin_id(url: str) -> Tuple[Optional[str], bool]:
    """Return (item_id, is_note) from any Douyin mobile/web URL."""
    for pattern, is_note in (
        (r"/video/(\d+)", False),
        (r"/note/(\d+)", True),
        (r"[?&]modal_id=(\d+)", False),
        (r"/slides/(\d+)", True),
    ):
        m = re.search(pattern, url)
        if m:
            return m.group(1), is_note
    return None, False


def _inspect_douyin(url: str) -> InspectResponse:
    """Inspect Douyin mobile share links (v.douyin.com) and web links via public mobile share page."""
    headers = {
        "User-Agent": MOBILE_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": "https://www.douyin.com/",
    }
    ffmpeg_ok = is_ffmpeg_available()

    try:
        with httpx.Client(follow_redirects=True, timeout=15.0, headers=headers) as client:
            item_id, is_note = _extract_douyin_id(url)
            final_url = url
            html = ""
            if not item_id:
                r = client.get(url)
                final_url = str(r.url)
                validate_public_url(final_url)
                item_id, is_note = _extract_douyin_id(final_url)
                if "window._ROUTER_DATA" in r.text:
                    html = r.text

            if not item_id:
                raise ExtractionError("Không tìm thấy ID video/ảnh Douyin từ liên kết này.", 400)

            kind_path = "note" if is_note else "video"
            if not html:
                share_page_url = f"https://www.iesdouyin.com/share/{kind_path}/{item_id}/"
                resp = client.get(share_page_url)
                resp.raise_for_status()
                html = resp.text

            m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.+?\})\s*</script>", html, re.DOTALL)
            if not m:
                raise ExtractionError(
                    "Douyin không trả về dữ liệu công khai (có thể video riêng tư hoặc bị giới hạn xác minh).",
                    403,
                )

            router_data = json.loads(m.group(1))
            loader_data = router_data.get("loaderData") or {}
            page_payload = next(
                (v for v in loader_data.values() if isinstance(v, dict) and "videoInfoRes" in v),
                None,
            )
            if not page_payload:
                raise ExtractionError("Không tìm thấy dữ liệu media trên trang chia sẻ Douyin.", 404)

            item_list = (page_payload.get("videoInfoRes") or {}).get("item_list") or []
            if not item_list:
                raise ExtractionError("Video/ảnh Douyin không tồn tại hoặc đang ở chế độ riêng tư.", 404)

            item = item_list[0]
            title = (item.get("desc") or f"Douyin {item_id}").strip()[:160]
            uploader = (item.get("author") or {}).get("nickname")
            stats = item.get("statistics") or {}
            view_count = stats.get("play_count") or stats.get("digg_count")

            videos: List[FormatOption] = []
            audios: List[FormatOption] = []
            images: List[ImageItem] = []

            # Extract images (Douyin photo/note carousel)
            raw_images = item.get("images") or []
            for idx, img_obj in enumerate(raw_images):
                urls = img_obj.get("url_list") or []
                if urls:
                    images.append(
                        ImageItem(
                            url=urls[0],
                            ext="jpg",
                            width=img_obj.get("width"),
                            height=img_obj.get("height"),
                            alt=f"{title} ({idx + 1})",
                        )
                    )

            # Extract video stream (no watermark)
            video_obj = item.get("video") or {}
            cover_urls = (video_obj.get("cover") or {}).get("url_list") or (video_obj.get("origin_cover") or {}).get("url_list") or []
            thumbnail = cover_urls[0] if cover_urls else (images[0].url if images else None)

            raw_dur = video_obj.get("duration") or item.get("duration")
            duration_sec: Optional[int] = None
            if isinstance(raw_dur, (int, float)) and raw_dur > 0:
                duration_sec = int(round(raw_dur / 1000.0)) if raw_dur > 1000 else int(round(raw_dur))

            play_urls = (video_obj.get("play_addr") or {}).get("url_list") or []
            if play_urls and not raw_images:
                clean_url = play_urls[0].replace("playwm", "play")
                width = video_obj.get("width")
                height = video_obj.get("height")
                _, quality_label = _quality_tier(width, height, "HD")
                size = _probe_content_length(clean_url, {"User-Agent": MOBILE_USER_AGENT, "Referer": "https://www.douyin.com/"})

                videos.append(
                    FormatOption(
                        format_id="douyin_direct",
                        kind="video",
                        ext="mp4",
                        quality_label=f"{quality_label} (Không logo)",
                        resolution=f"{width}x{height}" if width and height else None,
                        filesize=size,
                        filesize_text=format_bytes(size),
                        has_audio=True,
                        has_video=True,
                        requires_merge=ffmpeg_ok,
                        direct_url=clean_url,
                        is_h264=False,
                        note="MP4 (H.264 chuẩn) • Không lỗi HEVC" if ffmpeg_ok else "MP4 gốc không logo",
                    )
                )

            # Extract music / audio track if present
            music_urls = ((item.get("music") or {}).get("play_url") or {}).get("url_list") or []
            if music_urls:
                m_url = music_urls[0]
                m_size = _probe_content_length(m_url, {"User-Agent": MOBILE_USER_AGENT})
                audios.append(
                    FormatOption(
                        format_id="douyin_audio",
                        kind="audio",
                        ext="mp3",
                        quality_label="Nhạc nền gốc (MP3)",
                        filesize=m_size,
                        filesize_text=format_bytes(m_size),
                        has_audio=True,
                        has_video=False,
                        requires_merge=False,
                        direct_url=m_url,
                        note="Audio",
                    )
                )

            if thumbnail and not raw_images:
                images.append(ImageItem(url=thumbnail, ext="jpg", alt=title))

            media_type = "gallery" if len(raw_images) > 1 else ("image" if raw_images else "video")
            return InspectResponse(
                source_url=f"https://www.douyin.com/{kind_path}/{item_id}",
                platform="Douyin",
                title=title,
                uploader=uploader,
                duration=duration_sec,
                duration_text=format_duration(duration_sec) if duration_sec else None,
                view_count=view_count if isinstance(view_count, int) else None,
                thumbnail=thumbnail,
                media_type=media_type,
                ffmpeg_available=ffmpeg_ok,
                videos=videos,
                audios=audios,
                images=images,
            )
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"Không thể phân tích liên kết Douyin: {exc}", 400) from exc


def inspect_media_url(raw_url: str) -> InspectResponse:
    url = validate_public_url(raw_url)
    ffmpeg_ok = is_ffmpeg_available()

    if _is_douyin_url(url):
        return _inspect_douyin(url)

    path_ext = os.path.splitext(urlparse(url).path)[1].lower()
    if path_ext in IMAGE_EXTS or path_ext in VIDEO_EXTS or path_ext in AUDIO_EXTS:
        try:
            return _inspect_direct_or_html(url)
        except ExtractionError:
            pass

    try:
        info = _extract_with_ytdlp(url)
        if not info:
            return _inspect_direct_or_html(url)

        if info.get("_type") == "playlist" and info.get("entries"):
            entries = [e for e in info["entries"] if e]
            if entries:
                info = entries[0]

        videos, audios, images = _build_formats_from_info(info, ffmpeg_ok)
        if not videos and not audios and not images:
            return _inspect_direct_or_html(url)

        duration = info.get("duration")
        platform = info.get("extractor_key") or _guess_platform(url, "Web")
        media_type = "video" if videos else ("audio" if audios else "image")

        return InspectResponse(
            source_url=info.get("webpage_url") or url,
            platform=platform,
            title=(info.get("title") or "Media không tiêu đề").strip()[:160],
            uploader=info.get("uploader") or info.get("channel"),
            duration=int(duration) if isinstance(duration, (int, float)) else None,
            duration_text=format_duration(duration) if isinstance(duration, (int, float)) else None,
            view_count=info.get("view_count"),
            thumbnail=info.get("thumbnail") or (images[0].url if images else None),
            media_type=media_type,
            ffmpeg_available=ffmpeg_ok,
            videos=videos,
            audios=audios,
            images=images,
        )
    except yt_dlp.utils.DownloadError as exc:
        err_msg = str(exc)
        err_lower = err_msg.lower()
        platform = _guess_platform(url, "Nền tảng này")
        if "cookie" in err_lower or "login" in err_lower or "sign in" in err_lower:
            raise ExtractionError(
                f"{platform} yêu cầu đăng nhập hoặc cookie trình duyệt chống bot nên không thể trích xuất công khai tự động.",
                403,
            ) from exc
        if platform == "YouTube":
            if "429" in err_lower or "too many requests" in err_lower:
                raise ExtractionError(
                    "YouTube đang tạm giới hạn tần suất (HTTP 429) trên IP máy chủ. Hãy thử lại sau vài phút.",
                    429,
                ) from exc
            raise ExtractionError(f"YouTube không thể trích xuất video này: {err_msg[:220]}", 400) from exc
        return _inspect_direct_or_html(url)
    except ExtractionError:
        raise
    except Exception:
        return _inspect_direct_or_html(url)


def _probe_codecs(ffmpeg_path: str, filepath: str) -> Tuple[Optional[str], Optional[str]]:
    """Inspect video and audio codec names using ffmpeg stderr output."""
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-i", filepath],
            capture_output=True,
            text=True,
            timeout=15,
        )
        stderr = proc.stderr or ""
        v_match = re.search(r"Stream #\d+:\d+.*?: Video:\s*([a-zA-Z0-9_]+)", stderr)
        a_match = re.search(r"Stream #\d+:\d+.*?: Audio:\s*([a-zA-Z0-9_]+)", stderr)
        v_codec = v_match.group(1).lower() if v_match else None
        a_codec = a_match.group(1).lower() if a_match else None
        return v_codec, a_codec
    except Exception:
        return None, None


def _ensure_h264_mp4(ffmpeg_path: str, filepath: str, temp_dir: str) -> str:
    """Convert HEVC/AV1/VP9 or non-AAC audio into universally playable H.264 + AAC MP4."""
    v_codec, a_codec = _probe_codecs(ffmpeg_path, filepath)
    if v_codec is None:
        return filepath

    is_video_h264 = v_codec == "h264"
    is_audio_ok = a_codec in (None, "aac", "mp3")
    is_mp4 = os.path.splitext(filepath)[1].lower() == ".mp4"

    if is_video_h264 and is_audio_ok and is_mp4:
        return filepath

    out_path = os.path.join(temp_dir, "normalized_h264.mp4")
    cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-i", filepath]

    if is_video_h264:
        cmd += ["-c:v", "copy"]
    else:
        ff_threads = os.getenv("FFMPEG_THREADS", "1")
        ff_preset = os.getenv("FFMPEG_PRESET", "ultrafast")
        cmd += ["-c:v", "libx264", "-preset", ff_preset, "-crf", "22", "-pix_fmt", "yuv420p", "-threads", ff_threads]

    if a_codec is not None:
        if is_audio_ok:
            cmd += ["-c:a", "copy"]
        else:
            cmd += ["-c:a", "aac", "-b:a", "128k"]

    cmd += ["-movflags", "+faststart", out_path]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=75)
        if proc.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            return out_path
    except subprocess.TimeoutExpired:
        return filepath
    return filepath


def download_direct_url_to_temp(direct_url: str, title: str = "media", ext: str = "mp4") -> Tuple[str, str, str]:
    """Download a direct video URL (e.g. Douyin CDN) into temp dir and ensure H.264 MP4 compatibility."""
    safe_url = validate_public_url(direct_url)
    temp_dir = tempfile.mkdtemp(prefix="mediadl_direct_")
    raw_path = os.path.join(temp_dir, f"source.{ext or 'mp4'}")
    ffmpeg_path = get_ffmpeg_path()

    headers = {"User-Agent": MOBILE_USER_AGENT, "Referer": "https://www.douyin.com/"}
    try:
        with httpx.Client(follow_redirects=True, timeout=60.0, headers=headers) as client:
            with client.stream("GET", safe_url) as resp:
                resp.raise_for_status()
                with open(raw_path, "wb") as fp:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        fp.write(chunk)

        filepath = raw_path
        if ffmpeg_path and os.path.exists(raw_path) and os.path.getsize(raw_path) > 0:
            filepath = _ensure_h264_mp4(ffmpeg_path, raw_path, temp_dir)

        final_ext = os.path.splitext(filepath)[1].lstrip(".") or "mp4"
        filename = sanitize_filename(title or "media", final_ext)
        return temp_dir, filepath, filename
    except Exception as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise ExtractionError(f"Không thể tải video trực tiếp: {exc}", 502) from exc


def download_with_ytdlp_to_temp(url: str, format_id: str, force_h264: bool = False) -> Tuple[str, str, str]:
    """Downloads a format via yt-dlp into a temp dir and ensures H.264 MP4 compatibility."""
    validate_public_url(url)
    temp_dir = tempfile.mkdtemp(prefix="mediadl_")
    outtmpl = os.path.join(temp_dir, "%(title).80s.%(ext)s")
    ffmpeg_path = get_ffmpeg_path()

    ydl_opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "format": format_id or "best",
        "outtmpl": outtmpl,
        "noplaylist": True,
        "socket_timeout": 20,
        "concurrent_fragment_downloads": 8,
        "js_runtimes": {"node": {}},
        "remote_components": ["ejs:github"],
        "retries": 3,
        "extractor_retries": 3,
        "fragment_retries": 3,
        "http_headers": {"User-Agent": DEFAULT_USER_AGENT},
    }
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
        ydl_opts["merge_output_format"] = "mp4"
    cookiefile = _get_writable_cookiefile()
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile

    last_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                filepath = ydl.prepare_filename(info)
                if not os.path.exists(filepath):
                    files = [
                        os.path.join(temp_dir, f)
                        for f in os.listdir(temp_dir)
                        if not f.endswith(".part")
                    ]
                    if not files:
                        raise ExtractionError("Không tạo được tệp tải xuống.", 500)
                    filepath = max(files, key=os.path.getsize)

                # Only transcode HEVC/VP9/AV1 -> H.264 when force_h264 is enabled (keeps cloud downloads fast!)
                if ffmpeg_path and force_h264:
                    filepath = _ensure_h264_mp4(ffmpeg_path, filepath, temp_dir)

                ext = os.path.splitext(filepath)[1].lstrip(".") or "mp4"
                filename = sanitize_filename(info.get("title") or "media", ext)
                return temp_dir, filepath, filename
        except ExtractionError:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            break

    shutil.rmtree(temp_dir, ignore_errors=True)
    raise ExtractionError(f"Tải xuống thất bại sau nhiều lần thử: {last_exc}", 502)
