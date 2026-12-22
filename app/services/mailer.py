"""Serviço assíncrono de envio de e-mails SMTP (Google App Password via .env) com escape HTML."""

from __future__ import annotations

import asyncio
import html
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import quote

from app.core.config import Settings

logger = logging.getLogger("GrimCoachMediaAPI.mailer")


class EmailService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _send_sync(self, destinatario: str, assunto: str, corpo_html: str) -> bool:
        if not self.settings.smtp_user or not self.settings.smtp_password:
            logger.warning(
                "[EMAIL SIMULADO] Configure SMTP_USER e SMTP_PASSWORD no .env | Para: %s | Assunto: %s",
                destinatario,
                assunto,
            )
            return False

        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = assunto
            msg["From"] = f"{self.settings.smtp_from_name} <{self.settings.smtp_user}>"
            msg["To"] = destinatario
            msg.attach(MIMEText(corpo_html, "html"))

            with smtplib.SMTP(self.settings.smtp_server, self.settings.smtp_port, timeout=15) as server:
                server.starttls()
                server.login(self.settings.smtp_user, self.settings.smtp_password)
                server.sendmail(self.settings.smtp_user, destinatario, msg.as_string())

            logger.info("[EMAIL] Notificação enviada para: %s", destinatario)
            return True
        except Exception as exc:
            logger.error("[EMAIL] Erro ao enviar para %s: %s", destinatario, exc)
            return False

    async def send_html(self, destinatario: str, assunto: str, corpo_html: str) -> bool:
        return await asyncio.to_thread(self._send_sync, destinatario, assunto, corpo_html)

    async def send_approval_email(
        self, destinatario: str, emotion: str, total_faces: int, access_key: str
    ) -> bool:
        safe_emotion = html.escape(emotion.upper())
        safe_key = html.escape(access_key)
        link = html.escape(f"{self.settings.frontend_curation_url}?chave={quote(access_key, safe='')}")
        body = f"""
        <html>
            <body style="font-family: Arial, sans-serif; line-height: 1.6; color: #333;">
                <div style="max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #eaeaea; border-radius: 8px;">
                    <h2 style="color: #2563eb;">Sua expressão foi processada com sucesso!</h2>
                    <p>O seu vídeo de <strong>{safe_emotion}</strong> gerou <strong>{int(total_faces)}</strong> recortes faciais catalogados.</p>
                    <p>Acesse o painel para conferir suas fotos e validar cada imagem:</p>
                    <div style="text-align: center; margin: 30px 0;">
                        <a href="{link}" style="background-color: #2563eb; color: #ffffff; padding: 12px 24px; text-decoration: none; border-radius: 5px; font-weight: bold;">
                            Avaliar Minhas Fotos
                        </a>
                    </div>
                    <p style="font-size: 13px; color: #666;">Chave única de acesso: <code>{safe_key}</code></p>
                </div>
            </body>
        </html>
        """
        return await self.send_html(
            destinatario, f"GrimCoach - Avalie suas imagens ({emotion.capitalize()})", body
        )

    async def send_rejection_email(self, destinatario: str, emotion: str, reason: str) -> bool:
        safe_emotion = html.escape(emotion.upper())
        safe_reason = html.escape(reason)
        body = f"""
        <html>
            <body style="font-family: Arial, sans-serif; color: #333; line-height: 1.6;">
                <div style="max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #eaeaea; border-radius: 8px;">
                    <h3 style="color: #dc2626;">Expressão não identificada</h3>
                    <p>Olá! Obrigado pela sua contribuição com o <strong>GrimCoach</strong>.</p>
                    <p>O algoritmo analisou o vídeo enviado, mas não conseguiu confirmar a expressão de <strong>{safe_emotion}</strong> com precisão suficiente.</p>
                    <p style="font-size: 13px; color: #666;">Detalhe técnico: {safe_reason}</p>
                    <p><strong>Dicas para tentar novamente:</strong></p>
                    <ul>
                        <li>Grave em um local bem iluminado e olhando de frente para a câmera.</li>
                        <li>Evite movimentos bruscos ou cobrir parte do rosto.</li>
                        <li>Inicie com a face relaxada (neutra) por 1 segundo e execute a expressão de forma nítida.</li>
                    </ul>
                    <p>Você pode acessar a plataforma e tentar novamente a qualquer instante!</p>
                </div>
            </body>
        </html>
        """
        return await self.send_html(
            destinatario, "GrimCoach - Resultado da Validação do Vídeo", body
        )

    async def send_error_email(self, destinatario: str, emotion: str) -> bool:
        safe_emotion = html.escape(emotion.upper())
        body = f"""
        <html>
            <body style="font-family: Arial, sans-serif; color: #333; line-height: 1.6;">
                <div style="max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #eaeaea; border-radius: 8px;">
                    <h3 style="color: #dc2626;">Falha no processamento</h3>
                    <p>Olá! Tivemos uma falha técnica temporária ao analisar o vídeo enviado para <strong>{safe_emotion}</strong>.</p>
                    <p>Por favor, tente enviar novamente através da plataforma.</p>
                </div>
            </body>
        </html>
        """
        return await self.send_html(
            destinatario, "GrimCoach - Problema no processamento do vídeo", body
        )
