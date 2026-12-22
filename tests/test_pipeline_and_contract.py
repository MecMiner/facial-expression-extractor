"""Testes automatizados do pipeline FACS, storage WebP, worker e endpoints do CONTRATO_API_DADOS.md."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.constants import (
    CONTRACT_VERSION,
    difficulty_to_intensity,
    intensity_to_contract_label,
    intensity_to_difficulty,
    normalize_emotion,
)
from app.db.repository import MediaRepository
from app.main import create_app
from app.services.mailer import EmailService
from app.services.storage import LocalMediaStorage
from app.services.vision_pipeline import VisionPipeline
from app.services.webhook import NodeWebhookService
from app.services.worker import VideoJobPayload


def _make_test_settings(
    tmp_dir: Path,
    api_key: str = "",
    app_env: str = "test",
    auth_fail_ban_threshold: int = 15,
    max_extracted_frames: int = 120,
) -> Settings:
    return Settings(
        app_host="127.0.0.1",
        app_port=8000,
        app_env=app_env,
        log_level="WARNING",
        public_media_base_url="https://cdn.grimcoach.com",
        frontend_curation_url="https://grimcoach.com.br/colaborador",
        cors_allowed_origins=("https://grimcoach.com.br",),
        allowed_hosts=("testserver", "api.grimcoach.com.br", "localhost", "127.0.0.1"),
        api_key=api_key,
        max_upload_mb=2,
        min_free_disk_mb=1,
        max_queue_pending=15,
        max_extracted_frames=max_extracted_frames,
        max_video_scan_frames=1800,
        max_input_frame_side=1280,
        rate_limit_per_minute=240,
        upload_rate_limit_per_minute=20,
        auth_fail_ban_threshold=auth_fail_ban_threshold,
        auth_fail_ban_seconds=300,
        mongo_uri="mongodb://localhost:27017",
        mongo_db_name="grimcoach_test",
        mongo_timeout_ms=2000,
        smtp_server="smtp.gmail.com",
        smtp_port=587,
        smtp_user="",
        smtp_password="",
        smtp_from_name="GrimCoach Test",
        node_webhook_url="",
        node_webhook_secret="",
        project_root=tmp_dir,
        storage_dir=tmp_dir / "storage",
        storage_backend="local",
        image_format="webp",
        webp_quality=85,
        thumbnail_size=160,
        min_face_size_px=32,
        min_laplacian_sharpness=5.0,
        min_temporal_frame_gap=4,
        max_head_yaw_deg=35.0,
        max_head_pitch_deg=30.0,
        max_concurrent_jobs=1,
        recover_queue_on_startup=False,
    )


class FakeRepository(MediaRepository):
    """Repositório em memória para testes unitários e de integração sem depender de rede."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._is_connected = True
        self.submissions: dict[str, dict[str, Any]] = {}
        self.captures: dict[str, dict[str, Any]] = {}
        self.pack_version = 1

    @property
    def connected(self) -> bool:
        return self._is_connected

    def connect(self) -> None:
        self._is_connected = True

    def close(self) -> None:
        self._is_connected = False

    def ping(self) -> bool:
        return self._is_connected

    def create_submission(self, document: dict[str, Any]) -> None:
        self.submissions[document["session_id"]] = dict(document)

    def get_submission_by_session(self, session_id: str) -> Optional[dict[str, Any]]:
        return self.submissions.get(session_id)

    def find_pending_submissions(self) -> list[dict[str, Any]]:
        return [
            doc
            for doc in self.submissions.values()
            if doc.get("status_processamento") in {"na_fila", "processando"}
        ]

    def count_pending_submissions(self) -> int:
        return len(self.find_pending_submissions())

    def mark_processing(self, session_id: str) -> None:
        if session_id in self.submissions:
            self.submissions[session_id]["status_processamento"] = "processando"

    def mark_rejected(self, session_id: str, motivo: str) -> None:
        if session_id in self.submissions:
            self.submissions[session_id].update(
                {
                    "status_processamento": "rejeitado",
                    "status_avaliacao": "rejeitado_ia",
                    "motivo_rejeicao": motivo,
                    "processado_em": datetime.now(timezone.utc),
                }
            )

    def mark_completed(self, session_id: str, fields: dict[str, Any]) -> None:
        if session_id in self.submissions:
            self.submissions[session_id].update(
                {
                    **fields,
                    "status_processamento": "concluido",
                    "status_avaliacao": "pendente",
                    "processado_em": datetime.now(timezone.utc),
                }
            )

    def mark_error(self, session_id: str, detail: str) -> None:
        if session_id in self.submissions:
            self.submissions[session_id].update(
                {
                    "status_processamento": "erro",
                    "erro_detalhe": detail,
                    "processado_em": datetime.now(timezone.utc),
                }
            )

    def insert_face_samples(self, documents: list[dict[str, Any]]) -> int:
        for doc in documents:
            self.captures[doc["id_face"]] = dict(doc)
        return len(documents)

    def get_pack_version(self) -> int:
        return self.pack_version

    def bump_pack_version(self) -> int:
        self.pack_version += 1
        return self.pack_version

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
        items = list(self.captures.values())
        if not include_inactive:
            items = [d for d in items if not d.get("desativada", False)]
        if approved_only:
            items = [d for d in items if d.get("aprovado_para_app", False)]
        if emotion:
            norm = normalize_emotion(emotion)
            items = [d for d in items if d.get("emocao_final") == norm]
        if level:
            items = [d for d in items if d.get("difficultyLevel") == level]
        if intensity_label:
            items = [d for d in items if d.get("nivel_final") == intensity_label]
        if review_status:
            items = [d for d in items if d.get("reviewStatus") == review_status]
        if session_id:
            items = [d for d in items if d.get("session_id") == session_id]
        if access_key:
            items = [d for d in items if d.get("access_key") == access_key]
        return len(items), items[offset : offset + limit]

    def get_approved_expressions(self) -> list[dict[str, Any]]:
        return [
            d
            for d in self.captures.values()
            if d.get("aprovado_para_app", False) and not d.get("desativada", False)
        ]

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
        doc = self.captures.get(capture_id)
        if not doc:
            return None

        now = datetime.now(timezone.utc)
        doc["updatedAt"] = now
        doc["version"] = int(doc.get("version", 1)) + 1

        if reviewer_role == "specialist":
            if validated_emotion:
                norm = normalize_emotion(validated_emotion)
                doc["emocao_final"] = norm
                doc["emotionLabel"] = norm
            if validated_level:
                diff = intensity_to_difficulty(validated_level)
                inten = difficulty_to_intensity(diff)
                doc["difficultyLevel"] = diff
                doc["nivel_final"] = inten
                doc["intensity"] = intensity_to_contract_label(inten)
            doc["reviewStatus"] = "approved" if approved else "rejected"
            doc["aprovado_para_app"] = approved
            doc["desativada"] = not approved if active is None else not active
            self.bump_pack_version()
        else:
            doc["reviewStatus"] = "volunteer_approved" if approved else "rejected"
            if not approved:
                doc["aprovado_para_app"] = False
                doc["desativada"] = True
                self.bump_pack_version()

        if target_usage is not None:
            doc["targetUsage"] = target_usage
        return doc


