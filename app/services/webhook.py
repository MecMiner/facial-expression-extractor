"""Notificador Webhook assíncrono opcional para a API Principal (Node - grimcoach-api)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from app.core.config import Settings

logger = logging.getLogger("GrimCoachMediaAPI.webhook")


class NodeWebhookService:
    """Envia notificações push para o servidor Node quando NODE_WEBHOOK_URL estiver definida."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.node_webhook_url)

    async def notify(self, event_type: str, payload: dict[str, Any]) -> bool:
        if not self.enabled:
            return False

        headers = {"Content-Type": "application/json"}
        if self.settings.node_webhook_secret:
            headers["X-Webhook-Secret"] = self.settings.node_webhook_secret

        body = {
            "event": event_type,
            "occurredAt": datetime.now(timezone.utc).isoformat(),
            "data": payload,
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    self.settings.node_webhook_url,
                    json=body,
                    headers=headers,
                )
            if resp.status_code >= 400:
                logger.warning(
                    "[WEBHOOK] Servidor Node retornou HTTP %s para %s: %s",
                    resp.status_code,
                    event_type,
                    resp.text[:200],
                )
                return False
            logger.info("[WEBHOOK] Evento '%s' entregue com sucesso ao servidor Node.", event_type)
            return True
        except Exception as exc:
            logger.warning("[WEBHOOK] Falha ao notificar servidor Node (%s): %s", event_type, exc)
            return False
