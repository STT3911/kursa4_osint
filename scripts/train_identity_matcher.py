from __future__ import annotations

import argparse
import os
import tempfile
import csv
import json
import sys
from collections import Counter
import hashlib
from pathlib import Path
from typing import Any, Literal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
from spiderfoot_integration import canonical_url
from identity_matcher import (
    FEATURE_NAMES,
    IDENTITY_MODEL_PATH,
    MODELS_DIR,
    _rule_score,
    build_identity_features,
)

try:
    import joblib
    from sklearn import __version__ as sklearn_version
    from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import (
        f1_score,
        roc_auc_score,
    )
except ImportError as exc:
    raise SystemExit(
        "Missing ML dependencies. Install requirements.txt before training: "
        f"{exc}"
    ) from exc

DEFAULT_LABELS_PATH = Path("identity_pairs.csv")

POSITIVE_VALUES = {"1", "true", "yes", "same", "same_person", "match", "тот", "да"}
NEGATIVE_VALUES = {"0", "false", "no", "different", "not_same", "mismatch", "чужой", "нет"}

def _label_to_int(value: str) -> int | None:
    normalized = (value or "").strip().lower()
    if normalized in POSITIVE_VALUES:
        return 1
    if normalized in NEGATIVE_VALUES:
        return 0
    return None

def _row_profile(row: dict[str, str]) -> dict[str, Any]:
    return {
        "user_id": row.get("user_id", ""),
        "first_name": row.get("telegram_name") or row.get("first_name", ""),
        "username": row.get("telegram_username") or row.get("username", ""),
        "bio": row.get("telegram_bio") or row.get("bio", ""),
        "links": row.get("telegram_links", ""),
    }

def _row_account(row: dict[str, str]) -> dict[str, Any]:
    return {
        "site_name": row.get("site_name", ""),
        "profile_url": row.get("profile_url", ""),
        "username": row.get("account_username") or row.get("external_username") or row.get("username", ""),
        "source": row.get("source", ""),
        "observed_username": row.get("observed_username", ""),
        "links": row.get("account_links", ""),
        "observed_profile_url": row.get("observed_profile_url", ""),
        "display_name": row.get("account_name") or row.get("display_name", ""),
        "bio": row.get("account_bio") or row.get("external_bio", ""),
        "description": row.get("description", ""),
    }

