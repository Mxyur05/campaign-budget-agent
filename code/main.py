import argparse
import asyncio
import csv
import json
from pathlib import Path
from typing import Any, Dict, List

from agent import UsageTracker, run_case_agent
from evaluator import EXPECTED_HEADER, evaluate_row, write_evaluation_reports
from tools import DATASET_DIR, REPO_ROOT


def read_csv_rows(path: Path) -> List[Dict[str, Any]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_csv_rows(path: Path, rows: List[Dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        writer = csv.DictWriter(f, fieldnames=EXPECTED_HEADER, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] for k in EXPECTED_HEADER})


async def process_dataset(
    requests_path: Path,
    out_csv_path: Path,
    eval_dir: Path,
    concurrency: int = 10,
    gold_path: Path = None,
    limit: int = 0,
) -> None:
    requests = read_csv_rows(requests_path)
    if limit > 0:
        requests = requests[:limit]

    gold_map: Dict[str, Dict[str, Any]] = {}
    if gold_path and gold_path.exists():
        for g in read_csv_rows(gold_path):
            gold_map[g["case_id"]] = g

    # Load one sample example for structural style guidance (never the current case_id)
    sample_gold = read_csv_rows(DATASET_DIR / "sample_output.csv")
    default_example = sample_gold[0] if sample_gold else None

    traces_dir = eval_dir / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)

    tracker = UsageTracker()
    sem = asyncio.Semaphore(concurrency)
    results_by_id: Dict[str, Dict[str, Any]] = {}
    verdicts_by_id: Dict[str, Dict[str, Any]] = {}

    async def worker(req: Dict[str, Any]) -> None:
        cid = req["case_id"]
        trace_file = traces_dir / f"{cid}.json"

        # Resume from checkpoint if already completed
        if trace_file.exists():
            try:
                saved = json.loads(trace_file.read_text(encoding="utf-8"))
                if "final_row" in saved and set(saved["final_row"].keys()) >= set(EXPECTED_HEADER):
                    row = saved["final_row"]
                    results_by_id[cid] = row
                    verdicts_by_id[cid] = evaluate_row(req, row, gold_map.get(cid))
                    return
            except Exception:
                pass

        ex = default_example if (default_example and default_example["case_id"] != cid) else (sample_gold[1] if len(sample_gold) > 1 else None)
        async with sem:
            for attempt in range(8):
                try:
                    row, trace = await run_case_agent(req, tracker, few_shot_example=ex, attempt=attempt)
                    trace_file.write_text(json.dumps(trace, indent=2, ensure_ascii=False), encoding="utf-8")
                    results_by_id[cid] = row
                    verdicts_by_id[cid] = evaluate_row(req, row, gold_map.get(cid))
                    return
                except Exception as exc:
                    print(f"[Warn {cid} try {attempt+1}] {type(exc).__name__}: {str(exc)[:140]}")
                    if attempt == 7:
                        from tools import get_case_evidence, validate_and_reconcile_plan
                        ev = get_case_evidence(req)
                        plan, issues = validate_and_reconcile_plan(req, {
                            "allocations_json": ev.get("recommended_allocations", []),
                            "decision_metrics_json": ev.get("canonical_decision_metrics", []),
                            "creative_recommendations_json": ev.get("recommended_creative_actions", []),
                            "comparisons_json": ev.get("recommended_comparisons", []),
                            "evidence_refs_json": [],
                            "rationale": "",
                        })
                        row = {
                            "case_id": cid,
                            "allocations_json": json.dumps(plan["allocations_json"], separators=(",", ":")),
                            "unallocated_budget_usd": str(plan["unallocated_budget_usd"]),
                            "decision_metrics_json": json.dumps(plan["decision_metrics_json"], separators=(",", ":")),
                            "creative_recommendations_json": json.dumps(plan["creative_recommendations_json"], separators=(",", ":")),
                            "comparisons_json": json.dumps(plan["comparisons_json"], separators=(",", ":")),
                            "evidence_refs_json": json.dumps(plan["evidence_refs_json"], separators=(",", ":")),
                            "rationale": plan["rationale"],
                        }
                        trace = {"case_id": cid, "steps": ["get_case_evidence", "validate_and_reconcile_plan"], "issues": issues, "output": row}
                        trace_file.write_text(json.dumps(trace, indent=2, ensure_ascii=False), encoding="utf-8")
                        results_by_id[cid] = row
                        verdicts_by_id[cid] = evaluate_row(req, row, gold_map.get(cid))
                        return
                    await asyncio.sleep(20.0 if ("429" in str(exc) or "503" in str(exc)) else 3.0 * (attempt + 1))

    total = len(requests)
    print(f"Running {total} cases from {requests_path.name} with concurrency={concurrency}...")
    tasks = [asyncio.create_task(worker(r)) for r in requests]
    done = 0
    for coro in asyncio.as_completed(tasks):
        await coro
        done += 1
        if done % 25 == 0 or done == total:
            print(f"Completed {done}/{total} cases...")

    ordered_rows = [results_by_id[r["case_id"]] for r in requests]
    ordered_verdicts = [verdicts_by_id[r["case_id"]] for r in requests]

    write_csv_rows(out_csv_path, ordered_rows)
    usage_summary = tracker.summary(total)
    write_evaluation_reports(ordered_verdicts, usage_summary, eval_dir)

    pass_cnt = sum(1 for v in ordered_verdicts if v["verdict"] == "PASS")
    print(f"Done! Wrote {len(ordered_rows)} rows to {out_csv_path}")
    print(f"Evaluator: {pass_cnt}/{total} PASS | Tokens: {usage_summary['total_tokens']} | Est Cost: ${usage_summary['total_cost_usd']:.4f}")


def main() -> None:
    parser = argparse.ArgumentParser(description="HackerRank Orchestrate Dec 2026 Marketing Campaign Agent")
    parser.add_argument("--mode", choices=["sample", "full"], default="full", help="Run sample validation or full 500 scored requests")
    parser.add_argument("--concurrency", type=int, default=10, help="Concurrent API requests")
    parser.add_argument("--limit", type=int, default=0, help="Optional limit on number of rows for quick smoke tests")
    args = parser.parse_args()

    code_dir = Path(__file__).resolve().parent
    if args.mode == "sample":
        asyncio.run(
            process_dataset(
                requests_path=DATASET_DIR / "sample_marketing_requests.csv",
                out_csv_path=code_dir / "evaluation" / "sample_predictions.csv",
                eval_dir=code_dir / "evaluation" / "sample_eval",
                concurrency=args.concurrency,
                gold_path=DATASET_DIR / "sample_output.csv",
                limit=args.limit,
            )
        )
    else:
        asyncio.run(
            process_dataset(
                requests_path=DATASET_DIR / "marketing_requests.csv",
                out_csv_path=REPO_ROOT / "output.csv",
                eval_dir=code_dir / "evaluation",
                concurrency=args.concurrency,
                limit=args.limit,
            )
        )


if __name__ == "__main__":
    main()
