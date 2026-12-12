"""Two-stage, offline assessment. Do not mix the example with participant data."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sklearn import __version__ as sklearn_version
from sklearn.linear_model import LogisticRegression

from identity_matcher import FEATURE_NAMES, _rule_score, build_identity_features, evidence_gap
from model_lab import BASE, HOLDOUT, raw_rows
from scripts.train_identity_matcher import (QWEN_OUTCOMES, _row_account, _row_profile,
                                            decision_metrics, load_labeled_pairs)
from spiderfoot_integration import canonical_url

OBS = ("pair_id", "origin", "user_id", "telegram_name", "telegram_username", "telegram_bio",
       "telegram_links", "site_name", "observed_profile_url", "observed_username",
       "account_name", "account_bio", "source")
TRUTH = ("pair_id", "left_person_id", "right_person_id", "label", "basis")
RUNS = {
    4: ("holdout_predictions.json", "ee8807920c553075a9c121789340a62f0b00ff620bdca4642e2b0bb06577de16"),
    5: ("holdout_predictions_v5.json", "594a1647cc0e76ac927872b4aef0e62ed98d78b777e9c02f0c410c0185ac2d3d"),
}
BASE_HASH = "b2674190f6ce46ade9e353eac73c7030cd790820caa9048ba7a063a6d0896098"
EXAMPLE_HASH = "50842429c830cd49ca83da92d4dccb98c29c4ce520ea7cee100e3b510b29c596"
LABELS = {"1": 1, "0": 0, "unknown": None}
OUTCOMES = {"match", "different", "abstained", "error"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def example_rows():
    if digest(HOLDOUT) != EXAMPLE_HASH:
        raise ValueError("Изменён контрольный набор примеров.")
    return [dict(row, pair_id=f"p{i:03}", basis="scenario")
            for i, row in enumerate(raw_rows(HOLDOUT), 1)]


def csv_bytes(rows, fields):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fields, delimiter=";", extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def prepare(folder, demo=False):
    rows = example_rows() if demo else []
    folder.mkdir(parents=True, exist_ok=False)
    for name, fields in (("observations.csv", OBS), ("truth.csv", TRUTH)):
        with (folder / name).open("xb") as out:
            out.write(csv_bytes(rows, fields))


def read_table(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";", strict=True)
        if tuple(reader.fieldnames or ()) != fields:
            raise ValueError(f"{path.name}: проверьте заголовок и разделитель.")
        rows = {}
        for n, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f"{path.name}: неверное число столбцов в строке {n}.")
            item = {key: value.strip() for key, value in row.items()}
            key = item["pair_id"]
            if not re.fullmatch(r"p[0-9]{3,8}", key) or key in rows:
                raise ValueError(f"{path.name}: неверный или повторный код пары в строке {n}.")
            rows[key] = item
    if not rows:
        raise ValueError(f"{path.name}: заполните таблицу.")
    return rows


def observations(folder):
    if digest(BASE) != BASE_HASH:
        raise ValueError("Изменён исходный набор для обучения.")
    rows = read_table(folder / "observations.csv", OBS)
    origins = {row["origin"] for row in rows.values()}
    if len(origins) != 1 or not origins <= {"synthetic", "controlled", "consented"}:
        raise ValueError("Для каждого источника данных нужен отдельный опыт.")
    origin = origins.pop()
    if origin == "synthetic":
        expected = {r["pair_id"]: {k: r[k].strip() for k in OBS} for r in example_rows()}
        if rows != expected:
            raise ValueError("Данные примера изменены.")
    base = raw_rows(BASE)
    if origin != "synthetic":
        base.extend(example_rows())
    people = {r["user_id"] for r in base}
    urls = {canonical_url(r["profile_url"]) for r in base}
    for key, row in rows.items():
        uid = row["user_id"]
        url = canonical_url(row["observed_profile_url"])
        if not uid or not url or uid in people or url in urls:
            raise ValueError(f"{key}: нет кода или URL, либо профиль уже использован.")
        if not row["site_name"] or not row["source"] or (
                origin != "synthetic" and row["source"].casefold() == "synthetic"):
            raise ValueError(f"{key}: проверьте площадку и источник наблюдения.")
        people.add(uid)
        urls.add(url)
    return rows, origin


def classify(score, low, high):
    return "match" if score >= high else "different" if score < low else "abstained"


def predict(folder, with_qwen=False):
    dest = folder / "predictions.json"
    if dest.exists():
        raise FileExistsError("Прогноз уже сохранён.")
    source = folder / "observations.csv"
    checksum = digest(source)
    rows, origin = observations(folder)
    train = [r for r in load_labeled_pairs(BASE) if r["split"] == "train" and r["label"] is not None]
    x = [[r["features"][k] for k in FEATURE_NAMES] for r in train]
    model = LogisticRegression(max_iter=2000, class_weight="balanced", random_state=42)
    model.fit(x, [r["label"] for r in train])
    results = {}
    meta = {"version": 1, "origin": origin, "observations_sha256": checksum,
            "train_sha256": BASE_HASH, "sklearn": sklearn_version, "train_pairs": len(x)}
    if with_qwen:
        from qwen_identity import get_reviewer, PROMPT_VERSION
        reviewer = get_reviewer()
        meta["prompt_version"] = PROMPT_VERSION
        meta["model"] = Path(reviewer.model_id).name
    for i, (key, row) in enumerate(rows.items(), 1):
        left = _row_profile(row)
        right = _row_account(dict(row, profile_url=row["observed_profile_url"]))
        features = build_identity_features(left, right)
        missing = bool(evidence_gap(left, right))
        score = model.predict_proba([[features[k] for k in FEATURE_NAMES]])[0, 1]
        a, b = left["username"].casefold(), right["observed_username"].casefold()
        item = {"nickname": ("match" if a == b else "different") if a and b else "abstained",
                "rules": classify(_rule_score(features), .55, .75),
                "logistic": "abstained" if missing else classify(score, .35, .65)}
        if with_qwen:
            started = time.perf_counter()
            try:
                item["qwen"] = QWEN_OUTCOMES[reviewer.review(left, right)["verdict"]]
            except Exception as exc:
                item["qwen"] = "error"
                print(f"Qwen {i}: {type(exc).__name__}", file=sys.stderr)
            print(f"Qwen {i}/{len(rows)} {item['qwen']} {time.perf_counter()-started:.1f}s",
                  file=sys.stderr, flush=True)
        results[key] = item
    if checksum != digest(source):
        raise ValueError("Наблюдения изменились во время прогона.")
    with dest.open("x", encoding="utf-8", newline="\n") as out:
        json.dump({"protocol": meta, "predictions": results}, out, indent=2)
    return digest(dest)


def references(folder, rows, origin):
    truth = read_table(folder / "truth.csv", TRUTH)
    if truth.keys() != rows.keys():
        raise ValueError("Коды пар в эталонах и наблюдениях различаются.")
    if origin == "synthetic":
        if truth != {r["pair_id"]: {k: r[k] for k in TRUTH} for r in example_rows()}:
            raise ValueError("Метки примера изменены.")
    base_ids = {r[k] for r in raw_rows(BASE) for k in ("left_person_id", "right_person_id")}
    if origin != "synthetic":
        base_ids.update(r[k] for r in example_rows() for k in ("left_person_id", "right_person_id"))
    seen = set(base_ids)
    labels = []
    for key in rows:
        rec = truth[key]
        a, b = rec["left_person_id"], rec["right_person_id"]
        if not a or not b or {a, b} & seen:
            raise ValueError(f"{key}: нет кода участника или участник использован повторно.")
        seen.update((a, b))
        if rec["label"] not in LABELS:
            raise ValueError(f"{key}: заполните метку 1, 0 или unknown.")
        label = LABELS[rec["label"]]
        if (a == b) != (label == 1):
            raise ValueError(f"{key}: проверьте соответствие метки кодам участников.")
        basis = "scenario" if origin == "synthetic" else (
            "unresolved" if label is None else {"controlled": "control", "consented": "confirmation"}[origin])
        if rec["basis"] != basis:
            raise ValueError(f"{key}: отсутствует подходящее основание эталона.")
        labels.append(label)
    if not {0, 1} <= set(labels):
        raise ValueError("В тесте нужны и положительные, и отрицательные пары.")
    return labels


def proportion(successes, total):
    from scipy.stats import binomtest

    if not total:
        return None
    ci = binomtest(successes, total).proportion_ci(confidence_level=.95, method="wilson")
    return {"count": successes, "total": total, "rate": round(successes / total, 4),
            "wilson95": [round(max(0., ci.low), 4), round(min(1., ci.high), 4)]}


def summarize(labels, predictions):
    output = {}
    for method in predictions[0]:
        outcomes = [p[method] for p in predictions]
        stats = decision_metrics(labels, outcomes)
        decided = sum(stats[key] for key in ("tp", "fp", "tn", "fn"))
        stats["estimates"] = {
            "coverage": proportion(decided, stats["known_labels"]),
            "precision": proportion(stats["tp"], stats["tp"] + stats["fp"]),
            "recall": proportion(stats["tp"], stats["known_same_person"]),
            "false_matches": proportion(stats["fp"], stats["known_different_people"]),
            "accuracy_on_decided": proportion(stats["tp"] + stats["tn"], decided),
        }
        output[method] = stats
    return output


def assess(folder, expected):
    path = folder / "predictions.json"
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("Прогнозы не совпадают с зафиксированной контрольной суммой.")
    source = folder / "observations.csv"
    truth = folder / "truth.csv"
    obs_hash, truth_hash = digest(source), digest(truth)
    rows, origin = observations(folder)
    labels = references(folder, rows, origin)
    if obs_hash != digest(source) or truth_hash != digest(truth):
        raise ValueError("Исходные файлы изменились во время сверки.")
    return evaluate_run(payload, rows, origin, labels, obs_hash, truth_hash)


def bundled_report(version=4):
    """Rebuild the public example using only tracked synthetic data."""
    data = example_rows()
    rows = {r["pair_id"]: r for r in data}
    if version not in RUNS:
        raise ValueError("Нет сохранённого прогона для этой версии.")
    name, expected = RUNS[version]
    payload = (ROOT / "docs" / name).read_bytes()
    if (hashlib.sha256(payload).hexdigest() != expected
            or json.loads(payload)["protocol"]["prompt_version"] != version):
        raise ValueError("Изменены решения методов или версия проверки.")
    return evaluate_run(payload, rows, "synthetic", [LABELS[r["label"]] for r in data],
                        hashlib.sha256(csv_bytes(data, OBS)).hexdigest(),
                        hashlib.sha256(csv_bytes(data, TRUTH)).hexdigest())


def evaluate_run(payload, rows, origin, labels, obs_hash, truth_hash):
    saved = json.loads(payload)
    protocol, predictions = saved["protocol"], saved["predictions"]
    if (protocol["version"] != 1 or protocol["train_sha256"] != BASE_HASH
            or protocol["origin"] != origin or predictions.keys() != rows.keys()
            or protocol["observations_sha256"] != obs_hash):
        raise ValueError("Прогнозы относятся к другой выборке или версии протокола.")
    methods = {"nickname", "rules", "logistic"}
    if "prompt_version" in protocol:
        methods.add("qwen")
    for item in predictions.values():
        if set(item) != methods or not set(item.values()) <= OUTCOMES:
            raise ValueError("Неполный набор методов или недопустимое решение.")
    gaps = sum(bool(evidence_gap(_row_profile(r), _row_account(r))) for r in rows.values())
    observed = sum(bool(r["observed_username"]) for r in rows.values())
    return {"version": 1, "origin": origin, "pairs": len(rows),
            "prompt_version": protocol.get("prompt_version"),
            "observed_usernames": observed, "insufficient_inputs": gaps,
            "known": sum(label is not None for label in labels),
            "predictions_sha256": hashlib.sha256(payload).hexdigest(), "truth_sha256": truth_hash,
            "methods": summarize(labels, [predictions[key] for key in rows])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "predict", "score"))
    parser.add_argument("--example", action="store_true", help="Use only the bundled 16 synthetic cases")
    parser.add_argument("--study", default="study", help="Local study name within private_eval")
    parser.add_argument("--qwen", action="store_true", help="Include the local Qwen reviewer in predict")
    parser.add_argument("--sha256", help="Digest printed after predict, required for score")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,40}", args.study) or args.study == "example":
        parser.error("Use a short lowercase study ID, e.g. group1")
    if args.example and args.study != "study":
        parser.error("Use --example or --study, not both")
    if (args.qwen and args.action != "predict") or (args.action == "score") != bool(args.sha256):
        parser.error("Use --qwen only with predict and --sha256 only with score")
    folder = ROOT / "private_eval" / ("example" if args.example else args.study)
    try:
        if args.action == "init":
            prepare(folder, args.example)
            print(folder)
            return
        _, origin = observations(folder)
        if args.example != (origin == "synthetic"):
            raise ValueError("Проверьте режим опыта и происхождение наблюдений.")
        if args.action == "predict":
            print(predict(folder, args.qwen))
            return
        report = assess(folder, args.sha256)
        with (folder / "summary.json").open("x", encoding="utf-8", newline="\n") as out:
            json.dump(report, out, indent=2)
        print(json.dumps(report, indent=2))
    except FileExistsError:
        parser.error("Данные уже существуют. Для нового опыта используйте другое имя --study.")
    except (OSError, UnicodeError, csv.Error, KeyError, TypeError, AttributeError, json.JSONDecodeError):
        parser.error("Не удалось прочитать или сохранить файлы опыта. Проверьте каталог и формат.")
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
