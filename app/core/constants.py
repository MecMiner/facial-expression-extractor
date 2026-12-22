"""Constantes canônicas compartilhadas com o CONTRATO_API_DADOS.md (v1.1.0)."""

from __future__ import annotations

CONTRACT_VERSION = "1.5.0"

# 8 emoções canônicas da Seção 4.2 do CONTRATO_API_DADOS.md
EMOCOES_VALIDAS: tuple[str, ...] = (
    "alegria",
    "tristeza",
    "raiva",
    "surpresa",
    "medo",
    "nojo",
    "desprezo",
    "neutro",
)

# Aliases de compatibilidade (ex.: typo histórico 'supresa' no APK)
EMOCAO_ALIASES: dict[str, str] = {
    "supresa": "surpresa",
    "felicidade": "alegria",
    "happiness": "alegria",
    "joy": "alegria",
    "sadness": "tristeza",
    "anger": "raiva",
    "surprise": "surpresa",
    "fear": "medo",
    "disgust": "nojo",
    "contempt": "desprezo",
    "neutral": "neutro",
}

# Mapeamento Py-Feat (inglês) -> Contrato PT-BR
MAPA_EMOCOES_PT: dict[str, str] = {
    "anger": "raiva",
    "disgust": "nojo",
    "fear": "medo",
    "happiness": "alegria",
    "sadness": "tristeza",
    "surprise": "surpresa",
    "neutral": "neutro",
    "contempt": "desprezo",
}

# Mapeamento Contrato PT-BR -> facsTarget (inglês canônico do app/contrato)
MAPA_EMOCOES_FACS: dict[str, str] = {
    "alegria": "joy",
    "tristeza": "sadness",
    "raiva": "anger",
    "surpresa": "surprise",
    "medo": "fear",
    "nojo": "disgust",
    "desprezo": "contempt",
    "neutro": "neutral",
}

# Faixas de força muscular/expressiva (0.0 a 1.0)
FAIXAS_INTENSIDADE: dict[str, tuple[float, float]] = {
    "minima": (0.15, 0.35),
    "sutil": (0.35, 0.58),
    "moderada": (0.58, 0.78),
    "apice": (0.78, 1.01),
}

# Mapeamento oficial Intensidade Muscular <-> Nível de Dificuldade do Jogo
# Regra clínica GrimCoach:
# - nivel1 = mais fácil para a criança (expressão explícita / ápice / high)
# - nivel4 = mais difícil para a criança (microexpressão / mínima / minimal)
INTENSIDADE_PARA_DIFICULDADE: dict[str, str] = {
    "apice": "nivel1",
    "moderada": "nivel2",
    "sutil": "nivel3",
    "minima": "nivel4",
}

DIFICULDADE_PARA_INTENSIDADE: dict[str, str] = {
    v: k for k, v in INTENSIDADE_PARA_DIFICULDADE.items()
}

INTENSIDADE_PARA_CONTRACT_INTENSITY: dict[str, str] = {
    "apice": "high",
    "moderada": "medium",
    "sutil": "low",
    "minima": "minimal",
}

NIVEIS_DIFICULDADE_VALIDOS: tuple[str, ...] = (
    "nivel1",
    "nivel2",
    "nivel3",
    "nivel4",
)

AGE_GROUPS_VALIDOS: tuple[str, ...] = (
    "child",
    "teen",
    "adult",
    "senior",
    "unknown",
)

TARGET_USAGES_VALIDOS: tuple[str, ...] = (
    "game_phases",
    "assessment",
)

REVIEW_STATUSES_VALIDOS: tuple[str, ...] = (
    "pending",
    "volunteer_approved",
    "approved",
    "rejected",
)

ALLOWED_VIDEO_EXTENSIONS: tuple[str, ...] = (
    ".mp4",
    ".mov",
    ".avi",
    ".webm",
    ".mkv",
)

AUS_EXPRESSIVAS: tuple[str, ...] = (
    "AU01", "AU02", "AU04", "AU05", "AU06", "AU07",
    "AU09", "AU10", "AU12", "AU14", "AU15", "AU17",
    "AU20", "AU23", "AU24", "AU25", "AU26",
)


def normalize_emotion(raw: str) -> str:
    """Normaliza nome de emoção para o vocabulário canônico PT-BR do contrato."""
    cleaned = (raw or "").strip().lower()
    return EMOCAO_ALIASES.get(cleaned, cleaned)


def intensity_to_difficulty(intensity_label: str) -> str:
    """Converte intensidade muscular (apice..minima) em nível do jogo (nivel1..nivel4)."""
    cleaned = (intensity_label or "").strip().lower()
    if cleaned in NIVEIS_DIFICULDADE_VALIDOS:
        return cleaned
    return INTENSIDADE_PARA_DIFICULDADE.get(cleaned, "nivel2")


def difficulty_to_intensity(difficulty_level: str) -> str:
    """Converte nível do jogo (nivel1..nivel4) em intensidade muscular (apice..minima)."""
    cleaned = (difficulty_level or "").strip().lower()
    if cleaned in INTENSIDADE_PARA_DIFICULDADE:
        return cleaned
    return DIFICULDADE_PARA_INTENSIDADE.get(cleaned, "moderada")


def intensity_to_contract_label(intensity_label: str) -> str:
    """Converte intensidade muscular (apice..minima) em rótulo inglês do contrato (high..minimal)."""
    cleaned = (intensity_label or "").strip().lower()
    if cleaned in DIFICULDADE_PARA_INTENSIDADE:
        cleaned = DIFICULDADE_PARA_INTENSIDADE[cleaned]
    return INTENSIDADE_PARA_CONTRACT_INTENSITY.get(cleaned, "medium")
