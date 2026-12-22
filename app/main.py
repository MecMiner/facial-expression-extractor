"""Application factory e ciclo de vida FastAPI (GrimCoach Media API) com hardening de produção."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.core.config import Settings, get_settings
from app.core.constants import CONTRACT_VERSION
from app.core.logging_config import setup_logging
from app.core.rate_limit import InMemoryRateLimiter
from app.core.security import extract_client_ip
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
    rate_limiter = InMemoryRateLimiter(
        window_seconds=60,
        auth_fail_threshold=cfg.auth_fail_ban_threshold,
        auth_ban_seconds=cfg.auth_fail_ban_seconds,
    )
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
            if cfg.is_production:
                logger.critical(
                    "[SECURITY] API_KEY ausente em produção! Rotas protegidas retornarão 503 (fail-closed)."
                )
            else:
                logger.warning(
                    "API_KEY não configurada (modo %s). Defina API_KEY antes de ir para produção.",
                    cfg.app_env,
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

    # Em produção, desativa Swagger/OpenAPI públicos para impedir enumeração de rotas
    docs_url = None if cfg.is_production else "/docs"
    redoc_url = None if cfg.is_production else "/redoc"
    openapi_url = None if cfg.is_production else "/openapi.json"

    app_instance = FastAPI(
        title="GrimCoach - Media Extraction & Curation API",
        description=(
            "API e Worker de extração de expressões faciais via Py-Feat (FACS), "
            "alinhada ao CONTRATO_API_DADOS.md para integração com Portal Web, API Node e App Mobile."
        ),
        version=CONTRACT_VERSION,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )

    # TrustedHostMiddleware em produção impede Host Header Injection
    if cfg.is_production and cfg.allowed_hosts:
        app_instance.add_middleware(
            TrustedHostMiddleware,
            allowed_hosts=list(cfg.allowed_hosts),
        )

    # CORS seguro (sem combinar '*' com allow_credentials=True)
    allow_all = "*" in cfg.cors_allowed_origins or not cfg.cors_allowed_origins
    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if allow_all else list(cfg.cors_allowed_origins),
        allow_credentials=not allow_all,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Content-Type", "X-API-Key", "Accept"],
    )

    @app_instance.middleware("http")
    async def security_and_rate_limit_middleware(request: Request, call_next):
        client_ip = extract_client_ip(request)
        path = request.url.path

        # 1. Bloqueio de IP banido por tentativas repetidas de força bruta em X-API-Key
        banned, ban_retry = rate_limiter.is_banned(client_ip)
        if banned:
            return JSONResponse(
                status_code=429,
                content={"detail": "Acesso temporariamente bloqueado por excesso de tentativas inválidas."},
                headers={"Retry-After": str(ban_retry)},
            )

        # 2. Rate limiting por categoria de endpoint
        if path == "/api/v1/enviar-video" and request.method == "POST":
            allowed, retry_after = rate_limiter.allow_request(
                f"upload:{client_ip}", cfg.upload_rate_limit_per_minute
            )
        elif path == "/health":
            allowed, retry_after = rate_limiter.allow_request(f"health:{client_ip}", 60)
        else:
            allowed, retry_after = rate_limiter.allow_request(
                f"global:{client_ip}", cfg.rate_limit_per_minute
            )

        if not allowed:
            logger.warning("[SECURITY] Rate limit excedido para IP %s em %s", client_ip, path)
            return JSONResponse(
                status_code=429,
                content={"detail": "Limite de requisições excedido. Tente novamente em instantes."},
                headers={"Retry-After": str(retry_after)},
            )

        response = await call_next(request)

        # 3. Headers de hardening HTTP em todas as respostas
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if cfg.is_production:
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'none'; img-src 'self'; frame-ancestors 'none'",
            )
        return response

    # Serviços injetados no estado da aplicação
    app_instance.state.settings = cfg
    app_instance.state.repository = repo
    app_instance.state.storage = media_storage
    app_instance.state.vision = vision_pipeline
    app_instance.state.mailer = email_service
    app_instance.state.webhook = webhook_service
    app_instance.state.worker = worker
    app_instance.state.rate_limiter = rate_limiter

    app_instance.include_router(router)
    return app_instance


app = create_app()
