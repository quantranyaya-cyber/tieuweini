from typing import List, Optional
from pydantic import BaseModel, Field


class InspectRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048, description="Public media URL to inspect")


class FormatOption(BaseModel):
    format_id: str
    kind: str  # "video" | "audio" | "image"
    ext: str
    quality_label: str
    resolution: Optional[str] = None
    fps: Optional[float] = None
    filesize: Optional[int] = None
    filesize_text: str = "Không rõ"
    has_audio: bool = True
    has_video: bool = True
    requires_merge: bool = False
    direct_url: Optional[str] = None
    audio_url: Optional[str] = None
    is_h264: bool = True
    note: Optional[str] = None


class ImageItem(BaseModel):
    url: str
    ext: str = "jpg"
    width: Optional[int] = None
    height: Optional[int] = None
    filesize: Optional[int] = None
    filesize_text: str = "Không rõ"
    alt: Optional[str] = None


class InspectResponse(BaseModel):
    source_url: str
    platform: str
    title: str
    uploader: Optional[str] = None
    duration: Optional[int] = None
    duration_text: Optional[str] = None
    view_count: Optional[int] = None
    thumbnail: Optional[str] = None
    media_type: str  # "video" | "image" | "gallery" | "audio"
    ffmpeg_available: bool = False
    videos: List[FormatOption] = Field(default_factory=list)
    audios: List[FormatOption] = Field(default_factory=list)
    images: List[ImageItem] = Field(default_factory=list)
