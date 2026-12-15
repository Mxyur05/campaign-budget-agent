import asyncio
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "code"))

import agent
import evaluator
from tools import DATASET_DIR, get_case_evidence, validate_and_reconcile_plan


def _load_sample_requests() -> dict[str, dict]:
    with (DATASET_DIR / "sample_marketing_requests.csv").open("r", encoding="utf-8", newline="") as f:
        return {r["case_id"]: r for r in csv.DictReader(f)}


def test_point_in_time_blocks_unsettled_secondary_metric():
    """Unsettled metrics after as_of must be marked pending and excluded from funding."""
    reqs = _load_sample_requests()
    ev = get_case_evidence(reqs["case_sample_001"])

    metrics_by_scope = {m["scope"]["scope_id"]: m for m in ev["canonical_decision_metrics"]}
    assert metrics_by_scope["scope_101"]["secondary"]["status"] == "confirmed"
    assert metrics_by_scope["scope_101"]["secondary"]["meets_limit"] is True
    assert metrics_by_scope["scope_102"]["secondary"]["status"] == "pending"
    assert metrics_by_scope["scope_102"]["secondary"]["meets_limit"] is None

    # Recommended allocation respects ad_limit ($500) on scope_101 and leaves $500 unallocated
    assert len(ev["recommended_allocations"]) == 1
    assert ev["recommended_allocations"][0]["scope"]["scope_id"] == "scope_101"
    assert ev["recommended_allocations"][0]["allocation_usd"] == 500
    assert ev["recommended_unallocated_usd"] == 500


def test_secondary_limit_and_budget_reconciliation():
    """Deterministic reconciler strips violating/over-cap allocations and conserves total budget."""
    reqs = _load_sample_requests()
    ev = get_case_evidence(reqs["case_sample_002"])

    raw_llm_plan = {
        "allocations_json": [
            {"ad_variant_id": "ad_201", "scope": {"scope_id": "scope_201"}, "allocation_usd": 750},
            {"ad_variant_id": "ad_202", "scope": {"scope_id": "scope_202"}, "allocation_usd": 250},
        ],
        "unallocated_budget_usd": 0,
        "evidence_refs_json": [{"source_id": "hallucinated_id_999", "detail": "Invalid source"}],
        "rationale": "",
    }

    reconciled, issues = validate_and_reconcile_plan(raw_llm_plan, ev)
    assert len(reconciled["allocations_json"]) == 1
    assert reconciled["allocations_json"][0]["allocation_usd"] == 500
    assert reconciled["unallocated_budget_usd"] == 300
    assert any("Blocked allocation" in i for i in issues)
    assert any("Dropped unverified" in i for i in issues)


def test_media_cache_skips_transient_api_failures(monkeypatch, tmp_path):
    """Transient provider errors must never persist into media_cache.json."""
    fake_img = tmp_path / "creative.jpg"
    fake_img.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    cache_file = tmp_path / "media_cache.json"

    monkeypatch.setattr(agent, "DATASET_DIR", tmp_path)
    monkeypatch.setattr(agent, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(agent, "MEDIA_CACHE_FILE", cache_file)
    monkeypatch.setattr(agent, "_MEDIA_CACHE", {})

    ad = {"ad_id": "ad_transient_test", "media_path": "creative.jpg", "cta": "Buy", "ad_copy": "Test"}
    cfg = {"provider": "openai", "model": "gpt-4o-mini", "api_key": "sk-invalid-test-key"}
    tracker = agent.UsageTracker()

    res = asyncio.run(agent.inspect_media_tool(ad, cfg, tracker))
    assert "transient error" in res
    assert "ad_transient_test" not in agent._MEDIA_CACHE
    assert not cache_file.exists()


def test_independent_evaluator_catches_leakage_and_budget_errors():
    """Decoupled evaluator catches unsettled scope funding and budget mismatches."""
    reqs = _load_sample_requests()
    req = reqs["case_sample_001"]
    ev = get_case_evidence(req)

    leaked_pred = {
        "case_id": "case_sample_001",
        "allocations_json": json.dumps([
            {"ad_variant_id": "ad_101", "scope": {"scope_id": "scope_101"}, "allocation_usd": 500},
            {"ad_variant_id": "ad_102", "scope": {"scope_id": "scope_102"}, "allocation_usd": 400},
        ]),
        "unallocated_budget_usd": "100",
        "decision_metrics_json": json.dumps(ev["canonical_decision_metrics"]),
        "creative_recommendations_json": "[]",
        "comparisons_json": "[]",
        "evidence_refs_json": json.dumps([{"source_id": "case_sample_001", "detail": "Base request"}]),
        "rationale": "Attempted to fund unsettled scope_102.",
    }

    verdict = evaluator.evaluate_row(req, leaked_pred)
    assert verdict["verdict"] == "FAIL"
    assert "Unsettled or guardrail-violating pair funded: ad_102@scope_102" in verdict["reason"]