def load_labeled_pairs(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise SystemExit(
            f"Training labels file not found: {path}. "
            "Run --export-candidates first, fill the label column, then train."
        )

    rows = []
    entities = {}
    seen_pairs = set()
    valid_splits = {"train", "validation", "test"}
    with path.open("r", encoding="utf-8-sig", newline="") as file_obj:
        reader = csv.DictReader(file_obj, delimiter=";")
        for line, raw in enumerate(reader, start=2):
            label_value = (raw.get("label") or "").strip().lower()
            if not label_value:
                continue
            label = _label_to_int(label_value)
            if label is None and label_value not in {"unknown", "uncertain", "не установлено"}:
                raise ValueError(f"Row {line}: invalid label")
            profile = _row_profile(raw)
            account = _row_account(raw)
            split = (raw.get("split") or "").strip().lower()
            left = (raw.get("left_person_id") or "").strip()
            right = (raw.get("right_person_id") or "").strip()
            origin = (raw.get("origin") or "").strip().lower()
            if split not in valid_splits or not left or not right or not profile["user_id"]:
                raise ValueError(f"Row {line}: split, both person IDs and user_id are required")
            if origin not in {"controlled", "consented", "synthetic"}:
                raise ValueError(f"Row {line}: declare origin (controlled, consented or synthetic)")
            if label is not None and (left == right) != bool(label):
                raise ValueError(f"Row {line}: label conflicts with the two person IDs")
            url = canonical_url(account["profile_url"])
            if account["observed_profile_url"] and canonical_url(account["observed_profile_url"]) != url:
                raise ValueError(f"Row {line}: observed URL does not match the candidate")
            pair = (str(profile["user_id"]), url)
            if pair in seen_pairs:
                raise ValueError(f"Row {line}: duplicate pair")
            seen_pairs.add(pair)
            for entity, person in ((("telegram", pair[0]), left), (("account", url), right)):
                entry = entities.setdefault(entity, (split, person))
                if entry != (split, person):
                    raise ValueError(f"Row {line}: account crosses splits or has inconsistent person IDs")
            for person in (left, right):
                if entities.setdefault(("person", person), split) != split:
                    raise ValueError(f"Row {line}: person crosses splits")
            features = build_identity_features(profile, account)
            rows.append({"profile": profile, "account": account, "features": features,
                         "label": label, "split": split, "origin": origin})
    return rows


def export_candidates(path: Path) -> Path:
    database.init_db()
    with database.get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                p.user_id,
                p.first_name AS telegram_name,
                p.username AS telegram_username,
                COALESCE(p.bio, '') AS telegram_bio,
                s.site_name,
                s.profile_url,
                s.username AS account_username,
                s.source
            FROM profiles p
            JOIN social_accounts s ON s.user_id = p.user_id
            WHERE s.active
            ORDER BY p.user_id, s.site_name, s.source
            """
        ).fetchall()

    fieldnames = [
        "label",
        "split",
        "left_person_id",
        "right_person_id",
        "origin",
        "observed_username",
        "observed_profile_url",
        "telegram_links",
        "account_links",
        "user_id",
        "telegram_name",
        "telegram_username",
        "telegram_bio",
        "site_name",
        "profile_url",
        "account_username",
        "source",
        "account_name",
        "account_bio",
        "notes",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as file_obj:
        writer = csv.DictWriter(file_obj, fieldnames=fieldnames, delimiter=";")
        writer.writeheader()
        seen = set()
        for row in rows:
            raw = dict(row)
            key = (raw["user_id"], canonical_url(raw["profile_url"]))
            if key in seen:
                continue
            seen.add(key)
            writer.writerow(
                {
                    **raw,
                    "label": "",
                    "account_name": "",
                    "account_bio": "",
                    "notes": "",
                }
            )
    return path

def _find_optimal_threshold(y_validation: list[int], y_prob: list[float]) -> float:
    best_f1 = -1.0
    best_thresh = 0.5
    for thresh in [t / 100 for t in range(30, 80, 5)]:
        preds = [1 if p >= thresh else 0 for p in y_prob]
        f1 = f1_score(y_validation, preds, pos_label=1, zero_division=0)
        if f1 > best_f1:
            best_f1 = f1
            best_thresh = thresh
    return best_thresh

Outcome = Literal["match", "different", "abstained", "error"]

QWEN_OUTCOMES: dict[str, Outcome] = {
    "likely_same_person": "match",
    "unlikely_same_person": "different",
    "possible_same_person": "abstained",
    "insufficient_evidence": "abstained",
}


def decision_metrics(labels: list[int | None], outcomes: list[Outcome]) -> dict:
    counts = Counter(zip(labels, outcomes, strict=True))
    positive = sum(label == 1 for label in labels)
    negative = sum(label == 0 for label in labels)
    unknown = len(labels) - positive - negative
    known = positive + negative

    tp, fp = counts[1, "match"], counts[0, "match"]
    tn, fn = counts[0, "different"], counts[1, "different"]
    abstained = counts[1, "abstained"] + counts[0, "abstained"]
    errors = counts[1, "error"] + counts[0, "error"]

    def rate(numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 4) if denominator else None

    return {
        "test_pairs": len(labels),
        "known_labels": known,
        "known_same_person": positive,
        "known_different_people": negative,
        "unknown_labels": unknown,
        "refusals_known": abstained,
        "refusals_unknown": counts[None, "abstained"],
        "errors_known": errors,
        "errors_unknown": counts[None, "error"],
        "errors": errors + counts[None, "error"],
        "coverage_known": rate(tp + fp + tn + fn, known),
        "refusal_rate_known": rate(abstained, known),
        "error_rate_known": rate(errors, known),
        "unknown_decisions": {
            "match": counts[None, "match"],
            "different": counts[None, "different"],
        },
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        # Every labeled pair counts for operational recall and false-match rate.
        "false_match_rate": rate(fp, negative),
        "precision": rate(tp, tp + fp),
        "recall": rate(tp, positive),
        "f1": rate(2 * tp, positive + tp + fp),
    }


def _atomic_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w",
                                     encoding="utf-8", suffix=".tmp") as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _progress(args, report, reviewer, version):
    from config import env_first
    token = [report["data_sha256"], version, str(reviewer.model_id),
             env_first("QWEN_LOAD_IN_4BIT"), hashlib.sha256(
                 (Path(__file__).resolve().parents[1] / "qwen_identity.py").read_bytes()
             ).hexdigest()]
    signature = hashlib.sha256(json.dumps(token).encode()).hexdigest()
    progress = {"signature": signature, "completed": {}}
    if args.checkpoint and args.checkpoint.exists():
        progress = json.loads(args.checkpoint.read_text(encoding="utf-8"))
        if progress.get("signature") != signature or not isinstance(progress.get("completed"), dict):
            raise ValueError("Checkpoint does not match data/model/settings")
    return progress


def train(args: argparse.Namespace) -> dict[str, Any]:
    if args.checkpoint and (not args.compare_qwen or not args.synthetic_only
                            or args.checkpoint.suffix != ".checkpoint"
                            or (args.report and args.report.resolve() == args.checkpoint.resolve())):
        raise ValueError("Use a separate .checkpoint file with --compare-qwen --synthetic-only")
    rows = load_labeled_pairs(args.labels)
    known = [row for row in rows if row["label"] is not None]
    if len(known) < args.min_rows:
        raise ValueError(f"Need at least {args.min_rows} labeled pairs, got {len(known)}")
    split = {group: [row for row in known if row["split"] == group]
             for group in ("train", "validation", "test")}
    for name, records in split.items():
        if {row["label"] for row in records} != {0, 1}:
            raise ValueError(f"The {name} split must contain both labels")
    test = [row for row in rows if row["split"] == "test"]
    if not args.synthetic_only and any(row["origin"] == "synthetic" for row in rows):
        raise ValueError("Run synthetic fixtures separately with --synthetic-only")
    if args.synthetic_only and any(row["origin"] != "synthetic" for row in rows):
        raise ValueError("Synthetic-only run requires all rows to be marked synthetic")

    def vectors(records):
        return [[row["features"][name] for name in FEATURE_NAMES] for row in records]

    y_train = [row["label"] for row in split["train"]]
    y_validation = [row["label"] for row in split["validation"]]
    y_test = [row["label"] for row in test]

    if args.classifier == "random_forest":
        base_model = RandomForestClassifier(
            n_estimators=300,
            min_samples_leaf=2,
            max_features="sqrt",
            class_weight="balanced",
            random_state=args.random_state,
        )
        classifier_name = "RandomForestClassifier"
    elif args.classifier == "gradient_boosting":
        base_model = GradientBoostingClassifier(
            n_estimators=200,
            learning_rate=0.08,
            max_depth=4,
            subsample=0.8,
            random_state=args.random_state,
        )
        classifier_name = "GradientBoostingClassifier"
    else:
        base_model = LogisticRegression(
            max_iter=2000,
            C=1.0,
            class_weight="balanced",
            solver="lbfgs",
            random_state=args.random_state,
        )
        classifier_name = "LogisticRegression"

    model = base_model.fit(vectors(split["train"]), y_train)
    validation_scores = model.predict_proba(vectors(split["validation"]))[:, 1]
    threshold = _find_optimal_threshold(y_validation, validation_scores)
    test_scores = model.predict_proba(vectors(test))[:, 1]
    learned: list[Outcome] = ["match" if score >= threshold else "different" for score in test_scores]
    rules: list[Outcome] = []
    for row in test:
        score = _rule_score(row["features"])
        rules.append("match" if score >= .75 else "abstained" if score >= .55 else "different")
    cases = [
        {"pair": index, "label": label, "rules": rule, "trained": prediction}
        for index, (label, rule, prediction) in enumerate(zip(y_test, rules, learned, strict=True), 1)
    ]
    report = {
        "report_version": 2,
        "sklearn_version": sklearn_version,
        "data_sha256": hashlib.sha256(args.labels.read_bytes()).hexdigest(),
        "synthetic_only": args.synthetic_only,
        "classifier": classifier_name, "feature_names": FEATURE_NAMES,
        "rows_total": len(rows), "random_state": args.random_state,
        "split_sizes_known": {name: len(records) for name, records in split.items()},
        "class_distribution": dict(Counter(row["label"] for row in known)),
        "threshold_from_validation": threshold,
        "methods": {"rules": decision_metrics(y_test, rules),
                    "trained": decision_metrics(y_test, learned)},
        "cases": cases,
        "trained_roc_auc": float(roc_auc_score(
            [label for label in y_test if label is not None],
            [score for label, score in zip(y_test, test_scores) if label is not None])),
    }
    if args.compare_qwen:
        import time
        from qwen_identity import PROMPT_VERSION, get_reviewer
        reviewer = get_reviewer()
        output: list[Outcome] = []
        seconds, runtime = [], []
        progress = _progress(args, report, reviewer, PROMPT_VERSION)
        for row, case in zip(test, cases, strict=True):
            key = str(case["pair"])
            cached = progress["completed"].get(key)
            if cached:
                verdict = cached["verdict"]
                case.update(qwen_verdict=verdict, qwen=QWEN_OUTCOMES[verdict])
                output.append(case["qwen"])
                runtime.append(cached["runtime"])
                seconds.append(cached["seconds"])
                continue
            start = time.perf_counter()
            try:
                result = reviewer.review(row["profile"], row["account"])
                verdict = result["verdict"]
                outcome = QWEN_OUTCOMES[verdict]
                measurement = result.get("runtime")
            except Exception as exc:
                outcome = "error"
                measurement = None
                case["qwen_error_type"] = type(exc).__name__
            else:
                case["qwen_verdict"] = verdict
            case["qwen"] = outcome
            output.append(outcome)
            runtime.append(measurement)
            seconds.append(round(time.perf_counter() - start, 3))

            if args.checkpoint:
                if outcome != "error":
                    progress["completed"][key] = dict(verdict=verdict, runtime=measurement,
                                                       seconds=seconds[-1])
                    _atomic_json(args.checkpoint, progress)
                print(f"Qwen {key}/{len(test)}: {outcome}, {seconds[-1]}s", file=sys.stderr, flush=True)

        corrections = {"qwen_corrected_rules": [], "rules_corrected_qwen": []}
        for case in cases:
            label = case["label"]
            if label is None or {case["rules"], case["qwen"]} != {"match", "different"}:
                continue
            expected = "match" if label == 1 else "different"
            key = "qwen_corrected_rules" if case["qwen"] == expected else "rules_corrected_qwen"
            corrections[key].append(case["pair"])

        report["methods"]["qwen"] = {
            **decision_metrics(y_test, output),
            "model": Path(reviewer.model_id).name, "prompt_version": PROMPT_VERSION,
            "first_pair_seconds": seconds[0], "subsequent_pair_seconds": seconds[1:],
            "runtime_by_pair": runtime,
            "errors_comparison": corrections,
        }
    if not args.synthetic_only and args.save_model:
        MODELS_DIR.mkdir(exist_ok=True)
        joblib.dump({"model": model, "sklearn_version": sklearn_version,
                     "feature_names": FEATURE_NAMES, "feature_schema_version": 3,
                     "classifier": classifier_name, "decision_threshold": threshold},
                    IDENTITY_MODEL_PATH)
    if args.report:
        _atomic_json(args.report, report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train same-person identity matcher.")
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS_PATH)
    parser.add_argument("--export-candidates", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--synthetic-only", action="store_true")
    parser.add_argument("--compare-qwen", action="store_true")
    parser.add_argument("--checkpoint", type=Path, help="Resume a synthetic Qwen run (.checkpoint)")
    parser.add_argument("--save-model", action="store_true")
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument("--min-rows", type=int, default=20)
    parser.add_argument(
        "--classifier",
        choices=("logistic_regression", "random_forest", "gradient_boosting"),
        default="gradient_boosting",
    )
    return parser

def main() -> int:
    args = build_parser().parse_args()
    if args.export_candidates:
        path = export_candidates(args.export_candidates)
        print(f"Identity matching candidates exported: {path}")
        print("Fill label, split, origin and both person IDs. See docs/coursework_ai_plan.md.")
        return 0

    try:
        report = train(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
