"""Compare search rankings on a JSON file of adjudicated queries."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nlp_search_engine import NLPSearchEngine


def scores(results: list[dict], relevant: set[int], k: int) -> dict[str, float]:
    hits = [int(int(row["user_id"]) in relevant) for row in results[:k]]
    dcg = sum(hit / math.log2(rank + 2) for rank, hit in enumerate(hits))
    ideal = sum(1 / math.log2(rank + 2) for rank in range(min(k, len(relevant))))
    return {"precision": sum(hits) / k, "ndcg": dcg / ideal if ideal else 0.0}


def evaluate(cases: list[dict], engine: NLPSearchEngine, k: int) -> dict:
    if not cases or k < 1:
        raise ValueError("Provide at least one query and a positive cutoff.")
    results = {"baseline": [], "hybrid": []}
    backends = set()
    for case in cases:
        query, relevant = case["query"].strip(), {int(value) for value in case["relevant_ids"]}
        if not query or not relevant:
            raise ValueError("Each query requires text and at least one relevant ID.")
        ranking = engine.compare_search_modes(query, top_k=k)
        backends.add(ranking["backend"])
        for mode, metrics in results.items():
            metrics.append(scores(ranking[mode], relevant, k))
    return {"queries": len(cases), "k": k, "backends": sorted(backends),
            "rankings": {name: {key: round(mean(row[key] for row in rows), 4)
                                for key in ("precision", "ndcg")}
                         for name, rows in results.items()}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, help='JSON array of {query, relevant_ids}')
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8-sig"))
    print(json.dumps(evaluate(cases, NLPSearchEngine(), args.k), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
