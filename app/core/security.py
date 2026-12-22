"""Utilitários de segurança: fail-closed X-API-Key, IP real, magic bytes de vídeo e proteção de disco."""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import shutil
from pathlib import Path
from typing import Optional

from fastapi import Header, HTTPException, Request, UploadFile

from app.core.config import Settings, get_settings

logger = logging.getLogger("GrimCoachMediaAPI.security")


def extract_client_ip(request: Request) -> str:
    """Extrai o IP real do cliente priorizando headers do Cloudflare Tunnel."""
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip and cf_ip.strip():
        return cf_ip.strip()

    xff = request.headers.get("x-forwarded-for")
    if xff and xff.strip():
        return xff.split(",")[0].strip()

    return request.client.host if request.client else "unknown"


def verify_api_key(
    request: Request,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> None:
    """Valida header X-API-Key (fail-closed em produção + bloqueio anti-força bruta)."""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    client_ip = extract_client_ip(request)

    if rate_limiter is not None:
        banned, retry_after = rate_limiter.is_banned(client_ip)
        if banned:
            raise HTTPException(
                status_code=429,
                detail="Muitas tentativas inválidas de autenticação. Tente novamente mais tarde.",
                headers={"Retry-After": str(retry_after)},
            )

    if not settings.api_key:
        if settings.is_production:
            logger.critical("API_KEY não configurada em produção — bloqueando requisição (fail-closed).")
            raise HTTPException(
                status_code=503,
                detail="Serviço indisponível por configuração de segurança pendente.",
            )
        return

    if not x_api_key or not secrets.compare_digest(x_api_key, settings.api_key):
        if rate_limiter is not None:
            just_banned, retry_after = rate_limiter.record_auth_failure(client_ip)
            if just_banned:
                logger.warning("[SECURITY] IP %s bloqueado temporariamente por força bruta em X-API-Key.", client_ip)
                raise HTTPException(
                    status_code=429,
                    detail="Muitas tentativas inválidas de autenticação. Tente novamente mais tarde.",
                    headers={"Retry-After": str(retry_after)},
                )
        raise HTTPException(
            status_code=401,
            detail="Credencial inválida ou ausente no header X-API-Key.",
        )

    if rate_limiter is not None:
        rate_limiter.reset_auth_failures(client_ip)


def hash_ip(client_ip: str) -> str:
    return hashlib.sha256((client_ip or "unknown").encode("utf-8")).hexdigest()


def generate_participant_code(email: str, explicit_code: Optional[str] = None) -> str:
    """Gera código anônimo estável (VOL-XXXXXXXX) para o voluntário sem expor e-mail."""
    if explicit_code and explicit_code.strip():
        cleaned = "".join(
            ch for ch in explicit_code.strip().upper() if ch.isalnum() or ch in {"-", "_"}
        )
        if cleaned:
            return cleaned[:32]

    digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:8].upper()
    return f"VOL-{digest}"


def ensure_sufficient_disk_space(storage_dir: Path, min_free_bytes: int) -> None:
    """Impede exaustão do disco da máquina local caso o espaço livre caia abaixo do limite."""
    storage_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(storage_dir)
    if usage.free < min_free_bytes:
        logger.error(
            "[SECURITY] Espaço em disco baixo (%d MB livres; mínimo exigido: %d MB). Upload recusado.",
            usage.free // (1024 * 1024),
            min_free_bytes // (1024 * 1024),
        )
        raise HTTPException(
            status_code=507,
            detail="Armazenamento temporariamente sem espaço suficiente para novos vídeos.",
        )


def validate_video_magic_bytes(header: bytes, extension: str) -> bool:
    """Valida assinatura binária (magic bytes) para impedir arquivos falsos renomeados para .mp4/.webm."""
    if len(header) < 12:
        return False

    ext = extension.lower()
    if ext in {".webm", ".mkv"}:
        # EBML header: 1A 45 DF A3
        return header[:4] == b"\x1a\x45\xdf\xa3"

    if ext in {".mp4", ".mov"}:
        # ISO Base Media / QuickTime atoms no offset 4..8
        box_type = header[4:8]
        return box_type in {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"}

    if ext == ".avi":
        # RIFF....AVI
        return header[:4] == b"RIFF" and header[8:12] == b"AVI "

    return False


async def save_upload_with_limit(
    upload: UploadFile,
    destination: Path,
    max_bytes: int,
    extension: str,
    chunk_size: int = 64 * 1024,
) -> int:
    """Salva o upload em streaming, validando tamanho máximo e magic bytes do container de vídeo."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    total_written = 0
    header_buf = bytearray()
    header_checked = False

    try:
        with destination.open("wb") as out_file:
            while True:
                chunk = await upload.read(chunk_size)
                if not chunk:
                    break

                if not header_checked:
                    header_buf.extend(chunk[: max(0, 16 - len(header_buf))])
                    if len(header_buf) >= 12:
                        header_checked = True
                        if not validate_video_magic_bytes(bytes(header_buf), extension):
                            raise HTTPException(
                                status_code=400,
                                detail="Conteúdo binário inválido: o arquivo não corresponde a um vídeo válido.",
                            )

                total_written += len(chunk)
                if total_written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Arquivo excede o limite máximo permitido de {max_bytes // (1024 * 1024)} MB.",
                    )
                out_file.write(chunk)
    except HTTPException:
        if destination.exists():
            os.remove(destination)
        raise
    except Exception:
        if destination.exists():
            os.remove(destination)
        raise
    finally:
        await upload.close()

    if total_written == 0 or (not header_checked and not validate_video_magic_bytes(bytes(header_buf), extension)):
        if destination.exists():
            os.remove(destination)
        raise HTTPException(
            status_code=400,
            detail="Arquivo de vídeo vazio ou com cabeçalho inválido.",
        )

    return total_written
