"""Configuração centralizada carregada via variáveis de ambiente (.env)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - fallback defensivo
    load_dotenv = None


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_env_file() -> None:
    env_path = PROJECT_ROOT / ".env"
    if load_dotenv is not None and env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False)


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "sim"}


def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _get_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


@dataclass(frozen=True)
class Settings:
    # Servidor (127.0.0.1 por padrão para nunca expor porta 8000 na rede local/Wi-Fi)
    app_host: str
    app_port: int
    app_env: str
    log_level: str

    # URLs, CORS e Trusted Hosts
    public_media_base_url: str
    frontend_curation_url: str
    cors_allowed_origins: tuple[str, ...]
    allowed_hosts: tuple[str, ...]

    # Segurança, Rate Limit e Anti-DoS
    api_key: str
    max_upload_mb: int
    min_free_disk_mb: int
    max_queue_pending: int
    max_extracted_frames: int
    max_video_scan_frames: int
    max_input_frame_side: int
    rate_limit_per_minute: int
    upload_rate_limit_per_minute: int
    auth_fail_ban_threshold: int
    auth_fail_ban_seconds: int

    # MongoDB
    mongo_uri: str
    mongo_db_name: str
    mongo_timeout_ms: int

    # SMTP
    smtp_server: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from_name: str

    # Webhook opcional para API Principal (Node)
    node_webhook_url: str
    node_webhook_secret: str

    # Storage e pipeline visual
    project_root: Path
    storage_dir: Path
    storage_backend: str
    image_format: str
    webp_quality: int
    thumbnail_size: int
    min_face_size_px: int
    min_laplacian_sharpness: float
    min_temporal_frame_gap: int
    max_head_yaw_deg: float
    max_head_pitch_deg: float
    max_concurrent_jobs: int
    recover_queue_on_startup: bool

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def videos_dir(self) -> Path:
        return self.storage_dir / "videos"

    @property
    def faces_dir(self) -> Path:
        return self.storage_dir / "faces"

    @property
    def thumbnails_dir(self) -> Path:
        return self.faces_dir / "thumbs"

    @property
    def queue_dir(self) -> Path:
        return self.storage_dir / "fila_processamento"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def min_free_disk_bytes(self) -> int:
        return self.min_free_disk_mb * 1024 * 1024

    def ensure_directories(self) -> None:
        for directory in (
            self.storage_dir,
            self.videos_dir,
            self.faces_dir,
            self.thumbnails_dir,
            self.queue_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    _load_env_file()

    cors_raw = os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "https://grimcoach.com.br,https://www.grimcoach.com.br,http://localhost:3000,http://localhost:5173",
    )
    cors_origins = tuple(
        origin.strip().rstrip("/")
        for origin in cors_raw.split(",")
        if origin.strip()
    )

    hosts_raw = os.getenv(
        "ALLOWED_HOSTS",
        "api.grimcoach.com.br,localhost,127.0.0.1",
    )
    allowed_hosts = tuple(
        host.strip().lower()
        for host in hosts_raw.split(",")
        if host.strip()
    )

    storage_dir_env = os.getenv("STORAGE_DIR", "").strip()
    storage_dir = Path(storage_dir_env) if storage_dir_env else (PROJECT_ROOT / "storage")

    image_format = os.getenv("IMAGE_FORMAT", "webp").strip().lower()
    if image_format not in {"webp", "png", "jpg", "jpeg"}:
        image_format = "webp"

    return Settings(
        app_host=os.getenv("APP_HOST", "127.0.0.1").strip(),
        app_port=_get_int("APP_PORT", 8000),
        app_env=os.getenv("APP_ENV", "production").strip().lower(),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        public_media_base_url=os.getenv("PUBLIC_MEDIA_BASE_URL", "").strip().rstrip("/"),
        frontend_curation_url=os.getenv(
            "FRONTEND_CURATION_URL", "https://grimcoach.com.br/colaborador"
        ).strip(),
        cors_allowed_origins=cors_origins,
        allowed_hosts=allowed_hosts,
        api_key=os.getenv("API_KEY", "").strip(),
        max_upload_mb=max(1, _get_int("MAX_UPLOAD_MB", 50)),
        min_free_disk_mb=max(256, _get_int("MIN_FREE_DISK_MB", 2048)),
        max_queue_pending=max(1, _get_int("MAX_QUEUE_PENDING", 15)),
        max_extracted_frames=max(10, _get_int("MAX_EXTRACTED_FRAMES", 120)),
        max_video_scan_frames=max(30, _get_int("MAX_VIDEO_SCAN_FRAMES", 1800)),
        max_input_frame_side=max(320, _get_int("MAX_INPUT_FRAME_SIDE", 1280)),
        rate_limit_per_minute=max(30, _get_int("RATE_LIMIT_PER_MINUTE", 240)),
        upload_rate_limit_per_minute=max(2, _get_int("UPLOAD_RATE_LIMIT_PER_MINUTE", 20)),
        auth_fail_ban_threshold=max(5, _get_int("AUTH_FAIL_BAN_THRESHOLD", 15)),
        auth_fail_ban_seconds=max(60, _get_int("AUTH_FAIL_BAN_SECONDS", 300)),
        mongo_uri=os.getenv("MONGO_URI", "mongodb://localhost:27017").strip(),
        mongo_db_name=os.getenv("MONGO_DB_NAME", "grimcoach").strip(),
        mongo_timeout_ms=max(1000, _get_int("MONGO_TIMEOUT_MS", 5000)),
        smtp_server=os.getenv("SMTP_SERVER", "smtp.gmail.com").strip(),
        smtp_port=_get_int("SMTP_PORT", 587),
        smtp_user=os.getenv("SMTP_USER", "").strip(),
        smtp_password=os.getenv("SMTP_PASSWORD", "").strip(),
        smtp_from_name=os.getenv("SMTP_FROM_NAME", "GrimCoach - Coleta Facial").strip(),
        node_webhook_url=os.getenv("NODE_WEBHOOK_URL", "").strip(),
        node_webhook_secret=os.getenv("NODE_WEBHOOK_SECRET", "").strip(),
        project_root=PROJECT_ROOT,
        storage_dir=storage_dir,
        storage_backend=os.getenv("STORAGE_BACKEND", "local").strip().lower(),
        image_format=image_format,
        webp_quality=min(100, max(50, _get_int("WEBP_QUALITY", 88))),
        thumbnail_size=min(512, max(64, _get_int("THUMBNAIL_SIZE", 160))),
        min_face_size_px=max(32, _get_int("MIN_FACE_SIZE_PX", 64)),
        min_laplacian_sharpness=max(0.0, _get_float("MIN_LAPLACIAN_SHARPNESS", 25.0)),
        min_temporal_frame_gap=max(1, _get_int("MIN_TEMPORAL_FRAME_GAP", 6)),
        max_head_yaw_deg=max(10.0, _get_float("MAX_HEAD_YAW_DEG", 35.0)),
        max_head_pitch_deg=max(10.0, _get_float("MAX_HEAD_PITCH_DEG", 30.0)),
        max_concurrent_jobs=max(1, _get_int("MAX_CONCURRENT_JOBS", 1)),
        recover_queue_on_startup=_get_bool("RECOVER_QUEUE_ON_STARTUP", True),
    )
