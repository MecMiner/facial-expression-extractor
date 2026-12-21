"""Modelos Pydantic v2 alinhados ao CONTRATO_API_DADOS.md (v1.1.0)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class VideoSubmissionResponse(BaseModel):
    status: str = "recebido"
    email: str
    session_id: str
    access_key: str
    participant_code: str
    status_url: str


class HeadPoseInfo(BaseModel):
    pitch: Optional[float] = None
    yaw: Optional[float] = None
    roll: Optional[float] = None


class FacsValidationInfo(BaseModel):
    engine: str = "py-feat"
    validatedByMediaPipe: bool = False
    validatedByPyFeat: bool = True
    dominantEmotion: str
    dominantEmotionPt: str
    confidence: float
    intensityScore: float
    auPeak: str
    deltaAuPeak: float
    sharpnessScore: float
    headPose: Optional[HeadPoseInfo] = None
    frame: int
    secondInVideo: float


class CaptureContractItem(BaseModel):
    """Formato canônico da Seção 9 do CONTRATO_API_DADOS.md."""

    captureId: str
    sessionId: str
    mediaType: Literal["image", "video"] = "image"
    emotionLabel: str
    difficultyLevel: Literal["nivel1", "nivel2", "nivel3", "nivel4"]
    intensity: Literal["high", "medium", "low", "minimal"]
    intensityLabel: Literal["apice", "moderada", "sutil", "minima"]
    consentSigned: bool = True
    participantCode: str
    participantAgeGroup: str = "unknown"
    fileUrl: str
    thumbnailUrl: Optional[str] = None
    storageKey: str
    thumbnailStorageKey: Optional[str] = None
    mimeType: str = "image/webp"
    sha256: str
    sizeBytes: int
    version: int = 1
    facsValidation: FacsValidationInfo
    reviewStatus: Literal["pending", "volunteer_approved", "approved", "rejected"]
    approvedForApp: bool = False
    targetUsage: list[str] = Field(default_factory=lambda: ["game_phases"])
    createdAt: datetime
    updatedAt: datetime


class CaptureListResponse(BaseModel):
    contractVersion: str
    total: int
    limit: int
    offset: int
    items: list[CaptureContractItem]


class ExpressionPackItem(BaseModel):
    """Formato canônico da Seção 4.2 do CONTRATO_API_DADOS.md (GET /api/media/expressions)."""

    id: str
    emotion: str
    level: Literal["nivel1", "nivel2", "nivel3", "nivel4"]
    intensity: Literal["high", "medium", "low", "minimal"]
    personId: str
    ageGroup: str = "unknown"
    url: str
    thumbnailUrl: Optional[str] = None
    sha256: str
    sizeBytes: int
    version: int = 1
    cachePolicy: Literal["preload", "on_demand"] = "preload"
    active: bool = True
    updatedAt: datetime


class ExpressionPackResponse(BaseModel):
    packVersion: int
    generatedAt: datetime
    totalFiles: int
    totalSizeBytes: int
    items: list[ExpressionPackItem]


class JobStatusResponse(BaseModel):
    session_id: str
    participant_code: str
    selected_emotion: str
    status_processamento: str
    status_avaliacao: str
    total_faces_salvas: int = 0
    motivo_rejeicao: Optional[str] = None
    erro_detalhe: Optional[str] = None
    video_url: Optional[str] = None
    video_file_hash: Optional[str] = None
    video_fps: Optional[float] = None
    tempo_primeira_deteccao: Optional[dict] = None
    criado_em: Optional[datetime] = None
    processado_em: Optional[datetime] = None


class ReviewUpdateRequest(BaseModel):
    """Atualização de curadoria (voluntário ou especialista) via HTTP."""

    reviewer_role: Literal["volunteer", "specialist"] = "specialist"
    approved: bool
    note: Optional[str] = None
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    reviewer_name: Optional[str] = None
    validated_emotion: Optional[str] = None
    validated_level: Optional[str] = Field(
        default=None,
        description="Aceita nivel1..nivel4 ou apice/moderada/sutil/minima.",
    )
    target_usage: Optional[list[Literal["game_phases", "assessment"]]] = None
    active: Optional[bool] = None


class HealthResponse(BaseModel):
    status: str
    service: str
    contractVersion: str
    mongoConnected: bool
    detectorLoaded: bool
    device: str
    queuePending: int
    horario: str
