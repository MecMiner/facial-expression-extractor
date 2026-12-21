"""Repositório MongoDB (grimcoach) com índices automáticos e serialização aderente ao contrato."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.errors import PyMongoError

from app.core.config import Settings
from app.core.constants import (
    CONTRACT_VERSION,
    MAPA_EMOCOES_FACS,
    difficulty_to_intensity,
    intensity_to_contract_label,
    intensity_to_difficulty,
    normalize_emotion,
)

logger = logging.getLogger("GrimCoachMediaAPI.db")


class MediaRepository:
    """Camada de persistência MongoDB compartilhada com a API Principal (Node)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: Optional[MongoClient] = None
        self._db = None
        self.contribuicoes = None
        self.amostras = None
        self.pack_meta = None

    @property
    def connected(self) -> bool:
        return self._client is not None and self._db is not None

    def connect(self) -> None:
        """Conecta ao MongoDB, valida conectividade via ping e garante índices."""
        if self.connected:
            return

        client = MongoClient(
            self.settings.mongo_uri,
            serverSelectionTimeoutMS=self.settings.mongo_timeout_ms,
        )
        client.admin.command("ping")

        self._client = client
        self._db = client[self.settings.mongo_db_name]
        self.contribuicoes = self._db["contribuicoes_faciais"]
        self.amostras = self._db["amostras_faciais"]
        self.pack_meta = self._db["media_pack_metadata"]

        self._ensure_indexes()
        logger.info("Conectado ao MongoDB '%s' e índices verificados.", self.settings.mongo_db_name)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
        self._client = None
        self._db = None
        self.contribuicoes = None
        self.amostras = None
        self.pack_meta = None

    def ping(self) -> bool:
        if not self.connected or self._client is None:
            return False
        try:
            self._client.admin.command("ping")
            return True
        except PyMongoError:
            return False

    def _ensure_indexes(self) -> None:
        assert self.contribuicoes is not None
        assert self.amostras is not None
        assert self.pack_meta is not None

        self.contribuicoes.create_index([("session_id", ASCENDING)], unique=True)
        self.contribuicoes.create_index([("access_key", ASCENDING)])
        self.contribuicoes.create_index([("status_processamento", ASCENDING)])
        self.contribuicoes.create_index([("criado_em", DESCENDING)])

        self.amostras.create_index([("id_face", ASCENDING)], unique=True)
        self.amostras.create_index([("captureId", ASCENDING)], sparse=True)
        self.amostras.create_index([("session_id", ASCENDING)])
        self.amostras.create_index([("access_key", ASCENDING)])
        self.amostras.create_index(
            [
                ("aprovado_para_app", ASCENDING),
                ("desativada", ASCENDING),
                ("emocao_final", ASCENDING),
                ("difficultyLevel", ASCENDING),
            ]
        )
        self.amostras.create_index([("updatedAt", DESCENDING)])

        self.pack_meta.update_one(
            {"_id": "expressionImages"},
            {
                "$setOnInsert": {
                    "packVersion": 1,
                    "updatedAt": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )

    def _require_db(self) -> None:
        if not self.connected:
            raise RuntimeError("Conexão com o MongoDB indisponível.")

    # ==========================================
    # CONTRIBUIÇÕES (JOBS DE VÍDEO)
    # ==========================================
    def create_submission(self, document: dict[str, Any]) -> None:
        self._require_db()
        self.contribuicoes.insert_one(document)

    def get_submission_by_session(self, session_id: str) -> Optional[dict[str, Any]]:
        self._require_db()
        return self.contribuicoes.find_one({"session_id": session_id})

    def find_pending_submissions(self) -> list[dict[str, Any]]:
        self._require_db()
        return list(
            self.contribuicoes.find(
                {"status_processamento": {"$in": ["na_fila", "processando"]}}
            ).sort("criado_em", ASCENDING)
        )

    def count_pending_submissions(self) -> int:
        if not self.connected:
            return 0
        try:
            return int(
                self.contribuicoes.count_documents(
                    {"status_processamento": {"$in": ["na_fila", "processando"]}}
                )
            )
        except PyMongoError:
            return 0

    def mark_processing(self, session_id: str) -> None:
        self._require_db()
        self.contribuicoes.update_one(
            {"session_id": session_id},
            {
                "$set": {
                    "status_processamento": "processando",
                    "iniciado_em": datetime.now(timezone.utc),
                }
            },
        )

    def mark_rejected(self, session_id: str, motivo: str) -> None:
        self._require_db()
        self.contribuicoes.update_one(
            {"session_id": session_id},
            {
                "$set": {
                    "status_processamento": "rejeitado",
                    "status_avaliacao": "rejeitado_ia",
                    "motivo_rejeicao": motivo,
                    "processado_em": datetime.now(timezone.utc),
                }
            },
        )

    def mark_completed(self, session_id: str, fields: dict[str, Any]) -> None:
        self._require_db()
        payload = {
            **fields,
            "status_processamento": "concluido",
            "status_avaliacao": "pendente",
            "processado_em": datetime.now(timezone.utc),
        }
        self.contribuicoes.update_one({"session_id": session_id}, {"$set": payload})

    def mark_error(self, session_id: str, detail: str) -> None:
        self._require_db()
        self.contribuicoes.update_one(
            {"session_id": session_id},
            {
                "$set": {
                    "status_processamento": "erro",
                    "erro_detalhe": detail,
                    "processado_em": datetime.now(timezone.utc),
                }
            },
        )

    # ==========================================
    # AMOSTRAS FACIAIS (CAPTURES / EXPRESSIONS)
    # ==========================================
    def insert_face_samples(self, documents: list[dict[str, Any]]) -> int:
        self._require_db()
        if not documents:
            return 0
        res = self.amostras.insert_many(documents)
        return len(res.inserted_ids)

    def get_pack_version(self) -> int:
        self._require_db()
        doc = self.pack_meta.find_one({"_id": "expressionImages"})
        return int(doc.get("packVersion", 1)) if doc else 1

    def bump_pack_version(self) -> int:
        self._require_db()
        doc = self.pack_meta.find_one_and_update(
            {"_id": "expressionImages"},
            {
                "$inc": {"packVersion": 1},
                "$set": {"updatedAt": datetime.now(timezone.utc)},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(doc.get("packVersion", 1))

    def list_captures(
        self,
        *,
        emotion: Optional[str] = None,
        level: Optional[str] = None,
        intensity_label: Optional[str] = None,
        review_status: Optional[str] = None,
        approved_only: bool = False,
        include_inactive: bool = False,
        session_id: Optional[str] = None,
        access_key: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[int, list[dict[str, Any]]]:
        self._require_db()
        query: dict[str, Any] = {}

        if not include_inactive:
            query["desativada"] = {"$ne": True}
        if approved_only:
            query["aprovado_para_app"] = True
        if emotion:
            query["emocao_final"] = normalize_emotion(emotion)
        if level:
            clean_level = level.strip().lower()
            expected_intensity = difficulty_to_intensity(clean_level)
            query["$or"] = [
                {"difficultyLevel": clean_level},
                {"nivel_final": expected_intensity},
            ]
        if intensity_label:
            query["nivel_final"] = intensity_label.strip().lower()
        if review_status:
            query["reviewStatus"] = review_status.strip().lower()
        if session_id:
            query["session_id"] = session_id.strip()
        if access_key:
            query["access_key"] = access_key.strip()

        total = int(self.amostras.count_documents(query))
        cursor = (
            self.amostras.find(query)
            .sort("criado_em", DESCENDING)
            .skip(max(0, offset))
            .limit(max(1, min(200, limit)))
        )
        return total, list(cursor)

    def get_approved_expressions(self) -> list[dict[str, Any]]:
        self._require_db()
        query = {
            "aprovado_para_app": True,
            "desativada": {"$ne": True},
        }
        return list(self.amostras.find(query).sort("updatedAt", DESCENDING))

    def update_capture_review(
        self,
        capture_id: str,
        *,
        reviewer_role: str,
        approved: bool,
        note: Optional[str] = None,
        rating: Optional[int] = None,
        reviewer_name: Optional[str] = None,
        validated_emotion: Optional[str] = None,
        validated_level: Optional[str] = None,
        target_usage: Optional[list[str]] = None,
        active: Optional[bool] = None,
    ) -> Optional[dict[str, Any]]:
        self._require_db()
        existing = self.amostras.find_one(
            {"$or": [{"id_face": capture_id}, {"captureId": capture_id}]}
        )
        if not existing:
            return None

        now = datetime.now(timezone.utc)
        update_set: dict[str, Any] = {"updatedAt": now}
        should_bump_pack = False

        if reviewer_role == "volunteer":
            update_set["avaliacao_voluntario"] = {
                "realizada": True,
                "aprovado": approved,
                "nota": rating if rating is not None else 5,
                "observacao": note or "",
                "avaliado_em": now,
            }
            if not approved:
                update_set["reviewStatus"] = "rejected"
                update_set["aprovado_para_app"] = False
                update_set["desativada"] = True
                should_bump_pack = True
            elif existing.get("reviewStatus") != "approved":
                update_set["reviewStatus"] = "volunteer_approved"
        else:
            final_emotion = (
                normalize_emotion(validated_emotion)
                if validated_emotion
                else normalize_emotion(existing.get("emocao_final", "alegria"))
            )
            if validated_level:
                diff_level = intensity_to_difficulty(validated_level)
                int_label = difficulty_to_intensity(diff_level)
            else:
                int_label = existing.get("nivel_final", "moderada")
                diff_level = existing.get("difficultyLevel") or intensity_to_difficulty(int_label)

            contract_intensity = intensity_to_contract_label(int_label)

            update_set["avaliacao_especialista"] = {
                "realizada": True,
                "aprovado": approved,
                "emocao_validada": final_emotion,
                "nivel_validado": diff_level,
                "intensidade_validada": int_label,
                "avaliador": reviewer_name,
                "observacao": note or "",
                "avaliado_em": now,
            }
            update_set["emocao_final"] = final_emotion
            update_set["emotionLabel"] = final_emotion
            update_set["nivel_final"] = int_label
            update_set["difficultyLevel"] = diff_level
            update_set["intensity"] = contract_intensity
            update_set["reviewStatus"] = "approved" if approved else "rejected"
            update_set["aprovado_para_app"] = approved
            if not approved:
                update_set["desativada"] = True
            elif active is not None:
                update_set["desativada"] = not active
            else:
                update_set["desativada"] = False
            should_bump_pack = True

        if target_usage is not None:
            update_set["targetUsage"] = target_usage
        if active is not None:
            update_set["desativada"] = not active
            should_bump_pack = True

        updated = self.amostras.find_one_and_update(
            {"_id": existing["_id"]},
            {"$set": update_set, "$inc": {"version": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if should_bump_pack:
            self.bump_pack_version()
        return updated

    # ==========================================
    # SERIALIZAÇÃO PARA O CONTRATO (SEÇÕES 4.2 E 9)
    # ==========================================
    @staticmethod
    def serialize_capture_to_contract(
        doc: dict[str, Any],
        url_builder: Callable[[str], str],
    ) -> dict[str, Any]:
        """Converte documento MongoDB (novo ou legado) para o schema da Seção 9 do contrato."""
        capture_id = str(doc.get("captureId") or doc.get("id_face"))
        emotion_pt = normalize_emotion(doc.get("emotionLabel") or doc.get("emocao_final") or "alegria")
        intensity_label = str(doc.get("nivel_final") or "moderada").lower()
        if intensity_label not in {"apice", "moderada", "sutil", "minima"}:
            intensity_label = difficulty_to_intensity(intensity_label)
        difficulty_level = str(
            doc.get("difficultyLevel") or intensity_to_difficulty(intensity_label)
        ).lower()
        contract_intensity = str(
            doc.get("intensity") or intensity_to_contract_label(intensity_label)
        ).lower()

        storage_key = doc.get("storageKey")
        if not storage_key:
            url_legacy = str(doc.get("url", ""))
            storage_key = url_legacy.split("/static/", 1)[-1] if "/static/" in url_legacy else f"faces/{capture_id}.png"

        thumb_key = doc.get("thumbnailStorageKey")
        file_url = url_builder(storage_key) if storage_key else str(doc.get("url", ""))
        thumb_url = url_builder(thumb_key) if thumb_key else doc.get("thumbnailUrl")

        meta_ia = doc.get("metadados_ia") or {}
        facs_raw = doc.get("facsValidation") or {}

        dominant_pt = normalize_emotion(
            facs_raw.get("dominantEmotionPt") or meta_ia.get("emocao_predita") or emotion_pt
        )
        dominant_en = facs_raw.get("dominantEmotion") or MAPA_EMOCOES_FACS.get(dominant_pt, "neutral")

        created_at = doc.get("criado_em") or doc.get("createdAt") or datetime.now(timezone.utc)
        updated_at = doc.get("updatedAt") or created_at

        approved = bool(doc.get("aprovado_para_app", False))
        review_status = doc.get("reviewStatus")
        if not review_status:
            if approved:
                review_status = "approved"
            elif doc.get("desativada"):
                review_status = "rejected"
            elif (doc.get("avaliacao_voluntario") or {}).get("realizada"):
                review_status = "volunteer_approved"
            else:
                review_status = "pending"

        return {
            "captureId": capture_id,
            "sessionId": str(doc.get("session_id", "")),
            "mediaType": doc.get("mediaType", "image"),
            "emotionLabel": emotion_pt,
            "difficultyLevel": difficulty_level,
            "intensity": contract_intensity,
            "intensityLabel": intensity_label,
            "consentSigned": bool(doc.get("consentSigned", True)),
            "participantCode": str(doc.get("participantCode") or "VOL-LEGACY"),
            "participantAgeGroup": str(doc.get("participantAgeGroup") or "unknown"),
            "fileUrl": file_url,
            "thumbnailUrl": thumb_url,
            "storageKey": storage_key,
            "thumbnailStorageKey": thumb_key,
            "mimeType": str(doc.get("mimeType") or "image/webp"),
            "sha256": str(doc.get("sha256") or ""),
            "sizeBytes": int(doc.get("sizeBytes") or 0),
            "version": int(doc.get("version") or 1),
            "facsValidation": {
                "engine": str(facs_raw.get("engine") or "py-feat"),
                "validatedByMediaPipe": bool(facs_raw.get("validatedByMediaPipe", False)),
                "validatedByPyFeat": bool(facs_raw.get("validatedByPyFeat", True)),
                "dominantEmotion": dominant_en,
                "dominantEmotionPt": dominant_pt,
                "confidence": float(
                    facs_raw.get("confidence", meta_ia.get("confianca_emocao", meta_ia.get("forca", 0.0)))
                ),
                "intensityScore": float(
                    facs_raw.get("intensityScore", meta_ia.get("forca", 0.0))
                ),
                "auPeak": str(facs_raw.get("auPeak", meta_ia.get("au_pico", "Nenhuma"))),
                "deltaAuPeak": float(
                    facs_raw.get("deltaAuPeak", meta_ia.get("delta_au_pico", 0.0))
                ),
                "sharpnessScore": float(
                    facs_raw.get("sharpnessScore", meta_ia.get("sharpness", 0.0))
                ),
                "headPose": facs_raw.get("headPose"),
                "frame": int(facs_raw.get("frame", meta_ia.get("frame", 0))),
                "secondInVideo": float(
                    facs_raw.get("secondInVideo", meta_ia.get("segundo_no_video", 0.0))
                ),
            },
            "reviewStatus": review_status,
            "approvedForApp": approved,
            "targetUsage": list(doc.get("targetUsage") or ["game_phases"]),
            "createdAt": created_at,
            "updatedAt": updated_at,
        }

    @classmethod
    def serialize_capture_to_expression_item(
        cls,
        doc: dict[str, Any],
        url_builder: Callable[[str], str],
    ) -> dict[str, Any]:
        """Converte documento MongoDB para item da Seção 4.2 (GET /api/media/expressions)."""
        contract = cls.serialize_capture_to_contract(doc, url_builder)
        return {
            "id": contract["captureId"],
            "emotion": contract["emotionLabel"],
            "level": contract["difficultyLevel"],
            "intensity": contract["intensity"],
            "personId": contract["participantCode"],
            "ageGroup": contract["participantAgeGroup"],
            "url": contract["fileUrl"],
            "thumbnailUrl": contract["thumbnailUrl"],
            "sha256": contract["sha256"],
            "sizeBytes": contract["sizeBytes"],
            "version": contract["version"],
            "cachePolicy": "preload",
            "active": not bool(doc.get("desativada", False)),
            "updatedAt": contract["updatedAt"],
        }
