import asyncio
import glob
import os
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from backend.extractor import (
    DEFAULT_USER_AGENT,
    MOBILE_USER_AGENT,
    ExtractionError,
    download_direct_url_to_temp,
    download_with_ytdlp_to_temp,
    inspect_media_url,
    is_ffmpeg_available,
    sanitize_filename,
    validate_public_url,
)
from backend.schemas import InspectRequest, InspectResponse

BASE_DIR = Path(__file__).resolve().parent.parent
PUBLIC_DIR = BASE_DIR / "public"

MAX_CONCURRENT_DOWNLOADS = max(1, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "3")))
MAX_CONCURRENT_INSPECTS = max(2, int(os.getenv("MAX_CONCURRENT_INSPECTS", "12")))
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
INSPECT_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_INSPECTS)


def _cleanup_orphan_temp_dirs() -> None:
    tmp_root = tempfile.gettempdir()
    for path in glob.glob(os.path.join(tmp_root, "mediadl_*")):
        shutil.rmtree(path, ignore_errors=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _cleanup_orphan_temp_dirs()
    yield
    _cleanup_orphan_temp_dirs()


app = FastAPI(
    title="ClipDrop — Multi-Platform Media Downloader API",
    version="1.1.0",
    description="API phân tích xem trước và tải video, âm thanh, ảnh đa nền tảng (riêng tư, đa thiết bị).",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


@app.get("/api/health")
def health_check():
    return {
        "status": "ok",
        "service": "clipdrop-media-downloader",
        "ffmpeg_available": is_ffmpeg_available(),
    }


@app.post("/api/inspect", response_model=InspectResponse)
async def api_inspect(payload: InspectRequest):
    async with INSPECT_SEMAPHORE:
        try:
            return await run_in_threadpool(inspect_media_url, payload.url)
        except ExtractionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.get("/api/proxy-image")
async def api_proxy_image(url: str = Query(..., min_length=4, max_length=2048)):
    try:
        safe_url = validate_public_url(url)
    except ExtractionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "image/*,*/*;q=0.8"}
    lower_url = safe_url.lower()
    if "hdslb.com" in lower_url or "bilibili.com" in lower_url:
        headers["Referer"] = "https://www.bilibili.com/"
    elif "douyinpic.com" in lower_url or "douyin.com" in lower_url:
        headers["Referer"] = "https://www.douyin.com/"
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=12.0, headers=headers) as client:
            resp = await client.get(safe_url)
            resp.raise_for_status()
            validate_public_url(str(resp.url))
            ct = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
            if not ct.startswith("image/"):
                raise HTTPException(status_code=400, detail="Liên kết không phải định dạng ảnh.")
            if len(resp.content) > 10 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="Ảnh xem trước vượt quá giới hạn 10MB.")
            return Response(
                content=resp.content,
                media_type=ct,
                headers={"Cache-Control": "public, max-age=3600"},
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không thể tải ảnh xem trước: {exc}") from exc


@app.get("/api/download")
async def api_download(
    url: str = Query(..., min_length=4, max_length=2048, description="Original webpage URL or direct media URL"),
    format_id: Optional[str] = Query(None, description="yt-dlp format_id (omit for direct URL)"),
    direct_url: Optional[str] = Query(None, description="Direct stream URL when available"),
    title: str = Query("media", max_length=160),
    ext: str = Query("mp4", max_length=10),
    requires_merge: bool = Query(False),
):
    try:
        safe_source = validate_public_url(url)
        safe_direct = validate_public_url(direct_url) if direct_url else None
    except ExtractionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    filename = sanitize_filename(title, ext)
    encoded_filename = quote(filename)
    disposition = f"attachment; filename=\"{filename}\"; filename*=UTF-8''{encoded_filename}"

    # Case 0: Direct URL requiring H.264 normalization (e.g. Douyin CDN stream)
    if safe_direct and requires_merge and format_id == "douyin_direct":
        return await _serve_direct_normalized_download(safe_direct, title, ext)

    # Case 1: Direct streamable URL (image, direct video/audio, or progressive yt-dlp URL)
    if safe_direct and not requires_merge:
        headers = {"User-Agent": MOBILE_USER_AGENT if "douyin" in safe_direct.lower() else DEFAULT_USER_AGENT}
        if "douyin" in safe_direct.lower():
            headers["Referer"] = "https://www.douyin.com/"
        client = httpx.AsyncClient(follow_redirects=True, timeout=30.0, headers=headers)
        try:
            req = client.build_request("GET", safe_direct)
            upstream = await client.send(req, stream=True)
            if upstream.status_code >= 400:
                await upstream.aclose()
                await client.aclose()
                # Fall back to yt-dlp if direct URL rejected (e.g. missing signed headers)
                if format_id and format_id != "direct":
                    return await _serve_ytdlp_download(safe_source, format_id)
                raise HTTPException(status_code=502, detail=f"Nguồn trả về lỗi HTTP {upstream.status_code}.")

            media_type = upstream.headers.get("content-type", "application/octet-stream")
            resp_headers = {"Content-Disposition": disposition}
            if upstream.headers.get("content-length"):
                resp_headers["Content-Length"] = upstream.headers["content-length"]

            async def iter_stream():
                try:
                    async for chunk in upstream.aiter_bytes(chunk_size=65536):
                        yield chunk
                finally:
                    await upstream.aclose()
                    await client.aclose()

            return StreamingResponse(iter_stream(), media_type=media_type, headers=resp_headers)
        except HTTPException:
            raise
        except Exception:
            await client.aclose()
            if format_id and format_id != "direct":
                return await _serve_ytdlp_download(safe_source, format_id)
            raise HTTPException(status_code=502, detail="Không thể tải luồng dữ liệu từ nguồn.")

    # Case 2: Use yt-dlp to download/merge into temp file and stream back
    if format_id:
        return await _serve_ytdlp_download(safe_source, format_id)

    raise HTTPException(status_code=400, detail="Thiếu thông tin định dạng hoặc liên kết tải xuống.")


async def _serve_direct_normalized_download(direct_url: str, title: str, ext: str) -> FileResponse:
    async with DOWNLOAD_SEMAPHORE:
        try:
            temp_dir, filepath, filename = await run_in_threadpool(download_direct_url_to_temp, direct_url, title, ext)
        except ExtractionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    return FileResponse(
        path=filepath,
        filename=filename,
        media_type="video/mp4",
        background=BackgroundTask(shutil.rmtree, temp_dir, True),
    )


async def _serve_ytdlp_download(source_url: str, format_id: str) -> FileResponse:
    async with DOWNLOAD_SEMAPHORE:
        try:
            temp_dir, filepath, filename = await run_in_threadpool(download_with_ytdlp_to_temp, source_url, format_id)
        except ExtractionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    ext = os.path.splitext(filename)[1].lower()
    mime_map = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".m4a": "audio/mp4",
        ".mp3": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".wav": "audio/wav",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    media_type = mime_map.get(ext, "application/octet-stream")

    return FileResponse(
        path=filepath,
        filename=filename,
        media_type=media_type,
        background=BackgroundTask(shutil.rmtree, temp_dir, True),
    )


# Mount static frontend at root (serves public/index.html)
if PUBLIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(PUBLIC_DIR), html=True), name="static")
