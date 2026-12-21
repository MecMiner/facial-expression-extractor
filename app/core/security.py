"""Utilitários de segurança: API Key opcional, anonimização LGPD e validação de upload."""

from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path
from typing import Optional

from fastapi import Header, HTTPException, Request, UploadFile

from app.core.config import get_settings


def verify_api_key(
    request: Request,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> None:
    """Valida header X-API-Key quando API_KEY estiver configurada no .env."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    if not settings.api_key:
        return

    if not x_api_key or not secrets.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(
            status_code=401,
            detail="Credencial inválida ou ausente no header X-API-Key.",
        )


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


async def save_upload_with_limit(
    upload: UploadFile,
    destination: Path,
    max_bytes: int,
    chunk_size: int = 64 * 1024,
) -> int:
    """Salva o upload em disco em streaming, bloqueando arquivos acima do limite."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    total_written = 0

    try:
        with destination.open("wb") as out_file:
            while True:
                chunk = await upload.read(chunk_size)
                if not chunk:
                    break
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

    if total_written == 0:
        if destination.exists():
            os.remove(destination)
        raise HTTPException(status_code=400, detail="Arquivo de vídeo vazio.")

    return total_written
