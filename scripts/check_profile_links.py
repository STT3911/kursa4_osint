"""Offline regression checks. Optional inference uses only synthetic snapshots."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qwen_identity import (PROMPT_VERSION, QwenResponseError, build_response_parser,
                           evidence_schema, get_reviewer, record, validate_response)

PROFILE = "https://profiles.example/@cedar-team"
BIO = "Maintainer of CedarMap. Python developer."
MATCH = "likely_same_person"
UNKNOWN = "insufficient_evidence"


def pair(url=PROFILE):
    return ({"first_name": "Alex Example", "username": "alex_example", "bio": BIO, "links": url},
            {"display_name": "Alex Example", "observed_username": "cedar-team", "bio": BIO,
             "observed_profile_url": url})


def response():
    return {"verdict": MATCH, "matches": [
        {"left_field": "bio", "left_quote": BIO, "right_field": "bio", "right_quote": BIO,
         "reason": "Identical named project."}], "contradictions": []}


def checks():
    cases = [
        ("direct", PROFILE, PROFILE, "cedar-team", MATCH),
        ("host case", PROFILE, "https://PROFILES.example/@cedar-team/", "cedar-team", MATCH),
        ("user route", "https://site.example/users/cedar-team", "https://site.example/users/cedar-team",
         "cedar-team", MATCH),
        ("no observation", PROFILE, "", "cedar-team", UNKNOWN),
        ("no observed login", PROFILE, PROFILE, "", UNKNOWN),
        ("different login", PROFILE, PROFILE, "other-team", UNKNOWN),
        ("different path case", PROFILE.replace("cedar", "Cedar"), PROFILE, "cedar-team", UNKNOWN),
        ("different host", PROFILE, "https://profiles.example.org/@cedar-team", "cedar-team", UNKNOWN),
        ("redirect", "https://site.example/redirect?next=" + PROFILE, PROFILE, "cedar-team", UNKNOWN),
        ("missing link", "", PROFILE, "cedar-team", UNKNOWN),
        ("fragment", PROFILE + "#other", PROFILE, "cedar-team", UNKNOWN),
        ("github", "https://github.com/Cedar-team", "https://github.com/cedar-team/", "cedar-team", MATCH),
    ]
    for name, link, observed, username, expected in cases:
        left, right = pair(link)
        right["observed_username"] = username
        actual = validate_response(json.dumps(response()), record(left, telegram=True),
                                   record(right), observed_url=observed)["verdict"]
        if actual != expected:
            raise AssertionError(f"{name}: expected {expected}, got {actual}")
    return len(cases)


def check_tokenizer():
    """Replay valid token sequences through the installed decoder, without model weights."""
    import torch
    from transformers import AutoTokenizer
    from lmformatenforcer.integrations.transformers import (
        build_token_enforcer_tokenizer_data, build_transformers_prefix_allowed_tokens_fn)
    from scripts.holdout import example_rows
    from scripts.train_identity_matcher import _row_profile, _row_account

    tokenizer = AutoTokenizer.from_pretrained(get_reviewer().model_id, local_files_only=True,
                                              trust_remote_code=False)
    tokens = build_token_enforcer_tokenizer_data(tokenizer)
    cases = [pair()] + [(_row_profile(row), _row_account(row)) for row in example_rows()]
    for idx, (profile, account) in enumerate(cases):
        a, b = record(profile, telegram=True), record(account)
        parser = build_response_parser(json.dumps([a, b], ensure_ascii=False), schema=evidence_schema(a, b))
        allowed = build_transformers_prefix_allowed_tokens_fn(tokens, parser)
        obj = response()
        if idx:
            obj["verdict"] = UNKNOWN
            obj["matches"] = []
            if min(len(a["name"].strip()), len(b["name"].strip())) >= 3:
                obj["matches"].append(dict(left_field="name", right_field="name", left_quote=a["name"],
                                           right_quote=b["name"], reason="Control"))
        text = json.dumps(obj, ensure_ascii=False)
        validate_response(text, a, b, observed_url=account["observed_profile_url"])
        prefix = [tokenizer.eos_token_id]
        for j, token in enumerate([*tokenizer.encode(text, add_special_tokens=False), tokenizer.eos_token_id]):
            if token not in allowed(0, torch.tensor(prefix)):
                raise AssertionError(f"Case {idx}: blocked token at position {j}")
            prefix.append(token)
    return len(cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qwen", action="store_true", help="Run the same two snapshots with and without a link")
    parser.add_argument("--tokenizer", action="store_true", help="Exercise the local tokenizer without weights")
    args = parser.parse_args()
    print(f"Validator v{PROMPT_VERSION}: {checks()} checks passed (fixed JSON, no model).", flush=True)
    if args.tokenizer:
        print(f"Tokenizer: {check_tokenizer()} sequences passed (no generation).", flush=True)
    if not args.qwen:
        return 0
    reviewer = get_reviewer()
    failed = False
    for name, link in (("direct", PROFILE), ("no_link", "")):
        left, right = pair()
        left["links"] = link
        try:
            result = reviewer.review(left, right)
        except QwenResponseError as error:
            print(f"{name}: {error}", file=sys.stderr)
            failed = True
            continue
        print(json.dumps({"case": name, "verdict": result["verdict"],
                          "direct_link": bool(result.get("verified_profile_link")),
                          "runtime": result.get("runtime")}), flush=True)
        if not link and result["verdict"] == MATCH:
            raise AssertionError("Unexpected strong match without a direct reference")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
