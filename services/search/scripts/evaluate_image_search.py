"""Score labelled image retrieval, or query an existing harness snapshot."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from image_search_harness import (
    TOKEN_ENV, HarnessError, SiglipProfile, embed, fingerprint, load_json,
    load_profile, load_snapshot, qwen_messages, rank, text_tokens, valid_relative_path,
)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Asset(Record):
    path: str
    deck: str = Field(min_length=1)
    slide: int = Field(ge=1)
    scope: Literal["graphics", "slide_images"]
    split: Literal["development", "held_out"]
    equivalent: str = Field(min_length=1)


class Case(Record):
    id: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=4096)
    language: str = Field(min_length=1)
    query_type: str = Field(min_length=1)
    scope: Literal["graphics", "slide_images"]
    split: Literal["development", "held_out"]
    relevant: list[str] = Field(min_length=1)


class Suite(Record):
    version: Literal[1]
    assets: list[Asset] = Field(min_length=1)
    cases: list[Case] = Field(min_length=1)

    @model_validator(mode="after")
    def consistent(self) -> Suite:
        assets = {asset.path: asset for asset in self.assets}
        if len(assets) != len(self.assets) or any(not valid_relative_path(p) for p in assets):
            raise ValueError("asset paths must be unique portable relative paths")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("case IDs must be unique")
        for field in ("deck", "equivalent"):
            splits: dict[str, str] = {}
            for asset in self.assets:
                key = getattr(asset, field)
                if key in splits and splits[key] != asset.split:
                    raise ValueError(f"{field} crosses development and held-out splits")
                splits[key] = asset.split
        for case in self.cases:
            if not case.query.strip() or len(set(case.relevant)) != len(case.relevant):
                raise ValueError("queries must be nonblank and labels unique")
            if any(p not in assets or (assets[p].scope, assets[p].split) !=
                   (case.scope, case.split) for p in case.relevant):
                raise ValueError("relevant assets must belong to the case scope and split")
        return self


class Outcome(Record):
    case_id: str
    paths: list[str] = Field(default_factory=list)
    error: Literal["inference_failed", "timeout", "unavailable"] | None = None
    seconds: float = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def consistent(self) -> Outcome:
        if self.error and self.paths:
            raise ValueError("a failed query cannot also return results")
        return self


def score(suite: Suite, outcomes: list[Outcome], split: str) -> dict[str, Any]:
    cases = [case for case in suite.cases if case.split == split]
    if not cases:
        raise ValueError("the selected split has no labelled cases")
    by_id = {outcome.case_id: outcome for outcome in outcomes}
    if len(by_id) != len(outcomes) or set(by_id) != {case.id for case in cases}:
        raise ValueError("provide exactly one outcome, including failures, per selected case")
    assets = {asset.path: asset for asset in suite.assets}
    groups: dict[str, list[dict[str, Any]]] = {}
    rows = []
    for case in cases:
        outcome = by_id[case.id]
        expected = {assets[path].equivalent for path in case.relevant}
        retrieved: list[str] = []
        for path in outcome.paths:
            asset = assets.get(path)
            if asset is None or (asset.scope, asset.split) != (case.scope, case.split):
                raise ValueError("rankings contain an unknown asset or the wrong scope or split")
            if asset.equivalent not in retrieved:
                retrieved.append(asset.equivalent)
        first = next((i for i, key in enumerate(retrieved[:10], 1) if key in expected), None)
        row = {"case_id": case.id, "recall_at_5": len(set(retrieved[:5]) & expected) / len(expected),
               "mrr_at_10": 1 / first if first else 0.0, "error": outcome.error,
               "seconds": outcome.seconds}
        rows.append(row)
        for name in ("all", f"scope:{case.scope}", f"language:{case.language}",
                     f"type:{case.query_type}", f"scope_type:{case.scope}:{case.query_type}"):
            groups.setdefault(name, []).append(row)
    metrics = {}
    for name, entries in groups.items():
        metrics[name] = {"queries": len(entries),
                         "failures": sum(row["error"] is not None for row in entries),
                         "timeouts": sum(row["error"] == "timeout" for row in entries),
                         "recall_at_5": math.fsum(float(row["recall_at_5"]) for row in entries) / len(entries),
                         "mrr_at_10": math.fsum(float(row["mrr_at_10"]) for row in entries) / len(entries)}
    return {"split": split, "metrics": metrics, "cases": rows}


async def evaluate(options: argparse.Namespace, suite: Suite) -> dict[str, Any]:
    profile = load_profile(options.profile)
    records = load_snapshot(options.index, profile)
    assets = {asset.path: asset for asset in suite.assets}
    # Every alias needs provenance, even when it is not a positive relevance label.
    indexed: set[str] = set()
    for record in records:
        if any(path not in assets for path in record.paths):
            raise ValueError("snapshot contains an unlabelled asset")
        identities = {(assets[p].scope, assets[p].split, assets[p].equivalent) for p in record.paths}
        if len(identities) != 1:
            raise ValueError("byte-identical aliases disagree on scope, split or equivalence")
        indexed.update(record.paths)
    selected = [case for case in suite.cases if case.split == options.split and case.scope == options.scope]
    if not selected:
        raise ValueError("no cases for this scope and split")
    cohort = [r for r in records if assets[r.paths[0]].scope == options.scope
              and assets[r.paths[0]].split == options.split]
    expected_paths = {a.path for a in suite.assets if a.scope == options.scope and a.split == options.split}
    if not expected_paths <= indexed:
        raise ValueError("snapshot omits selected corpus assets, including distractors")
    headers = {"Accept-Encoding": "identity"}
    token = os.environ.get(TOKEN_ENV)
    if token:
        if any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise ValueError("invalid embedding bearer token")
        headers["Authorization"] = f"Bearer {token}"
    outcomes = []
    async with httpx.AsyncClient(base_url=profile.api_base_url + "/", trust_env=False,
                                 follow_redirects=False, headers=headers,
                                 timeout=profile.timeout_seconds) as client:
        for case in selected:
            started = time.perf_counter()
            try:
                if isinstance(profile, SiglipProfile):
                    payload = {"input": text_tokens(case.query, profile, options.profile),
                               "add_special_tokens": False}
                else:
                    payload = qwen_messages([{"type": "text", "text": case.query}])
                vector = await embed(client, profile, "text", payload)
                hits = rank(cohort, vector, len(cohort))
                outcomes.append(Outcome(case_id=case.id, paths=[str(hit["path"]) for hit in hits],
                                        seconds=time.perf_counter() - started))
            except HarnessError as error:
                outcomes.append(Outcome(case_id=case.id, error="timeout" if "timed out" in str(error)
                                        else "inference_failed", seconds=time.perf_counter() - started))
    scoped_suite = Suite(version=1, assets=suite.assets, cases=selected)
    report = score(scoped_suite, outcomes, options.split)
    report.update({"suite_fingerprint": fingerprint(suite.model_dump()),
                   "profile_fingerprint": fingerprint(profile.metadata()),
                   "vectors": len(cohort), "assets": len(expected_paths),
                   "timing": "serial text inference and ranking; snapshot loading excluded; no server cache reset",
                   "outcomes": [outcome.model_dump() for outcome in outcomes]})
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", required=True, type=Path)
    parser.add_argument("--split", choices=("development", "held_out"), default="development")
    parser.add_argument("--rankings", type=Path, help="JSON list of outcomes from a comparison channel")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--index", type=Path)
    parser.add_argument("--scope", choices=("graphics", "slide_images"))
    options = parser.parse_args()
    if not options.rankings and not (options.profile and options.index and options.scope):
        parser.error("supply --rankings or --profile, --index and --scope")
    try:
        suite = Suite.model_validate(load_json(options.suite, 4 * 1024**2, "suite"))
        if options.rankings:
            raw = load_json(options.rankings, 4 * 1024**2, "rankings")
            if not isinstance(raw, list):
                raise ValueError("rankings must be a list")
            report = score(suite, [Outcome.model_validate(item) for item in raw], options.split)
        else:
            report = asyncio.run(evaluate(options, suite))
        print(json.dumps(report, indent=2, allow_nan=False))
        return int(any(row["error"] is not None for row in report["cases"]))
    except (HarnessError, ValueError, OSError):
        print("Image evaluation failed: check suite labels, snapshot, profile and input files.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
