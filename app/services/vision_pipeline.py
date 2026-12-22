"""Pipeline de visão computacional e análise FACS (Py-Feat + OpenCV)."""

from __future__ import annotations

import logging
import math
import os
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
import pandas as pd

from app.core.config import Settings
from app.core.constants import (
    AUS_EXPRESSIVAS,
    FAIXAS_INTENSIDADE,
    MAPA_EMOCOES_FACS,
    MAPA_EMOCOES_PT,
    intensity_to_contract_label,
    intensity_to_difficulty,
)

warnings.filterwarnings("ignore")
logger = logging.getLogger("GrimCoachMediaAPI.vision")


@dataclass(frozen=True)
class ExtractedFramesBatch:
    temp_dir: str
    file_paths: list[str]
    frame_map: dict[str, dict[str, Any]]
    fps: float
    total_frames: int


class VisionPipeline:
    """Encapsula Py-Feat, calibração de baseline, filtro de nitidez/pose e recorte facial."""

    def __init__(self, settings: Settings, detector: Any = None) -> None:
        self.settings = settings
        self._detector = detector
        self._device = "cpu"

    @property
    def is_loaded(self) -> bool:
        return self._detector is not None

    @property
    def device(self) -> str:
        return self._device

    def load_detector(self) -> Any:
        if self._detector is not None:
            return self._detector

        try:
            import torch

            self._device = "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            self._device = "cpu"

        logger.info("Carregando modelos do Py-Feat na memória (device=%s)...", self._device)
        try:
            from feat.pipeline import Detector
        except ImportError:
            from feat.detector import Detectorv1 as Detector

        try:
            self._detector = Detector(device=self._device)
        except TypeError:
            self._detector = Detector()

        logger.info("Detector Py-Feat carregado e pronto para inferência.")
        return self._detector

    def detect_images(self, image_paths: list[str]) -> pd.DataFrame:
        detector = self.load_detector()
        try:
            return detector.detect(image_paths)
        except AttributeError:
            return detector(image_paths)

    @staticmethod
    def sanitize_fps(raw_fps: float) -> float:
        """Corrige FPS inválido frequentemente retornado por arquivos .webm do navegador."""
        if raw_fps is None or math.isnan(raw_fps) or raw_fps <= 1.0 or raw_fps > 240.0:
            return 30.0
        return float(round(raw_fps, 3))

    def extract_frames(self, video_path: str, skip_frames: int = 2) -> ExtractedFramesBatch:
        skip = max(1, int(skip_frames))
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise ValueError("Não foi possível abrir o arquivo de vídeo para decodificação.")

        temp_dir = tempfile.mkdtemp(prefix="pyfeat_tmp_")
        file_paths: list[str] = []
        frame_map: dict[str, dict[str, Any]] = {}
        fps = self.sanitize_fps(cap.get(cv2.CAP_PROP_FPS))

        max_extracted = self.settings.max_extracted_frames
        max_scan = self.settings.max_video_scan_frames
        max_side = self.settings.max_input_frame_side

        idx = 0
        try:
            while cap.isOpened() and idx < max_scan and len(file_paths) < max_extracted:
                ret, frame = cap.read()
                if not ret:
                    break
                if idx % skip == 0:
                    # Redimensiona frames 4K/muito grandes para proteger disco, RAM e CPU
                    h, w = frame.shape[:2]
                    if max(h, w) > max_side:
                        scale = max_side / float(max(h, w))
                        frame = cv2.resize(
                            frame,
                            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                            interpolation=cv2.INTER_AREA,
                        )
                    filename = f"f_{idx:06d}.png"
                    img_path = os.path.join(temp_dir, filename)
                    cv2.imwrite(img_path, frame)
                    file_paths.append(img_path)
                    frame_map[filename] = {
                        "frame": int(idx),
                        "timestamp": float(round(idx / fps, 3)),
                        "path": img_path,
                    }
                idx += 1
        finally:
            cap.release()

        return ExtractedFramesBatch(
            temp_dir=temp_dir,
            file_paths=file_paths,
            frame_map=frame_map,
            fps=fps,
            total_frames=idx,
        )

    @staticmethod
    def _deduplicate_largest_face_per_frame(predicoes: pd.DataFrame) -> pd.DataFrame:
        """Quando há múltiplos rostos no mesmo frame, mantém apenas o rosto principal (maior área)."""
        if predicoes is None or predicoes.empty or "input" not in predicoes.columns:
            return predicoes

        df = predicoes.copy()
        widths = pd.to_numeric(df.get("FaceRectWidth", 0.0), errors="coerce").fillna(0.0)
        heights = pd.to_numeric(df.get("FaceRectHeight", 0.0), errors="coerce").fillna(0.0)
        df["_face_area"] = widths * heights
        df["_input_key"] = df["input"].astype(str).map(os.path.basename)

        # Preserva a ordem original de aparição dos frames
        df["_orig_pos"] = np.arange(len(df))
        idx_keep = df.groupby("_input_key", sort=False)["_face_area"].idxmax()
        dedup = df.loc[idx_keep].sort_values("_orig_pos").drop(
            columns=["_face_area", "_input_key", "_orig_pos"]
        )
        return dedup.reset_index(drop=True)

    @staticmethod
    def _compute_robust_baseline(predicoes: pd.DataFrame, colunas_au: list[str]) -> pd.Series:
        """Calcula baseline muscular usando os frames mais neutros do trecho inicial do vídeo."""
        if predicoes.empty or not colunas_au:
            return pd.Series(0.0, index=colunas_au)

        n_rows = len(predicoes)
        early_window = max(3, min(n_rows, int(math.ceil(n_rows * 0.35))))
        subset = predicoes.iloc[:early_window].copy()

        if "neutral" in subset.columns:
            neutral_scores = pd.to_numeric(subset["neutral"], errors="coerce").fillna(0.0)
            n_baseline = min(5, len(subset))
            top_neutral_idx = neutral_scores.nlargest(n_baseline).index
            baseline_df = subset.loc[top_neutral_idx, colunas_au].apply(
                pd.to_numeric, errors="coerce"
            ).fillna(0.0)
            return baseline_df.median()

        n_baseline = min(3, n_rows)
        return (
            predicoes[colunas_au]
            .iloc[:n_baseline]
            .apply(pd.to_numeric, errors="coerce")
            .fillna(0.0)
            .median()
        )

    @staticmethod
    def _safe_float(row: pd.Series, col: str, default: Optional[float] = 0.0) -> Optional[float]:
        if col not in row:
            return default
        val = row.get(col)
        if pd.isna(val):
            return default
        try:
            fval = float(val)
            return default if math.isnan(fval) else fval
        except (TypeError, ValueError):
            return default

    def analyze_predictions(
        self,
        predicoes: pd.DataFrame,
        frame_map: dict[str, dict[str, Any]],
    ) -> pd.DataFrame:
        if predicoes is None or predicoes.empty:
            return pd.DataFrame()

        pred_clean = self._deduplicate_largest_face_per_frame(predicoes)

        colunas_emo = [
            col
            for col in ("anger", "disgust", "fear", "happiness", "sadness", "surprise", "neutral", "contempt")
            if col in pred_clean.columns
        ]
        colunas_au = [col for col in pred_clean.columns if col in AUS_EXPRESSIVAS]

        baseline_aus = self._compute_robust_baseline(pred_clean, colunas_au)
        nomes_chaves = list(frame_map.keys())
        catalogo: list[dict[str, Any]] = []

        for row_idx in range(len(pred_clean)):
            row = pred_clean.iloc[row_idx]

            nome_img_pred = ""
            if "input" in row and pd.notna(row["input"]):
                nome_img_pred = os.path.basename(str(row["input"]))

            if nome_img_pred in frame_map:
                f_info = frame_map[nome_img_pred]
                f_real = int(f_info["frame"])
                t_seg = float(f_info["timestamp"])
                frame_path = f_info.get("path")
            elif row_idx < len(nomes_chaves):
                f_info = frame_map[nomes_chaves[row_idx]]
                f_real = int(f_info["frame"])
                t_seg = float(f_info["timestamp"])
                frame_path = f_info.get("path")
            else:
                f_real = int(row_idx)
                t_seg = float(round(row_idx * 0.033, 3))
                frame_path = None

            bx = self._safe_float(row, "FaceRectX", 0.0) or 0.0
            by = self._safe_float(row, "FaceRectY", 0.0) or 0.0
            bw = self._safe_float(row, "FaceRectWidth", 0.0) or 0.0
            bh = self._safe_float(row, "FaceRectHeight", 0.0) or 0.0

            pitch = self._safe_float(row, "Pitch", None)
            yaw = self._safe_float(row, "Yaw", None)
            roll = self._safe_float(row, "Roll", None)

            emos = (
                pd.to_numeric(row[colunas_emo], errors="coerce").fillna(0.0)
                if colunas_emo
                else pd.Series(dtype=float)
            )
            score_neutro = float(emos.get("neutral", 0.0))
            emos_sem_neutro = emos.drop(labels=["neutral"], errors="ignore")

            if not emos_sem_neutro.empty:
                emo_ingles = str(emos_sem_neutro.idxmax())
                score_emocao = float(emos_sem_neutro.max())
            else:
                emo_ingles = "neutral"
                score_emocao = 0.0

            aus_raw = (
                pd.to_numeric(row[colunas_au], errors="coerce").fillna(0.0)
                if colunas_au
                else pd.Series(dtype=float)
            )
            aus_delta = (aus_raw - baseline_aus).clip(lower=0.0)
            top_aus = aus_delta.nlargest(3)

            if len(top_aus) >= 3:
                au_pico_val = float(top_aus.iloc[0])
                au_pico_nome = str(top_aus.index[0])
                volume_motor = float(
                    (top_aus.iloc[0] * 0.6) + (top_aus.iloc[1] * 0.3) + (top_aus.iloc[2] * 0.1)
                )
            elif len(top_aus) == 2:
                au_pico_val = float(top_aus.iloc[0])
                au_pico_nome = str(top_aus.index[0])
                volume_motor = float((top_aus.iloc[0] * 0.7) + (top_aus.iloc[1] * 0.3))
            elif len(top_aus) == 1:
                au_pico_val = float(top_aus.iloc[0])
                au_pico_nome = str(top_aus.index[0])
                volume_motor = au_pico_val
            else:
                au_pico_val = 0.0
                au_pico_nome = "Nenhuma"
                volume_motor = 0.0

            emo_pt = MAPA_EMOCOES_PT.get(emo_ingles, emo_ingles)

            if score_neutro >= 0.85 and volume_motor < 0.15:
                forca_final = 0.05
                classificacao = "basal"
                emo_pt = "neutro"
                score_emocao = score_neutro
            else:
                forca_final = float(np.clip((volume_motor * 0.70) + (score_emocao * 0.30), 0.0, 1.0))
                if forca_final < 0.15:
                    classificacao = "basal"
                elif forca_final < 0.35:
                    classificacao = "minima"
                elif forca_final < 0.58:
                    classificacao = "sutil"
                elif forca_final < 0.78:
                    classificacao = "moderada"
                else:
                    classificacao = "apice"

            catalogo.append(
                {
                    "frame": f_real,
                    "timestamp_segundos": t_seg,
                    "frame_path": frame_path,
                    "emocao_predita": str(emo_pt),
                    "facs_target": MAPA_EMOCOES_FACS.get(str(emo_pt), "neutral"),
                    "confianca_emocao": float(round(score_emocao, 3)),
                    "grau_neutralidade": float(round(score_neutro, 3)),
                    "classificacao": str(classificacao),
                    "au_pico": str(au_pico_nome),
                    "delta_au_pico": float(round(au_pico_val, 3)),
                    "forca_final": float(round(forca_final, 3)),
                    "bbox": (bx, by, bw, bh),
                    "face_min_side": float(min(bw, bh)),
                    "pitch": pitch,
                    "yaw": yaw,
                    "roll": roll,
                }
            )

        return pd.DataFrame(catalogo)

    @staticmethod
    def compute_sharpness(frame_bgr: np.ndarray, bbox: tuple[float, float, float, float]) -> float:
        """Mede nitidez do rosto usando variância do Laplaciano (maior = mais nítido)."""
        if frame_bgr is None or frame_bgr.size == 0:
            return 0.0

        h_img, w_img = frame_bgr.shape[:2]
        x, y, w, h = bbox
        if w > 10 and h > 10:
            x1 = max(0, int(round(x)))
            y1 = max(0, int(round(y)))
            x2 = min(w_img, int(round(x + w)))
            y2 = min(h_img, int(round(y + h)))
            roi = frame_bgr[y1:y2, x1:x2]
            if roi.size == 0:
                roi = frame_bgr
        else:
            roi = frame_bgr

        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        return float(round(cv2.Laplacian(gray, cv2.CV_64F).var(), 2))

    @staticmethod
    def crop_and_standardize_face(
        frame_bgr: np.ndarray,
        bbox: tuple[float, float, float, float],
        target_size: int = 512,
        padding_ratio: float = 0.42,
    ) -> np.ndarray:
        """Recorta quadrado centralizado no rosto sem faixas pretas duras nas bordas."""
        h_img, w_img = frame_bgr.shape[:2]
        x, y, w, h = bbox

        if w <= 0 or h <= 0 or np.isnan(x) or np.isnan(y):
            menor = min(h_img, w_img)
            cx, cy = w_img // 2, h_img // 2
            recorte = frame_bgr[cy - menor // 2 : cy + menor // 2, cx - menor // 2 : cx + menor // 2]
            return cv2.resize(recorte, (target_size, target_size), interpolation=cv2.INTER_AREA)

        centro_x = x + w / 2.0
        centro_y = y + h / 2.0
        lado = max(w, h) * (1.0 + padding_ratio)

        x1 = int(round(centro_x - lado / 2.0))
        y1 = int(round(centro_y - lado / 2.0))
        x2 = int(round(centro_x + lado / 2.0))
        y2 = int(round(centro_y + lado / 2.0))

        # Ajusta levemente a janela se o lado couber dentro da imagem (evita padding desnecessário)
        if (x2 - x1) <= w_img:
            if x1 < 0:
                x2 -= x1
                x1 = 0
            elif x2 > w_img:
                x1 -= x2 - w_img
                x2 = w_img
        if (y2 - y1) <= h_img:
            if y1 < 0:
                y2 -= y1
                y1 = 0
            elif y2 > h_img:
                y1 -= y2 - h_img
                y2 = h_img

        pad_t = max(0, -y1)
        pad_e = max(0, -x1)
        pad_b = max(0, y2 - h_img)
        pad_d = max(0, x2 - w_img)

        recorte = frame_bgr[max(0, y1) : min(h_img, y2), max(0, x1) : min(w_img, x2)]
        if recorte.size == 0:
            recorte = frame_bgr

        if pad_t > 0 or pad_b > 0 or pad_e > 0 or pad_d > 0:
            recorte = cv2.copyMakeBorder(
                recorte,
                pad_t,
                pad_b,
                pad_e,
                pad_d,
                cv2.BORDER_REPLICATE,
            )

        return cv2.resize(recorte, (target_size, target_size), interpolation=cv2.INTER_AREA)

    def _enrich_sharpness(self, df: pd.DataFrame) -> pd.DataFrame:
        sharpness_vals: list[float] = []
        for _, row in df.iterrows():
            fpath = row.get("frame_path")
            if fpath and os.path.exists(fpath):
                img = cv2.imread(fpath)
                sharpness_vals.append(self.compute_sharpness(img, row["bbox"]))
            else:
                sharpness_vals.append(0.0)
        enriched = df.copy()
        enriched["sharpness"] = sharpness_vals
        return enriched

    def _pick_diverse_rows(self, ranked_df: pd.DataFrame, max_samples: int) -> pd.DataFrame:
        """Seleciona até max_samples respeitando distância temporal mínima entre frames."""
        if ranked_df.empty or max_samples <= 0:
            return ranked_df.head(0)

        min_gap = self.settings.min_temporal_frame_gap
        selected_indices: list[Any] = []
        selected_frames: list[int] = []

        for idx, row in ranked_df.iterrows():
            f_num = int(row["frame"])
            if all(abs(f_num - prev) >= min_gap for prev in selected_frames):
                selected_indices.append(idx)
                selected_frames.append(f_num)
                if len(selected_indices) >= max_samples:
                    break

        # Fallback suave se o vídeo for muito curto e não atingir a meta com gap estrito
        if len(selected_indices) < max_samples:
            for idx in ranked_df.index:
                if idx not in selected_indices:
                    selected_indices.append(idx)
                    if len(selected_indices) >= max_samples:
                        break

        return ranked_df.loc[selected_indices]

    def _apply_soft_quality_filters(self, df: pd.DataFrame) -> pd.DataFrame:
        """Aplica filtros de tamanho de rosto, nitidez e pose frontal com fallback seguro."""
        if df.empty:
            return df

        filtered = df.copy()

        # 1. Tamanho mínimo do rosto
        face_ok = filtered[filtered["face_min_side"] >= self.settings.min_face_size_px]
        if not face_ok.empty:
            filtered = face_ok

        # 2. Pose frontal (quando Pitch/Yaw estiverem presentes no modelo)
        if "yaw" in filtered.columns and filtered["yaw"].notna().any():
            pose_ok = filtered[
                (filtered["yaw"].fillna(0.0).abs() <= self.settings.max_head_yaw_deg)
                & (filtered["pitch"].fillna(0.0).abs() <= self.settings.max_head_pitch_deg)
            ]
            if not pose_ok.empty:
                filtered = pose_ok

        # 3. Nitidez mínima (evita motion blur forte)
        if "sharpness" in filtered.columns and (filtered["sharpness"] > 0).any():
            sharp_ok = filtered[filtered["sharpness"] >= self.settings.min_laplacian_sharpness]
            if not sharp_ok.empty:
                filtered = sharp_ok

        return filtered

    def select_best_samples(
        self,
        df_timeline: pd.DataFrame,
        selected_emotion: str,
        amostras_por_nivel: int = 2,
    ) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
        """Seleciona os melhores frames por faixa de intensidade já mapeados para nivel1..nivel4."""
        if df_timeline.empty:
            return pd.DataFrame(), []

        if selected_emotion == "neutro":
            df_validado = df_timeline[
                (df_timeline["grau_neutralidade"] >= 0.70) & (df_timeline["forca_final"] < 0.25)
            ].copy()
            if df_validado.empty:
                return df_validado, []

            df_validado = self._enrich_sharpness(df_validado)
            candidates = self._apply_soft_quality_filters(df_validado)

            sharp_max = max(float(candidates["sharpness"].max()), 1.0)
            candidates["quality_score"] = (
                (candidates["grau_neutralidade"] * 0.65)
                + ((candidates["sharpness"] / sharp_max) * 0.35)
            )
            ranked = candidates.sort_values(by="quality_score", ascending=False)
            picked = self._pick_diverse_rows(ranked, amostras_por_nivel)

            selections: list[dict[str, Any]] = []
            for _, row in picked.iterrows():
                selections.append(
                    {
                        "row": row,
                        "intensity_label": "apice",
                        "difficulty_level": "nivel1",
                        "contract_intensity": "high",
                    }
                )
            return df_validado, selections

        df_validado = df_timeline[df_timeline["emocao_predita"] == selected_emotion].copy()
        if df_validado.empty:
            return df_validado, []

        df_validado = self._enrich_sharpness(df_validado)
        selections = []

        # Percorre na ordem clínica de dificuldade: nivel1 (apice) -> nivel4 (minima)
        ordered_bands = ("apice", "moderada", "sutil", "minima")
        for intensity_label in ordered_bands:
            min_val, max_val = FAIXAS_INTENSIDADE[intensity_label]
            band = df_validado[
                (df_validado["forca_final"] >= min_val) & (df_validado["forca_final"] < max_val)
            ].copy()
            if band.empty:
                continue

            band = self._apply_soft_quality_filters(band)
            mid_point = (min_val + max_val) / 2.0
            half_width = max((max_val - min_val) / 2.0, 0.01)

            center_score = 1.0 - ((band["forca_final"] - mid_point).abs() / half_width).clip(0.0, 1.0)
            sharp_max = max(float(band["sharpness"].max()), 1.0)
            sharp_score = (band["sharpness"] / sharp_max).clip(0.0, 1.0)
            pose_penalty = (
                (band["yaw"].fillna(0.0).abs() / max(self.settings.max_head_yaw_deg, 1.0)).clip(0.0, 1.0) * 0.5
                + (band["pitch"].fillna(0.0).abs() / max(self.settings.max_head_pitch_deg, 1.0)).clip(0.0, 1.0) * 0.5
            )
            pose_score = 1.0 - pose_penalty

            band["quality_score"] = (
                (center_score * 0.45)
                + (sharp_score * 0.25)
                + (band["confianca_emocao"].clip(0.0, 1.0) * 0.20)
                + (pose_score * 0.10)
            )
            ranked = band.sort_values(by="quality_score", ascending=False)
            picked = self._pick_diverse_rows(ranked, amostras_por_nivel)

            diff_level = intensity_to_difficulty(intensity_label)
            contract_intensity = intensity_to_contract_label(intensity_label)

            for _, row in picked.iterrows():
                selections.append(
                    {
                        "row": row,
                        "intensity_label": intensity_label,
                        "difficulty_level": diff_level,
                        "contract_intensity": contract_intensity,
                    }
                )

        return df_validado, selections
