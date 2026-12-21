"""Application factory e ciclo de vida FastAPI (GrimCoach Media API)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.core.config import Settings, get_settings
from app.core.constants import CONTRACT_VERSION
from app.core.logging_config import setup_logging
from app.db.repository import MediaRepository
from app.services.mailer import EmailService
from app.services.storage import MediaStorage, create_storage
from app.services.vision_pipeline import VisionPipeline
from app.services.webhook import NodeWebhookService
from app.services.worker import VideoProcessingWorker


def create_app(
    *,
    settings: Optional[Settings] = None,
    repository: Optional[MediaRepository] = None,
    storage: Optional[MediaStorage] = None,
    vision: Optional[VisionPipeline] = None,
    mailer: Optional[EmailService] = None,
    webhook: Optional[NodeWebhookService] = None,
    preload_detector: bool = True,
    connect_db: bool = True,
) -> FastAPI:
    cfg = settings or get_settings()
    logger = setup_logging(cfg.log_level)
    cfg.ensure_directories()

    repo = repository or MediaRepository(cfg)
    media_storage = storage or create_storage(cfg)
    vision_pipeline = vision or VisionPipeline(cfg)
    email_service = mailer or EmailService(cfg)
    webhook_service = webhook or NodeWebhookService(cfg)
    worker = VideoProcessingWorker(
        settings=cfg,
        repository=repo,
        storage=media_storage,
        vision=vision_pipeline,
        mailer=email_service,
        webhook=webhook_service,
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        if not cfg.api_key:
            logger.warning(
                "API_KEY não configurada no .env (modo transição). Defina API_KEY para produção."
            )

        if connect_db:
            try:
                repo.connect()
            except Exception as exc:
                logger.error("Erro ao conectar ao MongoDB no startup: %s", exc)

        if preload_detector:
            try:
                vision_pipeline.load_detector()
            except Exception as exc:
                logger.error("Erro ao pré-carregar detector Py-Feat: %s", exc)

        if connect_db and repo.connected:
            await worker.recover_pending_jobs()

        yield

        if connect_db:
            repo.close()

    app_instance = FastAPI(
        title="GrimCoach - Media Extraction & Curation API",
        description=(
            "API e Worker de extração de expressões faciais via Py-Feat (FACS), "
            "alinhada ao CONTRATO_API_DADOS.md para integração com Portal Web, API Node e App Mobile."
        ),
        version=CONTRACT_VERSION,
        lifespan=lifespan,
    )

    # CORS seguro (sem combinar '*' com allow_credentials=True)
    allow_all = "*" in cfg.cors_allowed_origins or not cfg.cors_allowed_origins
    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if allow_all else list(cfg.cors_allowed_origins),
        allow_credentials=not allow_all,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["*"],
    )

    # Serviços injetados no estado da aplicação
    app_instance.state.settings = cfg
    app_instance.state.repository = repo
    app_instance.state.storage = media_storage
    app_instance.state.vision = vision_pipeline
    app_instance.state.mailer = email_service
    app_instance.state.webhook = webhook_service
    app_instance.state.worker = worker

    # Arquivos estáticos locais (faces/ inclui thumbs/)
    app_instance.mount("/static/faces", StaticFiles(directory=str(cfg.faces_dir)), name="faces")
    app_instance.mount("/static/videos", StaticFiles(directory=str(cfg.videos_dir)), name="videos")

    app_instance.include_router(router)
    return app_instance


app = create_app()
