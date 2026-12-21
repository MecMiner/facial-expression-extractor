"""Abstração de storage de mídias (Local hoje, preparado para R2/S3 amanhã)."""

from __future__ import annotations

import hashlib
import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image

from app.core.config import Settings


@dataclass(frozen=True)
class StoredFaceMedia:
    capture_id: str
    storage_key: str
    thumbnail_storage_key: str
    local_path: str
    thumbnail_local_path: str
    mime_type: str
    sha256: str
    size_bytes: int
    thumbnail_sha256: str
    thumbnail_size_bytes: int


@dataclass(frozen=True)
class StoredVideoMedia:
    session_id: str
    storage_key: str
    local_path: str
    mime_type: str
    sha256: str
    size_bytes: int


class MediaStorage(ABC):
    """Interface de persistência de mídia para desacoplar disco local de CDN/Object Storage."""

    @abstractmethod
    def save_face_image(self, face_bgr: np.ndarray, capture_id: str) -> StoredFaceMedia:
        raise NotImplementedError

    @abstractmethod
    def save_video(self, source_path: Path, session_id: str, extension: str) -> StoredVideoMedia:
        raise NotImplementedError

    @abstractmethod
    def build_public_url(self, storage_key: str, fallback_base_url: str = "") -> str:
        raise NotImplementedError

    @staticmethod
    def compute_sha256(file_path: Path) -> str:
        hasher = hashlib.sha256()
        with file_path.open("rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()


class LocalMediaStorage(MediaStorage):
    """Implementação em disco local servida em /static/faces e /static/videos."""

    _VIDEO_MIME_BY_EXT = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".avi": "video/x-msvideo",
        ".mkv": "video/x-matroska",
    }

    _IMAGE_MIME_BY_FMT = {
        "webp": "image/webp",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
    }

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settings.ensure_directories()

    def _encode_image(self, image_bgr: np.ndarray, dest_path: Path, fmt: str) -> tuple[str, int]:
        rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb)
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        if fmt == "webp":
            pil_img.save(dest_path, format="WEBP", quality=self.settings.webp_quality, method=6)
        elif fmt in {"jpg", "jpeg"}:
            pil_img.save(dest_path, format="JPEG", quality=self.settings.webp_quality, optimize=True)
        else:
            pil_img.save(dest_path, format="PNG", optimize=True)

        sha256 = self.compute_sha256(dest_path)
        size_bytes = dest_path.stat().st_size
        return sha256, size_bytes

    def save_face_image(self, face_bgr: np.ndarray, capture_id: str) -> StoredFaceMedia:
        fmt = self.settings.image_format
        ext = "jpg" if fmt == "jpeg" else fmt
        mime_type = self._IMAGE_MIME_BY_FMT.get(fmt, "image/webp")

        filename = f"{capture_id}.{ext}"
        thumb_filename = f"{capture_id}_thumb.{ext}"

        face_path = self.settings.faces_dir / filename
        thumb_path = self.settings.thumbnails_dir / thumb_filename

        sha256, size_bytes = self._encode_image(face_bgr, face_path, fmt)

        thumb_size = self.settings.thumbnail_size
        thumb_bgr = cv2.resize(face_bgr, (thumb_size, thumb_size), interpolation=cv2.INTER_AREA)
        thumb_sha256, thumb_size_bytes = self._encode_image(thumb_bgr, thumb_path, fmt)

        return StoredFaceMedia(
            capture_id=capture_id,
            storage_key=f"faces/{filename}",
            thumbnail_storage_key=f"faces/thumbs/{thumb_filename}",
            local_path=str(face_path),
            thumbnail_local_path=str(thumb_path),
            mime_type=mime_type,
            sha256=sha256,
            size_bytes=size_bytes,
            thumbnail_sha256=thumb_sha256,
            thumbnail_size_bytes=thumb_size_bytes,
        )

    def save_video(self, source_path: Path, session_id: str, extension: str) -> StoredVideoMedia:
        ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
        filename = f"{session_id}{ext}"
        dest_path = self.settings.videos_dir / filename
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        shutil.move(str(source_path), str(dest_path))
        sha256 = self.compute_sha256(dest_path)
        size_bytes = dest_path.stat().st_size
        mime_type = self._VIDEO_MIME_BY_EXT.get(ext, "application/octet-stream")

        return StoredVideoMedia(
            session_id=session_id,
            storage_key=f"videos/{filename}",
            local_path=str(dest_path),
            mime_type=mime_type,
            sha256=sha256,
            size_bytes=size_bytes,
        )

    def build_public_url(self, storage_key: str, fallback_base_url: str = "") -> str:
        clean_key = (storage_key or "").lstrip("/")
        base = (self.settings.public_media_base_url or fallback_base_url or "").rstrip("/")
        if not base:
            return f"/static/{clean_key}"
        return f"{base}/static/{clean_key}"


def create_storage(settings: Settings) -> MediaStorage:
    """Factory de storage (extensível para R2/S3 futuramente)."""
    if settings.storage_backend == "local":
        return LocalMediaStorage(settings)
    raise ValueError(f"Storage backend não suportado: {settings.storage_backend}")
