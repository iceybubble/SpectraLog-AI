"""Explainable AI: SHAP (TreeExplainer on the Isolation Forest) with a LIME-style perturbation fallback."""

import logging
from typing import Any

import numpy as np

from .features import FEATURE_DESCRIPTIONS, FEATURES, featurize
from .ml import MODEL_NAME, AnomalyEngine

log = logging.getLogger(__name__)


def _shap_values(engine: AnomalyEngine, x: np.ndarray) -> np.ndarray | None:
    try:
        import shap  # heavy import, done lazily

        explainer = getattr(engine, "_explainer", None)
        if explainer is None:
            explainer = shap.TreeExplainer(engine.iforest)
            engine._explainer = explainer
        values = explainer.shap_values(engine.scaler.transform(x.reshape(1, -1)))
        # IsolationForest output is "normality": negative SHAP pushes towards anomaly.
        return -np.asarray(values).reshape(-1)
    except Exception as exc:
        log.info("SHAP unavailable, using perturbation explainer: %s", exc)
        return None


def _perturbation_values(engine: AnomalyEngine, x: np.ndarray) -> np.ndarray:
    """Occlusion / LIME-style attribution: score drop when each feature is reset to its baseline."""
    base_score = engine.score_matrix(x.reshape(1, -1))[0]
    baseline = engine.baseline if engine.baseline is not None else np.zeros_like(x)
    perturbed = np.repeat(x.reshape(1, -1), len(x), axis=0)
    perturbed[np.arange(len(x)), np.arange(len(x))] = baseline
    return base_score - engine.score_matrix(perturbed)


def _describe(name: str, value: float, impact: float) -> str:
    base = FEATURE_DESCRIPTIONS.get(name, name)
    direction = "increased" if impact > 0 else "decreased"
    return f"{base}; this value {direction} the anomaly score."


def _display(name: str, value: float) -> str | float:
    if name in ("off_hours", "external_ip", "privileged_account", "risky_port"):
        return "yes" if value >= 0.5 else "no"
    if name == "bytes_out_log":
        return int(np.expm1(value))
    return round(float(value), 3)


def _lime_values(engine: AnomalyEngine, x: np.ndarray, samples: int = 400, seed: int = 0) -> np.ndarray:
    """LIME-style local surrogate: switch random feature subsets to the baseline, fit a weighted linear model."""
    from sklearn.linear_model import Ridge

    rng = np.random.default_rng(seed)
    baseline = np.asarray(engine.baseline, dtype=float)
    masks = rng.integers(0, 2, size=(samples, len(x)))
    masks[0] = 1
    X = np.where(masks == 1, x, baseline)
    y = engine.score_matrix(X)
    distance = 1 - masks.mean(axis=1)
    weights = np.exp(-(distance ** 2) / 0.25 ** 2)
    return Ridge(alpha=1.0).fit(masks, y, sample_weight=weights).coef_


def explain_vector(engine: AnomalyEngine, x: np.ndarray, top_k: int = 6) -> dict[str, Any]:
    score = float(engine.score_matrix(x.reshape(1, -1))[0]) if engine.is_trained else 0.0
    method = "rules"
    values = None
    if engine.is_trained:
        values = _shap_values(engine, x)
        method = "shap"
        if values is None:
            values = _perturbation_values(engine, x)
            method = "perturbation"
    if values is None:
        values = np.zeros(len(x))
    scale = float(np.max(np.abs(values))) or 1.0
    order = np.argsort(-np.abs(values))[:top_k]
    features = []
    for i in order:
        impact = float(np.clip(values[i] / scale, -1, 1))
        features.append({
            "name": FEATURES[i],
            "value": _display(FEATURES[i], x[i]),
            "impact": round(impact, 3),
            "explanation": _describe(FEATURES[i], x[i], impact),
        })
    lime = []
    if engine.is_trained:
        coef = _lime_values(engine, x)
        lime = [{"name": FEATURES[i], "weight": round(float(coef[i]), 4)}
                for i in np.argsort(-np.abs(coef))[:top_k]]
    return {"score": round(score, 4), "method": method, "features": features, "lime": lime}


def explain_logs(engine: AnomalyEngine, logs: list[dict[str, Any]], context: list[dict[str, Any]] | None = None,
                 top_k: int = 6) -> dict[str, Any]:
    """Explain the most anomalous log of a group (used for alerts)."""
    if not logs:
        return {"score": 0.0, "method": "none", "features": []}
    X = np.asarray(featurize(logs, context), dtype=float)
    scores = engine.score_matrix(X) if engine.is_trained else np.zeros(len(X))
    idx = int(np.argmax(scores))
    out = explain_vector(engine, X[idx], top_k)
    out["log_id"] = logs[idx]["id"]
    return out


def build_reasoning(alert: dict[str, Any], explanation: dict[str, Any]) -> str:
    drivers = [f["name"].replace("_", " ") for f in explanation.get("features", []) if f["impact"] > 0][:3]
    driver_text = ", ".join(drivers) if drivers else "correlated rule matches"
    return (
        f"{alert.get('title', 'Alert')} was flagged with an anomaly score of {explanation.get('score', 0):.2f} "
        f"({explanation.get('method', 'rules')} attribution). The strongest contributing signals were {driver_text}. "
        f"{len(alert.get('related_logs', []))} related log(s) were correlated into this alert."
    )


def to_api(alert: dict[str, Any], explanation: dict[str, Any]) -> dict[str, Any]:
    return {
        "alert_id": alert["id"],
        "model": f"{MODEL_NAME} / {explanation.get('method', 'rules').upper()}",
        "features": explanation.get("features", []),
        "confidence": float(alert.get("confidence") or explanation.get("score") or 0.0),
        "reasoning": build_reasoning(alert, explanation),
        "method": explanation.get("method"),
        "lime": explanation.get("lime", []),
    }


def explain_alert(repo: Any, alert: dict[str, Any], refresh: bool = False) -> dict[str, Any]:
    """XAI for a stored alert; the explanation is cached on the alert document in Elasticsearch."""
    from .ml import get_engine
    from .pipeline import recent_context

    cached = alert.get("explanation")
    if cached and not refresh:
        return to_api(alert, cached)
    logs = repo.mget("logs", alert.get("related_logs", [])[:200])
    explanation = explain_logs(get_engine(), logs, recent_context(repo, logs) if logs else None)
    repo.update("alerts", alert["id"], {"explanation": explanation})
    return to_api(alert, explanation)
