from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from evaluate_image_search import Outcome, Suite, score  # noqa: E402
from test_image_search_harness import Endpoint, Harness  # noqa: E402

pytest_plugins = ("test_image_search_harness",)

FIXTURE = Path(__file__).parent / "fixtures" / "image-evaluation"


def suite() -> Suite:
    return Suite.model_validate_json((FIXTURE / "suite.json").read_text())


def test_rank_duplicates_and_failures_remain_in_denominator() -> None:
    data = suite()
    data.cases = data.cases[:2]
    first, second = data.cases
    target = first.relevant[0]
    distractor = next(a.path for a in data.assets if a.scope == first.scope and a.split == first.split and a.path != target)
    outcomes = [Outcome(case_id=first.id, paths=[distractor, distractor, target], seconds=0.1),
                Outcome(case_id=second.id, error="timeout", seconds=1.0)]
    report = score(data, outcomes, "development")
    assert report["metrics"]["all"] == {"queries": 2, "failures": 1, "timeouts": 1,
                                          "recall_at_5": 0.5, "mrr_at_10": 0.25}
    with pytest.raises(ValueError, match="exactly one"):
        score(data, outcomes[:1], "development")
    outcomes[0].paths = ["unknown.png"]
    with pytest.raises(ValueError, match="unknown asset"):
        score(data, outcomes, "development")


def test_suite_rejects_deck_or_equivalence_leakage() -> None:
    data = json.loads((FIXTURE / "suite.json").read_text())
    held_out = next(a for a in data["assets"] if a["split"] == "held_out")
    held_out["deck"] = data["assets"][0]["deck"]
    with pytest.raises(ValueError, match="deck crosses"):
        Suite.model_validate(data)
    held_out["deck"] = "new-held-out-deck"
    held_out["equivalent"] = data["assets"][0]["equivalent"]
    with pytest.raises(ValueError, match="equivalent crosses"):
        Suite.model_validate(data)


def test_cli_scores_all_selected_cases_and_fails_for_missing_outcomes(tmp_path: Path) -> None:
    data = suite()
    selected = [c for c in data.cases if c.split == "development"]
    outcomes = [Outcome(case_id=c.id, paths=c.relevant, seconds=0.01).model_dump() for c in selected]
    source = tmp_path / "rankings.json"
    source.write_text(json.dumps(outcomes))
    command = [sys.executable, str(SCRIPTS / "evaluate_image_search.py"), "--suite",
               str(FIXTURE / "suite.json"), "--rankings", str(source)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["metrics"]["all"]["mrr_at_10"] == 1
    source.write_text("[]")
    assert subprocess.run(command, capture_output=True).returncode == 1


def test_fixture_regenerates_without_cross_split_duplicate_bytes(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("make_fixture", SCRIPTS / "make_image_evaluation_fixture.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.generate(tmp_path)
    assert (tmp_path / "suite.json").read_bytes() == (FIXTURE / "suite.json").read_bytes()
    assert (tmp_path / "checksums.json").read_bytes() == (FIXTURE / "checksums.json").read_bytes()
    checksums = json.loads((FIXTURE / "checksums.json").read_text())
    data = suite()
    dev = {checksums[a.path] for a in data.assets if a.split == "development"}
    held_out = {checksums[a.path] for a in data.assets if a.split == "held_out"}
    assert dev.isdisjoint(held_out)


def test_live_cli_reuses_snapshot_and_reports_model_failure(
    harness: Harness, endpoint: Endpoint, tmp_path: Path,
) -> None:
    from test_image_search_harness import QUERY, save_image

    save_image(harness.images / "match.png")
    save_image(harness.images / "distractor.png", color="red")
    assert harness.call("index").returncode == 0
    fixture = {"version": 1, "assets": [
        {"path": name, "deck": "dev", "slide": i, "scope": "graphics", "split": "development",
         "equivalent": name} for i, name in enumerate(("match.png", "distractor.png"), 1)],
        "cases": [{"id": "q1", "query": QUERY, "language": "en", "query_type": "icon",
                   "scope": "graphics", "split": "development", "relevant": ["match.png"]}]}
    source = tmp_path / "suite.json"
    source.write_text(json.dumps(fixture))
    command = [sys.executable, str(SCRIPTS / "evaluate_image_search.py"), "--suite", str(source),
               "--profile", str(harness.profile), "--index", str(harness.snapshot), "--scope", "graphics"]
    indexed_calls = len(endpoint.calls)
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["metrics"]["all"]["mrr_at_10"] == 1
    assert len(endpoint.calls) == indexed_calls + 1
    endpoint.mode = "wrong-model"
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert result.returncode == 1
    assert json.loads(result.stdout)["metrics"]["all"]["recall_at_5"] == 0
    assert json.loads(result.stdout)["metrics"]["all"]["failures"] == 1
