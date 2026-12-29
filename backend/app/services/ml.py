"""Anomaly detection engine: Isolation Forest + Local Outlier Factor ensemble (Phase 2)."""

import logging
import threading
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.neighbors import LocalOutlierFactor
from sklearn.preprocessing import StandardScaler

from .features import FEATURES, featurize
from .utils import now_iso

log = logging.getLogger(__name__)
MODEL_NAME = "spectralog-ensemble (IsolationForest + LOF)"


class AnomalyEngine:
    def __init__(self, model_dir: str, contamination: float = 0.04, threshold: float = 0.55):
        self.model_path = Path(model_dir) / "anomaly_engine.joblib"
        self.contamination = contamination
        self.threshold = threshold
        self.scaler: StandardScaler | None = None
        self.iforest: IsolationForest | None = None
        self.lof: LocalOutlierFactor | None = None
        self.iso_range: tuple[float, float] = (0.0, 1.0)
        self.lof_range: tuple[float, float] = (0.0, 1.0)
        self.baseline: np.ndarray | None = None
        self.trained_at: str | None = None
        self.training_samples = 0
        self._lock = threading.RLock()

    @property
    def is_trained(self) -> bool:
        return self.iforest is not None

    def train(self, logs: list[dict[str, Any]]) -> dict[str, Any]:
        X = np.asarray(featurize(logs), dtype=float)
        if len(X) < 20:
            raise ValueError("Need at least 20 logs to train the anomaly engine")
        with self._lock:
            scaler = StandardScaler().fit(X)
            Xs = scaler.transform(X)
            iforest = IsolationForest(n_estimators=200, contamination=self.contamination, random_state=42).fit(Xs)
            lof = LocalOutlierFactor(n_neighbors=min(20, len(X) - 1), novelty=True,
                                     contamination=self.contamination).fit(Xs)
            iso_raw = -iforest.score_samples(Xs)
            lof_raw = -lof.score_samples(Xs)
            self.scaler, self.iforest, self.lof = scaler, iforest, lof
            self.iso_range = (float(np.percentile(iso_raw, 50)), float(np.percentile(iso_raw, 99.5)))
            self.lof_range = (float(np.percentile(lof_raw, 50)), float(np.percentile(lof_raw, 99.5)))
            self.baseline = np.median(X, axis=0)
            train_scores = 0.65 * self._norm(iso_raw, self.iso_range) + 0.35 * self._norm(lof_raw, self.lof_range)
            # calibrate the alerting threshold to the expected contamination rate of the baseline
            self.threshold = float(np.quantile(train_scores, 1 - self.contamination))
            self.trained_at = now_iso()
            self.training_samples = len(X)
            self._explainer = None
            self.save()
        return self.status()

    @staticmethod
    def _norm(raw: np.ndarray, rng: tuple[float, float]) -> np.ndarray:
        lo, hi = rng
        return np.clip((raw - lo) / max(hi - lo, 1e-9), 0.0, 1.5) / 1.5

    def score_matrix(self, X: np.ndarray) -> np.ndarray:
        """Ensemble anomaly score in [0, 1] (higher = more anomalous)."""
        with self._lock:
            if not self.is_trained:
                return np.zeros(len(X))
            Xs = self.scaler.transform(X)
            iso = self._norm(-self.iforest.score_samples(Xs), self.iso_range)
            lof = self._norm(-self.lof.score_samples(Xs), self.lof_range)
        return 0.65 * iso + 0.35 * lof

    def score(self, logs: list[dict[str, Any]], context: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        if not logs:
            return []
        X = np.asarray(featurize(logs, context), dtype=float)
        scores = self.score_matrix(X)
        return [
            {"score": float(round(s, 4)), "anomalous": bool(s >= self.threshold), "features": dict(zip(FEATURES, x))}
            for s, x in zip(scores, X.tolist())
        ]

    def save(self) -> None:
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(
            {k: getattr(self, k) for k in ("scaler", "iforest", "lof", "iso_range", "lof_range", "baseline",
                                           "trained_at", "training_samples", "threshold")},
            self.model_path,
        )

    def load(self) -> bool:
        if not self.model_path.exists():
            return False
        try:
            state = joblib.load(self.model_path)
            with self._lock:
                for k, v in state.items():
                    setattr(self, k, v)
                self._explainer = None
            return True
        except Exception as exc:  # corrupted / incompatible model file
            log.warning("Could not load model %s: %s", self.model_path, exc)
            return False

    def status(self) -> dict[str, Any]:
        return {
            "model": MODEL_NAME,
            "trained": self.is_trained,
            "trained_at": self.trained_at,
            "training_samples": self.training_samples,
            "features": FEATURES,
            "contamination": self.contamination,
            "threshold": self.threshold,
        }


_engine: AnomalyEngine | None = None


def get_engine() -> AnomalyEngine:
    global _engine
    if _engine is None:
        from ..config import get_settings

        s = get_settings()
        _engine = AnomalyEngine(s.model_dir, s.anomaly_contamination, s.anomaly_threshold)
        _engine.load()
    return _engine