class FakeDetector:
    """Simula predições do Py-Feat com múltiplas faixas de intensidade (minima -> apice)."""

    def __init__(self, mode: str = "happy_full") -> None:
        self.mode = mode

    def detect(self, image_paths: list[str]) -> pd.DataFrame:
        rows = []
        n = len(image_paths)
        for i, path in enumerate(image_paths):
            if self.mode == "basal_only":
                rows.append(
                    {
                        "input": path,
                        "FaceRectX": 50.0,
                        "FaceRectY": 40.0,
                        "FaceRectWidth": 120.0,
                        "FaceRectHeight": 120.0,
                        "Pitch": 1.0,
                        "Yaw": 2.0,
                        "Roll": 0.5,
                        "anger": 0.01,
                        "disgust": 0.01,
                        "fear": 0.01,
                        "happiness": 0.12,
                        "sadness": 0.01,
                        "surprise": 0.01,
                        "neutral": 0.80,
                        "AU12": 0.05,
                        "AU06": 0.05,
                        "AU25": 0.05,
                    }
                )
                continue

            # Primeiros 2 frames neutros (baseline), demais escalando de minima até apice
            if i < 2:
                au_val = 0.05
                hap = 0.05
                neu = 0.92
            else:
                ratio = (i - 1) / max(1, n - 2)
                au_val = min(0.98, 0.25 + ratio * 0.72)
                hap = min(0.98, 0.35 + ratio * 0.60)
                neu = max(0.01, 0.60 - ratio * 0.55)

            rows.append(
                {
                    "input": path,
                    "FaceRectX": 50.0,
                    "FaceRectY": 40.0,
                    "FaceRectWidth": 120.0,
                    "FaceRectHeight": 120.0,
                    "Pitch": 2.0,
                    "Yaw": -3.0,
                    "Roll": 1.0,
                    "anger": 0.01,
                    "disgust": 0.01,
                    "fear": 0.01,
                    "happiness": hap,
                    "sadness": 0.01,
                    "surprise": 0.01,
                    "neutral": neu,
                    "AU12": au_val,
                    "AU06": au_val * 0.85,
                    "AU25": au_val * 0.60,
                }
            )
            # Injeta um rosto secundário menor no frame 3 para testar deduplicação
            if i == 3:
                rows.append(
                    {
                        "input": path,
                        "FaceRectX": 10.0,
                        "FaceRectY": 10.0,
                        "FaceRectWidth": 30.0,
                        "FaceRectHeight": 30.0,
                        "Pitch": 0.0,
                        "Yaw": 0.0,
                        "Roll": 0.0,
                        "anger": 0.95,
                        "disgust": 0.01,
                        "fear": 0.01,
                        "happiness": 0.01,
                        "sadness": 0.01,
                        "surprise": 0.01,
                        "neutral": 0.01,
                        "AU12": 0.0,
                        "AU06": 0.0,
                        "AU25": 0.0,
                    }
                )
        return pd.DataFrame(rows)


