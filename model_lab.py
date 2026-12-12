"""Offline, synthetic evaluation. No training on the test or production database."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, roc_curve
from sklearn.neighbors import KNeighborsClassifier

from identity_matcher import FEATURE_NAMES, evidence_gap
from scripts.train_identity_matcher import decision_metrics, load_labeled_pairs

DATA = Path(__file__).parent / "tests" / "fixtures"
BASE = DATA / "identity_extended_synthetic.csv"
HOLDOUT = DATA / "identity_challenge.csv"
METHODS = ("LogisticRegression", "RandomForest", "GradientBoosting", "KNN")


def benchmark_rows(challenge=True):
    base = load_labeled_pairs(BASE)
    rows = [r for r in base if r["split"] == "train" and r["label"] is not None]
    test = load_labeled_pairs(HOLDOUT) if challenge else [r for r in base if r["split"] == "test"]
    if any(r["origin"] != "synthetic" for r in base + test) or any(
            r["split"] != "test" for r in test):
        raise ValueError("Only synthetic test examples are allowed")
    if challenge:
        for key in ("user_id", "profile_url", "left_person_id", "right_person_id", "scenario"):
            if {r[key] for r in raw_rows(BASE)} & {r[key] for r in raw_rows(HOLDOUT)}:
                raise ValueError(f"Challenge overlaps baseline: {key}")
    if (len(rows) < 5 or {r["label"] for r in rows} != {0, 1}
            or not {0, 1} <= {r["label"] for r in test}):
        raise ValueError("Both classes are required for training and ROC analysis")
    return rows, test


def raw_rows(path):
    import csv
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter=";"))


def fit(challenge, features):
    if not features or not set(features) <= set(FEATURE_NAMES):
        raise ValueError("Choose at least one valid feature")
    train, test = benchmark_rows(challenge)
    def matrix(rows):
        return np.array([[r["features"][k] for k in features] for r in rows])

    x, z = matrix(train), matrix(test)
    y = [r["label"] for r in train]
    models = [LogisticRegression(max_iter=2000, class_weight="balanced", random_state=42),
              RandomForestClassifier(n_estimators=300, min_samples_leaf=2, max_features="sqrt",
                                     class_weight="balanced", random_state=42),
              GradientBoostingClassifier(n_estimators=200, learning_rate=.08, max_depth=4,
                                         subsample=.8, random_state=42),
              KNeighborsClassifier(n_neighbors=5, algorithm="kd_tree")]
    results = {}
    for name, model in zip(METHODS, models, strict=True):
        model.fit(x, y)
        scores = model.predict_proba(z)[:, 1]
        # Replace one feature at a time with the training mean, holding the others fixed.
        effects = []
        for j in range(len(features)):
            perturbed = z.copy()
            perturbed[:, j] = x[:, j].mean()
            effects.append(scores - model.predict_proba(perturbed)[:, 1])
        results[name] = (scores, np.array(effects).T)
    return test, results


def evaluate(challenge=True, features=FEATURE_NAMES, low=.35, high=.65, guard=True, fitted=None):
    if not 0 <= low <= high <= 1:
        raise ValueError("Invalid thresholds")
    test, models = fitted or fit(challenge, features)
    labels = [r["label"] for r in test]
    cases = [{"pair": i, "label": r["label"], "gap": evidence_gap(r["profile"], r["account"])}
             for i, r in enumerate(test, 1)]
    known = np.array([label is not None for label in labels])
    y = [label for label in labels if label is not None]
    metrics, curves = {}, {}
    for name, (scores, _) in models.items():
        outcomes = []
        for case, score in zip(cases, scores, strict=True):
            outcome = ("abstained" if guard and case["gap"] else "match" if score >= high else
                       "different" if score < low else "abstained")
            case[name] = outcome
            outcomes.append(outcome)
        metrics[name] = decision_metrics(labels, outcomes)
        metrics[name]["auc"] = round(float(roc_auc_score(y, scores[known])), 4)
        fpr, tpr, _ = roc_curve(y, scores[known])
        curves[name] = (fpr, tpr)
    target = HOLDOUT if challenge else BASE
    return {"synthetic_only": True, "data_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "train_sha256": hashlib.sha256(BASE.read_bytes()).hexdigest(),
            "rows_total": len(test), "methods": metrics, "cases": cases,
            "lab": {"low": low, "high": high, "guard": guard, "features": list(features),
                    "test": target.name}}, curves


if __name__ == "__main__":
    import json
    print(json.dumps(evaluate()[0], ensure_ascii=False, indent=2))
