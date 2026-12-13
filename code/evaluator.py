import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from tools import DATASET_DIR, get_case_evidence

EXPECTED_HEADER = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]


def evaluate_row(
    request_row: Dict[str, Any],
    pred_row: Dict[str, Any],
    gold_row: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluates a single generated plan across Evidence, Reasoning, and Decision rubrics."""
    case_id = request_row["case_id"]
    evidence = get_case_evidence(request_row)
    budget = float(evidence["budget_usd"])
    scope_map = {s["scope_id"]: s for s in evidence["case_scopes"]}
    valid_ids = set(evidence["valid_source_ids"])

    reasons: List[str] = []
    passed = True

    try:
        allocs = json.loads(pred_row["allocations_json"])
        metrics = json.loads(pred_row["decision_metrics_json"])
        creative = json.loads(pred_row["creative_recommendations_json"])
        comps = json.loads(pred_row["comparisons_json"])
        refs = json.loads(pred_row["evidence_refs_json"])
        unalloc = float(pred_row["unallocated_budget_usd"])
    except Exception as exc:
        return {
            "case_id": case_id,
            "verdict": "FAIL",
            "reason": f"Invalid JSON or numeric field: {exc}",
            "steps": "JSON parse check",
        }

    # 1. Evidence check
    if not refs:
        passed = False
        reasons.append("No evidence_refs_json citations")
    bad_refs = [r.get("source_id") for r in refs if r.get("source_id") not in valid_ids]
    if bad_refs:
        passed = False
        reasons.append(f"Invalid source_ids: {bad_refs}")

    # 2. Decision check (budget & scope eligibility)
    alloc_sum = sum(float(a.get("allocation_usd", 0)) for a in allocs)
    if abs((alloc_sum + unalloc) - budget) > 0.05:
        passed = False
        reasons.append(f"Budget mismatch: {alloc_sum} + {unalloc} != {budget}")

    for a in allocs:
        sid = (a.get("scope") or {}).get("scope_id")
        if sid not in scope_map or scope_map[sid].get("eligible") != 1:
            passed = False
            reasons.append(f"Ineligible scope funded: {sid}")

    # 3. Reasoning check (metrics & rationale)
    if not metrics:
        passed = False
        reasons.append("Empty decision_metrics_json")
    if not (pred_row.get("rationale") or "").strip():
        passed = False
        reasons.append("Empty rationale")

    # Optional comparison against ground truth (for sample set)
    gold_notes = []
    if gold_row:
        gold_unalloc = float(gold_row["unallocated_budget_usd"])
        gold_allocs = json.loads(gold_row["allocations_json"])
        pred_pairs = {(a["ad_variant_id"], a["scope"]["scope_id"]): float(a["allocation_usd"]) for a in allocs}
        gold_pairs = {(a["ad_variant_id"], a["scope"]["scope_id"]): float(a["allocation_usd"]) for a in gold_allocs}
        exact_alloc = (pred_pairs == gold_pairs) and (abs(unalloc - gold_unalloc) < 0.05)
        gold_notes.append(f"gold_exact_alloc_match={exact_alloc} (pred_unalloc={unalloc}, gold_unalloc={gold_unalloc})")

    verdict = "PASS" if passed else "FAIL"
    summary_reason = (
        f"Verified {len(refs)} valid evidence refs, {len(metrics)} decision metrics, "
        f"${alloc_sum:g} allocated + ${unalloc:g} unallocated = ${budget:g} budget."
        if passed
        else "; ".join(reasons)
    )
    if gold_notes:
        summary_reason += " | " + ", ".join(gold_notes)

    return {
        "case_id": case_id,
        "verdict": verdict,
        "reason": summary_reason,
        "steps": "get_case_evidence -> inspect_creative_media -> synthesize_campaign_plan -> validate_and_reconcile_plan",
    }


def write_evaluation_reports(
    verdicts: List[Dict[str, Any]],
    usage_summary: Dict[str, Any],
    eval_dir: Path,
) -> None:
    eval_dir.mkdir(parents=True, exist_ok=True)
    pass_count = sum(1 for v in verdicts if v["verdict"] == "PASS")
    total = len(verdicts)

    lines = [
        "# Evaluation Report",
        "",
        f"- **Total Cases Evaluated:** {total}",
        f"- **Passed All Evidence, Reasoning & Decision Checks:** {pass_count}/{total} ({round(100.0 * pass_count / max(1, total), 2)}%)",
        "",
        "| case_id | Verdict | Steps | Reason |",
        "| --- | --- | --- | --- |",
    ]
    for v in verdicts:
        clean_reason = v["reason"].replace("|", "/").replace("\n", " ")
        lines.append(f"| {v['case_id']} | {v['verdict']} | {v['steps']} | {clean_reason} |")

    (eval_dir / "evaluation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    u_lines = [
        "# Token Usage and Cost Report",
        "",
        f"- **Scored Requests Processed:** {usage_summary['num_requests']}",
        f"- **Total Model Calls:** {usage_summary['total_calls']}",
        f"- **Total Input Tokens:** {usage_summary['total_input_tokens']}",
        f"- **Total Output Tokens:** {usage_summary['total_output_tokens']}",
        f"- **Total Tokens:** {usage_summary['total_tokens']}",
        f"- **Average Tokens per Request:** {usage_summary['avg_tokens_per_request']}",
        f"- **Estimated Total Cost (USD):** ${usage_summary['total_cost_usd']:.6f}",
        f"- **Estimated Average Cost per Request (USD):** ${usage_summary['avg_cost_per_request_usd']:.6f}",
        "",
        "## Per-Model Breakdown",
        "",
        "| Provider | Model | Calls | Input Tokens | Output Tokens | Estimated Cost (USD) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for m in usage_summary.get("by_model", []):
        u_lines.append(
            f"| {m['provider']} | {m['model']} | {m['calls']} | {m['input_tokens']} | {m['output_tokens']} | ${m['cost_usd']:.6f} |"
        )

    (eval_dir / "usage_report.md").write_text("\n".join(u_lines) + "\n", encoding="utf-8")
