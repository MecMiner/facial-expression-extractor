"""Worker assíncrono resiliente com semáforo, threadpool e retomada de fila no startup."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import cv2

from app.core.config import Settings
from app.core.constants import MAPA_EMOCOES_FACS
from app.db.repository import MediaRepository
from app.services.mailer import EmailService
from app.services.storage import MediaStorage
from app.services.vision_pipeline import VisionPipeline
from app.services.webhook import NodeWebhookService

logger = logging.getLogger("GrimCoachMediaAPI.worker")


@dataclass(frozen=True)
class VideoJobPayload:
    queue_video_path: str
    session_id: str
    access_key: str
    selected_emotion: str
    email: str
    participant_code: str
    participant_age_group: str
    consent_signed: bool
    target_usage: list[str]
    fallback_base_url: str
    skip_frames: int = 2
    amostras_por_nivel: int = 2
    tamanho_imagem: int = 512


class VideoProcessingWorker:
    """Processa vídeos da fila em segundo plano sem bloquear o event loop do FastAPI."""

    def __init__(
        self,
        settings: Settings,
        repository: MediaRepository,
        storage: MediaStorage,
        vision: VisionPipeline,
        mailer: EmailService,
        webhook: NodeWebhookService,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.storage = storage
        self.vision = vision
        self.mailer = mailer
        self.webhook = webhook
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_jobs)
        self._active_tasks: set[asyncio.Task[Any]] = set()

    def enqueue(self, job: VideoJobPayload) -> asyncio.Task[Any]:
        """Agenda o processamento no event loop mantendo referência segura da task."""
        task = asyncio.create_task(self.process_job(job), name=f"job-{job.session_id}")
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return task

    def _run_heavy_pipeline_sync(self, job: VideoJobPayload) -> dict[str, Any]:
        """Executa extração de frames, Py-Feat, seleção qualificada, recorte e WebP em thread dedicada."""
        queue_path = Path(job.queue_video_path)
        if not queue_path.exists():
            raise FileNotFoundError(f"Arquivo de vídeo na fila não encontrado: {queue_path}")

        batch = self.vision.extract_frames(str(queue_path), skip_frames=job.skip_frames)
        temp_dir = batch.temp_dir

        try:
            if not batch.file_paths:
                raise ValueError("Não foi possível decodificar nenhum quadro do vídeo.")

            res_bruto = self.vision.detect_images(batch.file_paths)
            df_timeline = self.vision.analyze_predictions(res_bruto, batch.frame_map)

            df_validado, selections = self.vision.select_best_samples(
                df_timeline=df_timeline,
                selected_emotion=job.selected_emotion,
                amostras_por_nivel=job.amostras_por_nivel,
            )

            if df_validado.empty or not selections:
                motivo = (
                    f"Expressão não validada como '{job.selected_emotion}'."
                    if df_validado.empty
                    else f"Expressão '{job.selected_emotion}' detectada apenas em nível basal (sem intensidade suficiente para gerar recortes)."
                )
                return {
                    "outcome": "rejected",
                    "reason": motivo,
                    "fps": batch.fps,
                }

            primeiro_gatilho = df_validado.iloc[0]
            tempo_primeira_deteccao = {
                "frame": int(primeiro_gatilho["frame"]),
                "segundo": float(primeiro_gatilho["timestamp_segundos"]),
                "nivel_inicial": str(primeiro_gatilho["classificacao"]),
                "forca_inicial": float(primeiro_gatilho["forca_final"]),
            }

            # Move vídeo aprovado para storage definitivo
            ext = queue_path.suffix.lower() or ".webm"
            stored_video = self.storage.save_video(queue_path, job.session_id, ext)
            video_url = self.storage.build_public_url(
                stored_video.storage_key, fallback_base_url=job.fallback_base_url
            )

            now = datetime.now(timezone.utc)
            documentos_faces: list[dict[str, Any]] = []

            for item in selections:
                row = item["row"]
                intensity_label = item["intensity_label"]
                difficulty_level = item["difficulty_level"]
                contract_intensity = item["contract_intensity"]

                frame_path = row.get("frame_path")
                if not frame_path or not os.path.exists(frame_path):
                    continue

                frame_bgr = cv2.imread(frame_path)
                if frame_bgr is None:
                    continue

                rosto = self.vision.crop_and_standardize_face(
                    frame_bgr=frame_bgr,
                    bbox=row["bbox"],
                    target_size=job.tamanho_imagem,
                )

                capture_id = f"face_{uuid.uuid4().hex[:10]}"
                stored_face = self.storage.save_face_image(rosto, capture_id)
                face_url = self.storage.build_public_url(
                    stored_face.storage_key, fallback_base_url=job.fallback_base_url
                )
                thumb_url = self.storage.build_public_url(
                    stored_face.thumbnail_storage_key, fallback_base_url=job.fallback_base_url
                )

                head_pose = None
                if row.get("yaw") is not None or row.get("pitch") is not None or row.get("roll") is not None:
                    head_pose = {
                        "pitch": round(float(row["pitch"]), 2) if row.get("pitch") is not None else None,
                        "yaw": round(float(row["yaw"]), 2) if row.get("yaw") is not None else None,
                        "roll": round(float(row["roll"]), 2) if row.get("roll") is not None else None,
                    }

                dominant_pt = str(row["emocao_predita"])
                dominant_en = MAPA_EMOCOES_FACS.get(dominant_pt, "neutral")

                # Documento unificado: preserva campos legados PT-BR + campos canônicos do CONTRATO_API_DADOS.md
                documentos_faces.append(
                    {
                        # Identificadores
                        "id_face": capture_id,
                        "captureId": capture_id,
                        "session_id": job.session_id,
                        "access_key": job.access_key,
                        "mediaType": "image",

                        # Mídia e integridade (Seções 4.2 e 9)
                        "storageKey": stored_face.storage_key,
                        "thumbnailStorageKey": stored_face.thumbnail_storage_key,
                        "url": face_url,
                        "thumbnailUrl": thumb_url,
                        "caminho_local": stored_face.local_path,
                        "thumbnail_local_path": stored_face.thumbnail_local_path,
                        "mimeType": stored_face.mime_type,
                        "sha256": stored_face.sha256,
                        "sizeBytes": stored_face.size_bytes,
                        "thumbnailSha256": stored_face.thumbnail_sha256,
                        "thumbnailSizeBytes": stored_face.thumbnail_size_bytes,
                        "version": 1,

                        # Classificação clínica e compatibilidade
                        "emocao_final": job.selected_emotion,
                        "emotionLabel": job.selected_emotion,
                        "nivel_final": intensity_label,
                        "difficultyLevel": difficulty_level,
                        "intensity": contract_intensity,

                        # Participante (LGPD anonimizado) e uso
                        "consentSigned": job.consent_signed,
                        "participantCode": job.participant_code,
                        "participantAgeGroup": job.participant_age_group,
                        "targetUsage": list(job.target_usage),

                        # Curadoria e publicação
                        "reviewStatus": "pending",
                        "aprovado_para_app": False,
                        "desativada": False,
                        "avaliacao_voluntario": {
                            "realizada": False,
                            "aprovado": True,
                            "nota": 5,
                            "observacao": "",
                            "avaliado_em": None,
                        },
                        "avaliacao_especialista": {
                            "realizada": False,
                            "aprovado": None,
                            "emocao_validada": None,
                            "nivel_validado": None,
                            "intensidade_validada": None,
                            "avaliador": None,
                            "observacao": "",
                            "avaliado_em": None,
                        },

                        # Validação FACS / IA (Seção 9 + legado metadados_ia)
                        "facsValidation": {
                            "engine": "py-feat",
                            "validatedByMediaPipe": False,
                            "validatedByPyFeat": True,
                            "dominantEmotion": dominant_en,
                            "dominantEmotionPt": dominant_pt,
                            "confidence": float(row["confianca_emocao"]),
                            "intensityScore": float(row["forca_final"]),
                            "auPeak": str(row["au_pico"]),
                            "deltaAuPeak": float(row["delta_au_pico"]),
                            "sharpnessScore": float(row.get("sharpness", 0.0)),
                            "headPose": head_pose,
                            "frame": int(row["frame"]),
                            "secondInVideo": float(row["timestamp_segundos"]),
                        },
                        "metadados_ia": {
                            "emocao_predita": dominant_pt,
                            "confianca_emocao": float(row["confianca_emocao"]),
                            "forca": float(row["forca_final"]),
                            "au_pico": str(row["au_pico"]),
                            "delta_au_pico": float(row["delta_au_pico"]),
                            "sharpness": float(row.get("sharpness", 0.0)),
                            "frame": int(row["frame"]),
                            "segundo_no_video": float(row["timestamp_segundos"]),
                        },
                        "criado_em": now,
                        "updatedAt": now,
                    }
                )

            if not documentos_faces:
                return {
                    "outcome": "rejected",
                    "reason": "Nenhum recorte facial válido pôde ser salvo a partir dos frames selecionados.",
                    "fps": batch.fps,
                }

            return {
                "outcome": "completed",
                "fps": batch.fps,
                "stored_video": stored_video,
                "video_url": video_url,
                "tempo_primeira_deteccao": tempo_primeira_deteccao,
                "documentos_faces": documentos_faces,
            }
        finally:
            if temp_dir and os.path.exists(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)

    async def process_job(self, job: VideoJobPayload) -> None:
        async with self._semaphore:
            logger.info("[WORKER] Iniciando job %s (emoção=%s)...", job.session_id, job.selected_emotion)
            try:
                await asyncio.to_thread(self.repository.mark_processing, job.session_id)
                result = await asyncio.to_thread(self._run_heavy_pipeline_sync, job)

                if result["outcome"] == "rejected":
                    reason = result["reason"]
                    logger.warning("[WORKER] %s rejeitado: %s", job.session_id, reason)
                    await asyncio.to_thread(self.repository.mark_rejected, job.session_id, reason)
                    await self.mailer.send_rejection_email(job.email, job.selected_emotion, reason)
                    await self.webhook.notify(
                        "VIDEO_REJECTED",
                        {
                            "sessionId": job.session_id,
                            "participantCode": job.participant_code,
                            "emotionLabel": job.selected_emotion,
                            "reason": reason,
                        },
                    )
                    return

                documentos_faces = result["documentos_faces"]
                stored_video = result["stored_video"]

                await asyncio.to_thread(self.repository.insert_face_samples, documentos_faces)
                await asyncio.to_thread(
                    self.repository.mark_completed,
                    job.session_id,
                    {
                        "video_file_hash": stored_video.sha256,
                        "video_size_bytes": stored_video.size_bytes,
                        "video_mime_type": stored_video.mime_type,
                        "video_storage_key": stored_video.storage_key,
                        "video_url": result["video_url"],
                        "video_local_path": stored_video.local_path,
                        "video_fps": float(result["fps"]),
                        "tempo_primeira_deteccao": result["tempo_primeira_deteccao"],
                        "total_faces_salvas": len(documentos_faces),
                    },
                )

                await self.mailer.send_approval_email(
                    job.email, job.selected_emotion, len(documentos_faces), job.access_key
                )
                await self.webhook.notify(
                    "VIDEO_PROCESSED",
                    {
                        "sessionId": job.session_id,
                        "participantCode": job.participant_code,
                        "emotionLabel": job.selected_emotion,
                        "totalFaces": len(documentos_faces),
                        "captureIds": [doc["captureId"] for doc in documentos_faces],
                        "videoStorageKey": stored_video.storage_key,
                        "videoSha256": stored_video.sha256,
                    },
                )
                logger.info(
                    "[WORKER] Job %s concluído (%d faces salvas em %s).",
                    job.session_id,
                    len(documentos_faces),
                    self.settings.image_format.upper(),
                )

            except Exception as exc:
                logger.error("[WORKER ERRO] Falha crítica no job %s: %s", job.session_id, exc)
                logger.debug(traceback.format_exc())
                safe_error = (
                    "Falha técnica durante a análise facial do vídeo. Tente enviar novamente."
                )
                try:
                    await asyncio.to_thread(self.repository.mark_error, job.session_id, safe_error)
                except Exception as db_exc:
                    logger.error("[WORKER ERRO] Falha ao registrar erro no MongoDB: %s", db_exc)
                await self.mailer.send_error_email(job.email, job.selected_emotion)
            finally:
                if os.path.exists(job.queue_video_path):
                    try:
                        os.remove(job.queue_video_path)
                    except OSError:
                        pass

    async def recover_pending_jobs(self) -> int:
        """Retoma jobs que ficaram em 'na_fila' ou 'processando' após queda/reinício do worker."""
        if not self.settings.recover_queue_on_startup or not self.repository.connected:
            return 0

        pending = await asyncio.to_thread(self.repository.find_pending_submissions)
        requeued = 0

        for doc in pending:
            session_id = str(doc.get("session_id", ""))
            queue_path = doc.get("queue_video_path")

            if not queue_path or not os.path.exists(queue_path):
                # Tenta localizar pelo padrão de nome na pasta de fila
                matches = list(self.settings.queue_dir.glob(f"{session_id}.*"))
                queue_path = str(matches[0]) if matches else None

            if not queue_path or not os.path.exists(queue_path):
                await asyncio.to_thread(
                    self.repository.mark_error,
                    session_id,
                    "Arquivo de vídeo na fila não encontrado durante retomada após reinício.",
                )
                continue

            params = doc.get("processing_params") or {}
            job = VideoJobPayload(
                queue_video_path=queue_path,
                session_id=session_id,
                access_key=str(doc.get("access_key", "")),
                selected_emotion=str(doc.get("selected_emotion", "alegria")),
                email=str(doc.get("user_email", "")),
                participant_code=str(doc.get("participant_code", "VOL-RECOVERED")),
                participant_age_group=str(doc.get("participant_age_group", "unknown")),
                consent_signed=bool(doc.get("consent_signed", True)),
                target_usage=list(doc.get("target_usage") or ["game_phases"]),
                fallback_base_url=str(doc.get("request_base_url", "")),
                skip_frames=int(params.get("skip_frames", 2)),
                amostras_por_nivel=int(params.get("amostras_por_nivel", 2)),
                tamanho_imagem=int(params.get("tamanho_imagem", 512)),
            )
            self.enqueue(job)
            requeued += 1

        if requeued:
            logger.info("[WORKER] %d job(s) pendente(s) retomado(s) automaticamente na inicialização.", requeued)
        return requeued
