import argparse
import csv
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET_DIR = REPO_ROOT / "dataset"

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


def _query_sqlite(dataset_dir: Path, db_name: str, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    db_path = dataset_dir / db_name
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _check_operator(value: float, operator: str, limit: float) -> bool:
    op = (operator or "").strip()
    if op == "<=":
        return value <= limit + 1e-9
    if op == "<":
        return value < limit - 1e-9
    if op == ">=":
        return value >= limit - 1e-9
    if op == ">":
        return value > limit + 1e-9
    if op in ("==", "="):
        return abs(value - limit) < 1e-6
    return False


def load_independent_case_context(
    request_row: Dict[str, Any],
    dataset_dir: Path = DATASET_DIR,
) -> Dict[str, Any]:
    """Independently queries raw SQLite tables without sharing agent helper logic."""
    case_id = request_row["case_id"]
    campaign_id = request_row["campaign_id"]
    as_of = request_row["as_of"]
    secondary_metric = request_row["secondary_metric"]
    secondary_op = request_row["secondary_operator"]
    secondary_limit = (
        float(request_row["secondary_limit_pct"])
        if request_row.get("secondary_limit_pct") not in (None, "")
        else None
    )

    scopes = _query_sqlite(dataset_dir, "case_scopes.sqlite", "SELECT * FROM case_scopes WHERE case_id = ?", (case_id,))
    scope_map = {s["scope_id"]: s for s in scopes}

    valid_ids = {case_id} | set(scope_map.keys())
    for a in _query_sqlite(dataset_dir, "ads.sqlite", "SELECT * FROM ads WHERE campaign_id = ?", (campaign_id,)):
        valid_ids.add(a["ad_id"])

    scope_ids = list(scope_map.keys())
    deliveries: List[Dict[str, Any]] = []
    ad_limits_map: Dict[Tuple[str, str], float] = {}

    if scope_ids:
        ph = ",".join("?" for _ in scope_ids)
        deliveries = _query_sqlite(
            dataset_dir,
            "delivery_report.sqlite",
            f"SELECT * FROM delivery_report WHERE scope_id IN ({ph}) AND delivery_date <= ?",
            tuple(scope_ids) + (as_of,),
        )
        for lim in _query_sqlite(
            dataset_dir,
            "ad_limits.sqlite",
            f"SELECT * FROM ad_limits WHERE scope_id IN ({ph}) AND reported_on <= ? AND effective_on <= ?",
            tuple(scope_ids) + (as_of, as_of),
        ):
            valid_ids.add(lim["limit_id"])
            if lim.get("max_spend_usd") is not None:
                ad_limits_map[(lim["ad_id"], lim["scope_id"])] = float(lim["max_spend_usd"])

    confirmed_passing_pairs = set()
    if deliveries:
        d_ids = [d["delivery_id"] for d in deliveries]
        valid_ids.update(d_ids)
        ph = ",".join("?" for _ in d_ids)

        settled_outcomes = set()
        for o in _query_sqlite(
            dataset_dir,
            "outcome_reports.sqlite",
            f"SELECT * FROM outcome_reports WHERE delivery_id IN ({ph}) AND reported_on <= ?",
            tuple(d_ids) + (as_of,),
        ):
            valid_ids.add(o["report_id"])
            if o["count"] is not None and (o["settles_on"] is None or o["settles_on"] <= as_of):
                settled_outcomes.add(o["delivery_id"])

        latest_sec_by_deliv: Dict[str, Dict[str, Any]] = {}
        for s in _query_sqlite(
            dataset_dir,
            "secondary_reports.sqlite",
            f"SELECT * FROM secondary_reports WHERE delivery_id IN ({ph}) AND reported_on <= ? ORDER BY reported_on ASC",
            tuple(d_ids) + (as_of,),
        ):
            valid_ids.add(s["report_id"])
            if s["metric"] == secondary_metric:
                latest_sec_by_deliv[s["delivery_id"]] = s

        for d in deliveries:
            did = d["delivery_id"]
            sec = latest_sec_by_deliv.get(did)
            if did not in settled_outcomes or not sec:
                continue
            if sec["numerator"] is None or sec["denominator"] is None or sec["denominator"] <= 0:
                continue
            if sec["settles_on"] is not None and sec["settles_on"] > as_of:
                continue
            pct = 100.0 * float(sec["numerator"]) / float(sec["denominator"])
            if secondary_limit is not None and _check_operator(pct, secondary_op, secondary_limit):
                confirmed_passing_pairs.add((d["ad_id"], d["scope_id"]))

        for ab in _query_sqlite(
            dataset_dir,
            "ab_tests.sqlite",
            f"SELECT * FROM ab_tests WHERE delivery_id IN ({ph}) AND reported_on <= ?",
            tuple(d_ids) + (as_of,),
        ):
            valid_ids.add(ab["comparison_id"])

        for vs in _query_sqlite(
            dataset_dir,
            "video_segment_metrics.sqlite",
            f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({ph}) AND reported_on <= ?",
            tuple(d_ids) + (as_of,),
        ):
            valid_ids.add(vs["segment_report_id"])

    return {
        "budget_usd": float(request_row["budget_usd"]),
        "scope_map": scope_map,
        "ad_limits_map": ad_limits_map,
        "confirmed_passing_pairs": confirmed_passing_pairs,
        "valid_source_ids": valid_ids,
    }


def evaluate_row(
    request_row: Dict[str, Any],
    pred_row: Dict[str, Any],
    gold_row: Optional[Dict[str, Any]] = None,
    dataset_dir: Path = DATASET_DIR,
) -> Dict[str, Any]:
    """Independently audits Evidence, Point-in-Time Cutoffs, Guardrail Caps, and Budget Conservation."""
    case_id = request_row["case_id"]
    ctx = load_independent_case_context(request_row, dataset_dir=dataset_dir)
    budget = ctx["budget_usd"]
    scope_map = ctx["scope_map"]
    ad_limits_map = ctx["ad_limits_map"]
    confirmed_pairs = ctx["confirmed_passing_pairs"]
    valid_ids = ctx["valid_source_ids"]

    reasons: List[str] = []
    passed = True

    try:
        allocs = json.loads(pred_row["allocations_json"])
        metrics = json.loads(pred_row["decision_metrics_json"])
        refs = json.loads(pred_row["evidence_refs_json"])
        unalloc = float(pred_row["unallocated_budget_usd"])
    except Exception as exc:
        return {
            "case_id": case_id,
            "verdict": "FAIL",
            "reason": f"Invalid JSON or numeric field: {exc}",
            "steps": "JSON parse check",
        }

    # 1. Grounded evidence citations
    if not refs:
        passed = False
        reasons.append("No evidence_refs_json citations")
    bad_refs = [r.get("source_id") for r in refs if r.get("source_id") not in valid_ids]
    if bad_refs:
        passed = False
        reasons.append(f"Invalid source_ids: {bad_refs}")

    # 2. Exact budget conservation
    alloc_sum = sum(float(a.get("allocation_usd", 0)) for a in allocs)
    if abs((alloc_sum + unalloc) - budget) > 0.05:
        passed = False
        reasons.append(f"Budget mismatch: {alloc_sum} + {unalloc} != {budget}")

    # 3. Point-in-time cutoff, scope eligibility, and spend caps
    for a in allocs:
        aid = a.get("ad_variant_id")
        sid = (a.get("scope") or {}).get("scope_id")
        amt = float(a.get("allocation_usd", 0))
        if sid not in scope_map or scope_map[sid].get("eligible") != 1:
            passed = False
            reasons.append(f"Ineligible scope funded: {sid}")
            continue
        if (aid, sid) not in confirmed_pairs:
            passed = False
            reasons.append(f"Unsettled or guardrail-violating pair funded: {aid}@{sid}")
        sc_cap = float(scope_map[sid].get("max_spend_usd") or 0)
        if amt > sc_cap + 1e-6:
            passed = False
            reasons.append(f"Scope spend cap exceeded on {sid}: {amt} > {sc_cap}")
        if (aid, sid) in ad_limits_map and amt > ad_limits_map[(aid, sid)] + 1e-6:
            passed = False
            reasons.append(f"Ad spend limit exceeded on {aid}@{sid}: {amt} > {ad_limits_map[(aid, sid)]}")

    # 4. Reasoning check
    if not metrics:
        passed = False
        reasons.append("Empty decision_metrics_json")
    if not (pred_row.get("rationale") or "").strip():
        passed = False
        reasons.append("Empty rationale")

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
        "steps": "independent_sqlite_audit -> cutoff_and_cap_check -> budget_reconciliation",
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


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent Campaign Plan Verifier")
    parser.add_argument("--requests", type=Path, default=DATASET_DIR / "sample_marketing_requests.csv")
    parser.add_argument("--predictions", type=Path, default=Path(__file__).resolve().parent / "evaluation" / "sample_predictions.csv")
    parser.add_argument("--gold", type=Path, default=DATASET_DIR / "sample_output.csv")
    args = parser.parse_args()

    if not args.predictions.exists():
        raise FileNotFoundError(f"Predictions CSV not found at {args.predictions}. Run code/main.py first.")

    with args.requests.open("r", encoding="utf-8", newline="") as f:
        req_map = {r["case_id"]: r for r in csv.DictReader(f)}
    gold_map: Dict[str, Dict[str, Any]] = {}
    if args.gold and args.gold.exists():
        with args.gold.open("r", encoding="utf-8", newline="") as f:
            gold_map = {r["case_id"]: r for r in csv.DictReader(f)}

    with args.predictions.open("r", encoding="utf-8", newline="") as f:
        preds = list(csv.DictReader(f))

    verdicts = [evaluate_row(req_map[p["case_id"]], p, gold_map.get(p["case_id"])) for p in preds if p["case_id"] in req_map]
    passed = sum(1 for v in verdicts if v["verdict"] == "PASS")
    for v in verdicts:
        print(f"[{v['verdict']}] {v['case_id']}: {v['reason']}")
    print(f"Summary: {passed}/{len(verdicts)} PASS")


if __name__ == "__main__":
    main()