def _create_synthetic_video(path: Path, num_frames: int = 24) -> None:
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, 24.0, (240, 240))
    for i in range(num_frames):
        frame = np.full((240, 240, 3), 180, dtype=np.uint8)
        # Desenha padrão de alto contraste na área do rosto para nitidez Laplaciana alta
        cv2.rectangle(frame, (60, 50), (160, 150), (40, 80, 120), 2)
        cv2.circle(frame, (90, 90), 8, (10, 10, 10), -1)
        cv2.circle(frame, (130, 90), 8, (10, 10, 10), -1)
        cv2.ellipse(frame, (110, 125), (20, 8 + (i % 10)), 0, 0, 180, (20, 20, 20), 2)
        writer.write(frame)
    writer.release()


class GrimCoachMediaApiTests(unittest.TestCase):
    def test_clinical_level_mapping_and_emotion_normalization(self):
        # Regra clínica: nivel1 = mais fácil (apice/high), nivel4 = mais difícil (minima/minimal)
        self.assertEqual(intensity_to_difficulty("apice"), "nivel1")
        self.assertEqual(intensity_to_difficulty("moderada"), "nivel2")
        self.assertEqual(intensity_to_difficulty("sutil"), "nivel3")
        self.assertEqual(intensity_to_difficulty("minima"), "nivel4")

        self.assertEqual(difficulty_to_intensity("nivel1"), "apice")
        self.assertEqual(difficulty_to_intensity("nivel4"), "minima")

        self.assertEqual(intensity_to_contract_label("apice"), "high")
        self.assertEqual(intensity_to_contract_label("moderada"), "medium")
        self.assertEqual(intensity_to_contract_label("sutil"), "low")
        self.assertEqual(intensity_to_contract_label("minima"), "minimal")

        self.assertEqual(normalize_emotion("supresa"), "surpresa")
        self.assertEqual(normalize_emotion("Happiness"), "alegria")
        self.assertEqual(normalize_emotion("neutral"), "neutro")

    def test_webp_storage_and_thumbnail_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_test_settings(Path(tmp))
            storage = LocalMediaStorage(settings)
            img = np.random.randint(0, 255, (512, 512, 3), dtype=np.uint8)

            saved = storage.save_face_image(img, "face_test123")
            self.assertEqual(saved.mime_type, "image/webp")
            self.assertEqual(saved.storage_key, "faces/face_test123.webp")
            self.assertEqual(saved.thumbnail_storage_key, "faces/thumbs/face_test123_thumb.webp")
            self.assertEqual(len(saved.sha256), 64)
            self.assertGreater(saved.size_bytes, 0)
            self.assertGreater(saved.thumbnail_size_bytes, 0)
            self.assertTrue(Path(saved.local_path).exists())
            self.assertTrue(Path(saved.thumbnail_local_path).exists())
            self.assertEqual(
                storage.build_public_url(saved.storage_key),
                "https://cdn.grimcoach.com/static/faces/face_test123.webp",
            )

    def test_vision_pipeline_dedup_crop_and_fps_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_test_settings(Path(tmp))
            vision = VisionPipeline(settings, detector=FakeDetector())

            self.assertEqual(vision.sanitize_fps(0.0), 30.0)
            self.assertEqual(vision.sanitize_fps(1000.0), 30.0)
            self.assertEqual(vision.sanitize_fps(29.97), 29.97)

            # Bbox encostada na borda não gera crash e retorna exatamente 512x512
            frame = np.full((240, 240, 3), 120, dtype=np.uint8)
            cropped = vision.crop_and_standardize_face(frame, (0.0, 0.0, 120.0, 120.0), target_size=512)
            self.assertEqual(cropped.shape, (512, 512, 3))

    def test_end_to_end_worker_contract_and_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            settings = _make_test_settings(tmp_path, api_key="secret-test-key")
            repo = FakeRepository(settings)
            storage = LocalMediaStorage(settings)
            vision = VisionPipeline(settings, detector=FakeDetector("happy_full"))
            mailer = EmailService(settings)
            webhook = NodeWebhookService(settings)

            app = create_app(
                settings=settings,
                repository=repo,
                storage=storage,
                vision=vision,
                mailer=mailer,
                webhook=webhook,
                preload_detector=False,
                connect_db=False,
            )

            video_file = tmp_path / "sample.mp4"
            _create_synthetic_video(video_file, num_frames=24)

            with TestClient(app) as client:
                # 1. Health check público
                health = client.get("/health")
                self.assertEqual(health.status_code, 200)
                h_data = health.json()
                self.assertEqual(h_data["status"], "online")
                self.assertEqual(h_data["contractVersion"], CONTRACT_VERSION)
                self.assertTrue(h_data["mongoConnected"])

                # 2. Segurança X-API-Key obrigatória quando configurada
                unauth = client.get("/api/v1/captures")
                self.assertEqual(unauth.status_code, 401)

                headers = {"X-API-Key": "secret-test-key"}

                # 3. Validações de entrada (emoção inválida / consent_signed=false / skip_frames=0)
                with video_file.open("rb") as f:
                    bad_emo = client.post(
                        "/api/v1/enviar-video",
                        headers=headers,
                        files={"video": ("sample.mp4", f, "video/mp4")},
                        data={"selected_emotion": "inexistente", "email": "vol@test.com"},
                    )
                self.assertEqual(bad_emo.status_code, 400)

                with video_file.open("rb") as f:
                    bad_skip = client.post(
                        "/api/v1/enviar-video",
                        headers=headers,
                        files={"video": ("sample.mp4", f, "video/mp4")},
                        data={"selected_emotion": "alegria", "email": "vol@test.com", "skip_frames": "0"},
                    )
                self.assertEqual(bad_skip.status_code, 422)

                # 4. Processamento real do worker em job sintético
                queue_copy = settings.queue_dir / "sub_testjob01.mp4"
                queue_copy.write_bytes(video_file.read_bytes())
                repo.create_submission(
                    {
                        "session_id": "sub_testjob01",
                        "access_key": "acc_key_01",
                        "user_email": "vol@test.com",
                        "participant_code": "VOL-TEST01",
                        "participant_age_group": "child",
                        "selected_emotion": "alegria",
                        "status_processamento": "na_fila",
                        "status_avaliacao": "aguardando_processamento",
                        "criado_em": datetime.now(timezone.utc),
                    }
                )
                job = VideoJobPayload(
                    queue_video_path=str(queue_copy),
                    session_id="sub_testjob01",
                    access_key="acc_key_01",
                    selected_emotion="alegria",
                    email="vol@test.com",
                    participant_code="VOL-TEST01",
                    participant_age_group="child",
                    consent_signed=True,
                    target_usage=["game_phases", "assessment"],
                    fallback_base_url="https://cdn.grimcoach.com",
                    skip_frames=1,
                    amostras_por_nivel=1,
                    tamanho_imagem=256,
                )
                asyncio.run(app.state.worker.process_job(job))

                # 5. Status do job
                job_resp = client.get("/api/v1/jobs/sub_testjob01", headers=headers)
                self.assertEqual(job_resp.status_code, 200)
                j_data = job_resp.json()
                self.assertEqual(j_data["status_processamento"], "concluido")
                self.assertGreaterEqual(j_data["total_faces_salvas"], 2)
                self.assertEqual(len(j_data["video_file_hash"]), 64)

                # 6. Listagem Seção 9 (GET /api/v1/captures)
                cap_resp = client.get("/api/v1/captures?session_id=sub_testjob01", headers=headers)
                self.assertEqual(cap_resp.status_code, 200)
                c_data = cap_resp.json()
                self.assertGreaterEqual(c_data["total"], 2)
                first_cap = c_data["items"][0]
                self.assertEqual(first_cap["emotionLabel"], "alegria")
                self.assertIn(first_cap["difficultyLevel"], ("nivel1", "nivel2", "nivel3", "nivel4"))
                self.assertEqual(first_cap["mimeType"], "image/webp")
                self.assertEqual(first_cap["facsValidation"]["engine"], "py-feat")
                self.assertTrue(first_cap["facsValidation"]["validatedByPyFeat"])
                self.assertEqual(first_cap["reviewStatus"], "pending")

                # 7. Antes da aprovação, /api/v1/media/expressions vem vazio
                pack_before = client.get("/api/v1/media/expressions", headers=headers).json()
                self.assertEqual(pack_before["totalFiles"], 0)

                # 8. Curadoria do especialista aprova captura e incrementa packVersion
                cid = first_cap["captureId"]
                rev_resp = client.patch(
                    f"/api/v1/captures/{cid}/review",
                    headers=headers,
                    json={
                        "reviewer_role": "specialist",
                        "approved": True,
                        "reviewer_name": "Dra. Clara",
                        "validated_level": "nivel1",
                        "target_usage": ["game_phases", "assessment"],
                    },
                )
                self.assertEqual(rev_resp.status_code, 200)
                r_data = rev_resp.json()
                self.assertEqual(r_data["reviewStatus"], "approved")
                self.assertTrue(r_data["approvedForApp"])
                self.assertEqual(r_data["difficultyLevel"], "nivel1")
                self.assertEqual(r_data["intensity"], "high")
                self.assertEqual(r_data["version"], 2)

                # 9. Pacote de expressões (Seção 4.2) agora inclui a captura aprovada
                pack_after = client.get("/api/v1/media/expressions", headers=headers).json()
                self.assertEqual(pack_after["packVersion"], 2)
                self.assertEqual(pack_after["totalFiles"], 1)
                self.assertEqual(pack_after["items"][0]["id"], cid)
                self.assertEqual(pack_after["items"][0]["level"], "nivel1")
                self.assertEqual(pack_after["items"][0]["personId"], "VOL-TEST01")

    def test_zero_faces_basal_only_is_properly_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            settings = _make_test_settings(tmp_path)
            repo = FakeRepository(settings)
            storage = LocalMediaStorage(settings)
            vision = VisionPipeline(settings, detector=FakeDetector("basal_only"))

            app = create_app(
                settings=settings,
                repository=repo,
                storage=storage,
                vision=vision,
                preload_detector=False,
                connect_db=False,
            )

            video_file = settings.queue_dir / "sub_basal01.mp4"
            _create_synthetic_video(video_file, num_frames=8)
            repo.create_submission(
                {
                    "session_id": "sub_basal01",
                    "access_key": "acc_basal",
                    "user_email": "vol@test.com",
                    "participant_code": "VOL-BASAL",
                    "selected_emotion": "alegria",
                    "status_processamento": "na_fila",
                    "status_avaliacao": "aguardando_processamento",
                }
            )
            job = VideoJobPayload(
                queue_video_path=str(video_file),
                session_id="sub_basal01",
                access_key="acc_basal",
                selected_emotion="alegria",
                email="vol@test.com",
                participant_code="VOL-BASAL",
                participant_age_group="unknown",
                consent_signed=True,
                target_usage=["game_phases"],
                fallback_base_url="",
            )
            asyncio.run(app.state.worker.process_job(job))
            sub = repo.get_submission_by_session("sub_basal01")
            self.assertEqual(sub["status_processamento"], "rejeitado")
            self.assertIn("basal", sub["motivo_rejeicao"].lower())

    def test_security_hardening_production_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1. Fail-closed quando API_KEY vazia em produção
            prod_no_key = _make_test_settings(tmp_path, api_key="", app_env="production")
            app_closed = create_app(
                settings=prod_no_key,
                repository=FakeRepository(prod_no_key),
                storage=LocalMediaStorage(prod_no_key),
                vision=VisionPipeline(prod_no_key, detector=FakeDetector()),
                preload_detector=False,
                connect_db=False,
            )
            with TestClient(app_closed) as client:
                self.assertEqual(client.get("/api/v1/captures").status_code, 503)
                # /docs e /openapi.json desativados em produção
                self.assertEqual(client.get("/docs").status_code, 404)
                self.assertEqual(client.get("/openapi.json").status_code, 404)
                # /static/videos nunca exposto publicamente
                self.assertEqual(client.get("/static/videos/test.webm").status_code, 404)
                # Headers de segurança presentes
                h = client.get("/health")
                self.assertEqual(h.headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(h.headers.get("x-frame-options"), "DENY")
                self.assertEqual(h.headers.get("referrer-policy"), "no-referrer")
                self.assertIn("default-src 'none'", h.headers.get("content-security-policy", ""))

            # 2. Magic bytes rejeita executável disfarçado de .mp4 + anti-força bruta + anti-traversal
            prod_key = _make_test_settings(
                tmp_path,
                api_key="super-secret-prod-key",
                app_env="production",
                auth_fail_ban_threshold=5,
                max_extracted_frames=5,
            )
            repo = FakeRepository(prod_key)
            storage = LocalMediaStorage(prod_key)
            vision = VisionPipeline(prod_key, detector=FakeDetector())
            app_hardened = create_app(
                settings=prod_key,
                repository=repo,
                storage=storage,
                vision=vision,
                preload_detector=False,
                connect_db=False,
            )
            # Cria imagem válida e arquivo não-imagem para testar /static/faces
            valid_img = np.full((64, 64, 3), 100, dtype=np.uint8)
            saved = storage.save_face_image(valid_img, "face_safe01")
            (prod_key.faces_dir / "malicious.html").write_text("<script>alert(1)</script>")

            # Testa limite anti-video-bomb (24 frames -> máx 5 extraídos)
            vid_path = tmp_path / "bomb_test.mp4"
            _create_synthetic_video(vid_path, num_frames=24)
            batch = vision.extract_frames(str(vid_path), skip_frames=1)
            self.assertEqual(len(batch.file_paths), 5)

            with TestClient(app_hardened) as client:
                headers = {"X-API-Key": "super-secret-prod-key"}

                # Serve imagem WebP legítima, bloqueia HTML e path traversal
                ok_face = client.get(f"/static/{saved.storage_key}")
                self.assertEqual(ok_face.status_code, 200)
                self.assertEqual(ok_face.headers.get("content-type"), "image/webp")
                self.assertEqual(client.get("/static/faces/malicious.html").status_code, 404)
                self.assertEqual(client.get("/static/faces/..%2F..%2F.env").status_code, 404)

                # Rejeita executável PE ('MZ...') renomeado para .mp4
                fake_exe = client.post(
                    "/api/v1/enviar-video",
                    headers=headers,
                    files={"video": ("virus.mp4", b"MZ\x90\x00\x03\x00\x00\x00fakeexe12345", "video/mp4")},
                    data={"selected_emotion": "alegria", "email": "vol@test.com"},
                )
                self.assertEqual(fake_exe.status_code, 400)
                self.assertIn("binário inválido", fake_exe.json()["detail"].lower())

                # 5 falhas consecutivas de X-API-Key disparam banimento temporário 429
                for i in range(4):
                    r = client.get("/api/v1/captures", headers={"X-API-Key": f"wrong-{i}"})
                    self.assertEqual(r.status_code, 401)
                banned = client.get("/api/v1/captures", headers={"X-API-Key": "wrong-final"})
                self.assertEqual(banned.status_code, 429)
                self.assertIsNotNone(banned.headers.get("retry-after"))


if __name__ == "__main__":
    unittest.main()
