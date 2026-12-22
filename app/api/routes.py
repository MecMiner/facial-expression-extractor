"""Rotas REST da API de Captação e Extração de Mídias (grimcoach-media-api)."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from app.core.config import Settings, get_settings
from app.core.constants import (
    AGE_GROUPS_VALIDOS,
    ALLOWED_VIDEO_EXTENSIONS,
    CONTRACT_VERSION,
    EMOCOES_VALIDAS,
    NIVEIS_DIFICULDADE_VALIDOS,
    TARGET_USAGES_VALIDOS,
    normalize_emotion,
)
from app.core.security import (
    ensure_sufficient_disk_space,
    extract_client_ip,
    generate_participant_code,
    hash_ip,
    save_upload_with_limit,
    verify_api_key,
)
from app.db.repository import MediaRepository
from app.schemas.media import (
    CaptureContractItem,
    CaptureListResponse,
    ExpressionPackItem,
    ExpressionPackResponse,
    HealthResponse,
    JobStatusResponse,
    ReviewUpdateRequest,
    VideoSubmissionResponse,
)
from app.services.worker import VideoJobPayload

logger = logging.getLogger("GrimCoachMediaAPI.routes")
router = APIRouter()

_ALLOWED_FACE_MIME: dict[str, str] = {
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _resolve_request_base_url(request: Request) -> str:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    return f"{scheme}://{host}" if host else ""


def _parse_target_usage(raw_usage: str) -> list[str]:
    if not raw_usage or not raw_usage.strip():
        return ["game_phases"]
    items = [part.strip().lower() for part in raw_usage.split(",") if part.strip()]
    valid = [item for item in items if item in TARGET_USAGES_VALIDOS]
    return valid or ["game_phases"]


@router.get("/static/faces/{file_path:path}", include_in_schema=False)
async def serve_face_image(file_path: str, request: Request):
    """Serve somente imagens de rostos recortados com bloqueio estrito contra path traversal."""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    if not file_path or "\\" in file_path or ".." in file_path or "\x00" in file_path:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")

    faces_root = settings.faces_dir.resolve()
    try:
        candidate = (faces_root / file_path).resolve()
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")

    if not candidate.is_relative_to(faces_root) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")

    ext = candidate.suffix.lower()
    media_type = _ALLOWED_FACE_MIME.get(ext)
    if not media_type:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")

    return FileResponse(
        path=candidate,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/health", response_model=HealthResponse, tags=["Monitoramento"])
async def health_check(request: Request):
    repo: MediaRepository = request.app.state.repository
    vision = request.app.state.vision

    mongo_ok = await asyncio.to_thread(repo.ping)
    queue_pending = await asyncio.to_thread(repo.count_pending_submissions) if mongo_ok else 0

    return HealthResponse(
        status="online" if mongo_ok else "degraded",
        service="grimcoach-media-api",
        contractVersion=CONTRACT_VERSION,
        mongoConnected=mongo_ok,
        detectorLoaded=vision.is_loaded,
        device=vision.device,
        queuePending=queue_pending,
        horario=datetime.now(timezone.utc).isoformat(),
    )


@router.post(
    "/api/v1/enviar-video",
    status_code=202,
    response_model=VideoSubmissionResponse,
    dependencies=[Depends(verify_api_key)],
    tags=["Ingestão de Vídeos"],
)
async def receber_video_assincrono(
    request: Request,
    video: UploadFile = File(...),
    selected_emotion: str = Form(...),
    email: str = Form(...),
    consent_version: str = Form("v1.0-2026"),
    consent_signed: bool = Form(True),
    participant_age_group: str = Form("unknown"),
    participant_code: Optional[str] = Form(None),
    target_usage: str = Form("game_phases"),
    skip_frames: int = Form(2, ge=1, le=30),
    amostras_por_nivel: int = Form(2, ge=1, le=10),
    tamanho_imagem: int = Form(512, ge=256, le=1024),
):
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    repo: MediaRepository = request.app.state.repository
    worker = request.app.state.worker

    if not repo.connected:
        raise HTTPException(status_code=503, detail="Banco de dados temporariamente indisponível.")

    # Proteção contra exaustão de disco e fila sobrecarregada
    ensure_sufficient_disk_space(settings.storage_dir, settings.min_free_disk_bytes)
    pending_count = await asyncio.to_thread(repo.count_pending_submissions)
    if pending_count >= settings.max_queue_pending:
        raise HTTPException(
            status_code=429,
            detail="Fila de processamento cheia no momento. Tente novamente em alguns instantes.",
            headers={"Retry-After": "30"},
        )

    normalized_emotion = normalize_emotion(selected_emotion)
    if normalized_emotion not in EMOCOES_VALIDAS:
        raise HTTPException(
            status_code=400,
            detail=f"Emoção inválida. Valores aceitos: {', '.join(EMOCOES_VALIDAS)}.",
        )

    cleaned_email = email.strip().lower()
    if "@" not in cleaned_email or "." not in cleaned_email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="E-mail inválido.")

    if not consent_signed:
        raise HTTPException(
            status_code=400,
            detail="O consentimento do participante (consent_signed=true) é obrigatório.",
        )

    age_group = participant_age_group.strip().lower()
    if age_group not in AGE_GROUPS_VALIDOS:
        raise HTTPException(
            status_code=400,
            detail=f"Faixa etária inválida. Valores aceitos: {', '.join(AGE_GROUPS_VALIDOS)}.",
        )

    original_filename = Path(video.filename or "upload.webm").name
    ext = os.path.splitext(original_filename)[1].lower()
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Formato de vídeo não suportado. Extensões aceitas: {', '.join(ALLOWED_VIDEO_EXTENSIONS)}.",
        )

    session_id = f"sub_{uuid.uuid4().hex[:12]}"
    access_key = secrets.token_urlsafe(24)
    anon_participant_code = generate_participant_code(cleaned_email, participant_code)
    parsed_target_usage = _parse_target_usage(target_usage)

    queue_video_path = settings.queue_dir / f"{session_id}{ext}"
    uploaded_size = await save_upload_with_limit(
        upload=video,
        destination=queue_video_path,
        max_bytes=settings.max_upload_bytes,
        extension=ext,
    )

    client_ip = extract_client_ip(request)
    request_base_url = _resolve_request_base_url(request)
    now = datetime.now(timezone.utc)

    documento_mongo = {
        "session_id": session_id,
        "access_key": access_key,
        "user_email": cleaned_email,
        "participant_code": anon_participant_code,
        "participant_age_group": age_group,
        "target_usage": parsed_target_usage,
        "status_processamento": "na_fila",
        "status_avaliacao": "aguardando_processamento",
        "consent_signed": consent_signed,
        "consent_version": consent_version,
        "consent_timestamp": now.isoformat(),
        "ip_address_hash": hash_ip(client_ip),
        "user_agent": request.headers.get("user-agent", "unknown")[:256],
        "selected_emotion": normalized_emotion,
        "video_arquivo_original": original_filename[:128],
        "video_upload_size_bytes": uploaded_size,
        "queue_video_path": str(queue_video_path),
        "request_base_url": request_base_url,
        "processing_params": {
            "skip_frames": skip_frames,
            "amostras_por_nivel": amostras_por_nivel,
            "tamanho_imagem": tamanho_imagem,
        },
        "criado_em": now,
    }
    await asyncio.to_thread(repo.create_submission, documento_mongo)

    worker.enqueue(
        VideoJobPayload(
            queue_video_path=str(queue_video_path),
            session_id=session_id,
            access_key=access_key,
            selected_emotion=normalized_emotion,
            email=cleaned_email,
            participant_code=anon_participant_code,
            participant_age_group=age_group,
            consent_signed=consent_signed,
            target_usage=parsed_target_usage,
            fallback_base_url=request_base_url,
            skip_frames=skip_frames,
            amostras_por_nivel=amostras_por_nivel,
            tamanho_imagem=tamanho_imagem,
        )
    )

    logger.info("Envio %s aceito na fila (%s | %s).", session_id, anon_participant_code, normalized_emotion)

    return JSONResponse(
        status_code=202,
        content=VideoSubmissionResponse(
            status="recebido",
            email=cleaned_email,
            session_id=session_id,
            access_key=access_key,
            participant_code=anon_participant_code,
            status_url=f"/api/v1/jobs/{session_id}",
        ).model_dump(),
    )


@router.get(
    "/api/v1/jobs/{session_id}",
    response_model=JobStatusResponse,
    dependencies=[Depends(verify_api_key)],
    tags=["Ingestão de Vídeos"],
)
async def consultar_status_job(session_id: str, request: Request):
    repo: MediaRepository = request.app.state.repository
    doc = await asyncio.to_thread(repo.get_submission_by_session, session_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Sessão de processamento não encontrada.")

    # Vídeos brutos permanecem privados no disco (não expostos em URL pública)
    return JobStatusResponse(
        session_id=str(doc["session_id"]),
        participant_code=str(doc.get("participant_code") or "VOL-LEGACY"),
        selected_emotion=str(doc.get("selected_emotion", "")),
        status_processamento=str(doc.get("status_processamento", "desconhecido")),
        status_avaliacao=str(doc.get("status_avaliacao", "pendente")),
        total_faces_salvas=int(doc.get("total_faces_salvas") or 0),
        motivo_rejeicao=doc.get("motivo_rejeicao"),
        erro_detalhe=doc.get("erro_detalhe"),
        video_url=None,
        video_file_hash=doc.get("video_file_hash"),
        video_fps=doc.get("video_fps"),
        tempo_primeira_deteccao=doc.get("tempo_primeira_deteccao"),
        criado_em=doc.get("criado_em"),
        processado_em=doc.get("processado_em"),
    )


@router.get(
    "/api/v1/captures",
    response_model=CaptureListResponse,
    dependencies=[Depends(verify_api_key)],
    tags=["Curadoria e Integração (Contrato Seção 9)"],
)
async def listar_capturas(
    request: Request,
    emotion: Optional[str] = Query(default=None),
    level: Optional[str] = Query(default=None, description="nivel1 | nivel2 | nivel3 | nivel4"),
    intensity: Optional[str] = Query(default=None, description="apice | moderada | sutil | minima"),
    review_status: Optional[str] = Query(default=None),
    approved_only: bool = Query(default=False),
    include_inactive: bool = Query(default=False),
    session_id: Optional[str] = Query(default=None),
    access_key: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    repo: MediaRepository = request.app.state.repository
    storage = request.app.state.storage
    fallback_base = _resolve_request_base_url(request)

    if emotion and normalize_emotion(emotion) not in EMOCOES_VALIDAS:
        raise HTTPException(status_code=400, detail="Filtro de emoção inválido.")
    if level and level.strip().lower() not in NIVEIS_DIFICULDADE_VALIDOS:
        raise HTTPException(status_code=400, detail="Filtro de nível inválido (use nivel1..nivel4).")

    total, docs = await asyncio.to_thread(
        repo.list_captures,
        emotion=emotion,
        level=level,
        intensity_label=intensity,
        review_status=review_status,
        approved_only=approved_only,
        include_inactive=include_inactive,
        session_id=session_id,
        access_key=access_key,
        limit=limit,
        offset=offset,
    )

    url_builder = lambda key: storage.build_public_url(key, fallback_base_url=fallback_base)
    items = [
        CaptureContractItem(**repo.serialize_capture_to_contract(doc, url_builder))
        for doc in docs
    ]

    return CaptureListResponse(
        contractVersion=CONTRACT_VERSION,
        total=total,
        limit=limit,
        offset=offset,
        items=items,
    )


@router.get(
    "/api/v1/media/expressions",
    response_model=ExpressionPackResponse,
    dependencies=[Depends(verify_api_key)],
    tags=["Manifesto de Expressões (Contrato Seção 4.2)"],
)
async def exportar_pacote_expressoes(request: Request):
    """Exporta todas as imagens aprovadas no formato exato da Seção 4.2 do CONTRATO_API_DADOS.md."""
    repo: MediaRepository = request.app.state.repository
    storage = request.app.state.storage
    fallback_base = _resolve_request_base_url(request)

    pack_version = await asyncio.to_thread(repo.get_pack_version)
    docs = await asyncio.to_thread(repo.get_approved_expressions)

    url_builder = lambda key: storage.build_public_url(key, fallback_base_url=fallback_base)
    items = [
        ExpressionPackItem(**repo.serialize_capture_to_expression_item(doc, url_builder))
        for doc in docs
    ]
    total_size = sum(item.sizeBytes for item in items)

    return ExpressionPackResponse(
        packVersion=pack_version,
        generatedAt=datetime.now(timezone.utc),
        totalFiles=len(items),
        totalSizeBytes=total_size,
        items=items,
    )


@router.patch(
    "/api/v1/captures/{capture_id}/review",
    response_model=CaptureContractItem,
    dependencies=[Depends(verify_api_key)],
    tags=["Curadoria e Integração (Contrato Seção 9)"],
)
async def atualizar_curadoria_captura(
    capture_id: str,
    payload: ReviewUpdateRequest,
    request: Request,
):
    repo: MediaRepository = request.app.state.repository
    storage = request.app.state.storage
    webhook = request.app.state.webhook

    if payload.validated_emotion and normalize_emotion(payload.validated_emotion) not in EMOCOES_VALIDAS:
        raise HTTPException(status_code=400, detail="Emoção validada inválida.")

    updated = await asyncio.to_thread(
        repo.update_capture_review,
        capture_id,
        reviewer_role=payload.reviewer_role,
        approved=payload.approved,
        note=payload.note,
        rating=payload.rating,
        reviewer_name=payload.reviewer_name,
        validated_emotion=payload.validated_emotion,
        validated_level=payload.validated_level,
        target_usage=payload.target_usage,
        active=payload.active,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Captura facial não encontrada.")

    fallback_base = _resolve_request_base_url(request)
    url_builder = lambda key: storage.build_public_url(key, fallback_base_url=fallback_base)
    serialized = repo.serialize_capture_to_contract(updated, url_builder)

    await webhook.notify(
        "CAPTURE_REVIEWED",
        {
            "captureId": serialized["captureId"],
            "reviewStatus": serialized["reviewStatus"],
            "approvedForApp": serialized["approvedForApp"],
            "emotionLabel": serialized["emotionLabel"],
            "difficultyLevel": serialized["difficultyLevel"],
            "version": serialized["version"],
        },
    )

    return CaptureContractItem(**serialized)
