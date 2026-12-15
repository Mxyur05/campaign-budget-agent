import csv
import json
import sqlite3
from pathlib import Path

DATASET_DIR = Path(__file__).resolve().parent


def init_db(db_name: str, ddl: str, rows: list[tuple]) -> None:
    db_path = DATASET_DIR / db_name
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(ddl)
        if rows:
            placeholders = ",".join("?" for _ in rows[0])
            table_name = db_name.replace(".sqlite", "")
            conn.executemany(f"INSERT INTO {table_name} VALUES ({placeholders})", rows)
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    brief_path = DATASET_DIR / "campaign_briefs" / "synthetic_campaigns.md"
    brief_path.write_text(
        "# Synthetic Campaign Briefs\n\n"
        "- `camp_acme_01`: Prioritize high-ROAS search & social placements with return rate <= 12.0%.\n"
        "- `camp_beta_02`: Minimize signup CPA while keeping 30-day churn rate <= 10.0%.\n",
        encoding="utf-8",
    )

    init_db(
        "case_scopes.sqlite",
        "CREATE TABLE case_scopes (scope_id TEXT PRIMARY KEY, case_id TEXT, eligible INTEGER, max_spend_usd REAL);",
        [
            ("scope_101", "case_sample_001", 1, 600.0),
            ("scope_102", "case_sample_001", 1, 400.0),
            ("scope_103", "case_sample_001", 0, 300.0),
            ("scope_201", "case_sample_002", 1, 500.0),
            ("scope_202", "case_sample_002", 1, 300.0),
        ],
    )

    init_db(
        "ads.sqlite",
        "CREATE TABLE ads (ad_id TEXT PRIMARY KEY, campaign_id TEXT, format TEXT, cta TEXT, ad_copy TEXT, media_path TEXT, ad_source TEXT);",
        [
            ("ad_101", "camp_acme_01", "text", "Shop Now", "Save 20% on ergonomic desk setups.", "", "campaign"),
            ("ad_102", "camp_acme_01", "text", "Learn More", "Upgrade your home office today.", "", "campaign"),
            ("ad_103", "camp_acme_01", "text", "Buy Today", "Limited seasonal bundle.", "", "campaign"),
            ("ad_201", "camp_beta_02", "text", "Start Free", "Automate payroll in 5 minutes.", "", "campaign"),
            ("ad_202", "camp_beta_02", "text", "Try Free", "Zero-setup team onboarding.", "", "campaign"),
        ],
    )

    init_db(
        "delivery_report.sqlite",
        "CREATE TABLE delivery_report (delivery_id TEXT PRIMARY KEY, scope_id TEXT, ad_id TEXT, delivery_date TEXT, spend_usd REAL);",
        [
            ("deliv_101", "scope_101", "ad_101", "2026-11-10", 200.0),
            ("deliv_102", "scope_102", "ad_102", "2026-11-11", 150.0),
            ("deliv_103", "scope_103", "ad_103", "2026-11-11", 100.0),
            ("deliv_201", "scope_201", "ad_201", "2026-11-15", 300.0),
            ("deliv_202", "scope_202", "ad_202", "2026-11-16", 200.0),
        ],
    )

    init_db(
        "outcome_reports.sqlite",
        "CREATE TABLE outcome_reports (report_id TEXT PRIMARY KEY, delivery_id TEXT, event TEXT, count INTEGER, reported_on TEXT, settles_on TEXT);",
        [
            ("out_101", "deliv_101", "purchase", 8, "2026-11-12", "2026-11-12"),
            ("out_102", "deliv_102", "purchase", 9, "2026-11-13", "2026-11-13"),
            ("out_103", "deliv_103", "purchase", 5, "2026-11-13", "2026-11-13"),
            ("out_201", "deliv_201", "signup", 15, "2026-11-17", "2026-11-17"),
            ("out_202", "deliv_202", "signup", 20, "2026-11-18", "2026-11-18"),
        ],
    )

    # Note: sec_102 settles AFTER as_of (2026-11-18 > 2026-11-15) -> must be blocked as unsettled!
    # Note: sec_202 has 15.0% churn (> 10.0% limit) -> must be blocked by secondary cap!
    init_db(
        "secondary_reports.sqlite",
        "CREATE TABLE secondary_reports (report_id TEXT PRIMARY KEY, delivery_id TEXT, metric TEXT, numerator REAL, denominator REAL, reported_on TEXT, settles_on TEXT);",
        [
            ("sec_101", "deliv_101", "return_rate", 8.0, 100.0, "2026-11-12", "2026-11-12"),
            ("sec_102", "deliv_102", "return_rate", 5.0, 100.0, "2026-11-14", "2026-11-18"),
            ("sec_103", "deliv_103", "return_rate", 4.0, 100.0, "2026-11-13", "2026-11-13"),
            ("sec_201", "deliv_201", "churn_rate", 6.0, 100.0, "2026-11-17", "2026-11-17"),
            ("sec_202", "deliv_202", "churn_rate", 15.0, 100.0, "2026-11-18", "2026-11-18"),
        ],
    )

    init_db(
        "ad_limits.sqlite",
        "CREATE TABLE ad_limits (limit_id TEXT PRIMARY KEY, scope_id TEXT, ad_id TEXT, max_spend_usd REAL, reported_on TEXT, effective_on TEXT);",
        [
            ("lim_101", "scope_101", "ad_101", 500.0, "2026-11-11", "2026-11-12"),
        ],
    )

    init_db(
        "ab_tests.sqlite",
        "CREATE TABLE ab_tests (row_id TEXT PRIMARY KEY, comparison_id TEXT, delivery_id TEXT, arm TEXT, reported_on TEXT, summary TEXT);",
        [],
    )

    init_db(
        "video_segment_metrics.sqlite",
        "CREATE TABLE video_segment_metrics (segment_report_id TEXT PRIMARY KEY, delivery_id TEXT, segment_start_ms INTEGER, segment_end_ms INTEGER, playbacks_at_start INTEGER, playbacks_at_end INTEGER, reported_on TEXT, notes TEXT);",
        [],
    )

    req_headers = [
        "case_id", "campaign_id", "as_of", "objective", "success_event",
        "secondary_metric", "secondary_operator", "secondary_limit_pct",
        "outcome_value_usd", "incentive_cost_usd", "budget_usd",
    ]
    req_rows = [
        {
            "case_id": "case_sample_001",
            "campaign_id": "camp_acme_01",
            "as_of": "2026-11-15",
            "objective": "maximize_roas",
            "success_event": "purchase",
            "secondary_metric": "return_rate",
            "secondary_operator": "<=",
            "secondary_limit_pct": "12.0",
            "outcome_value_usd": "100.0",
            "incentive_cost_usd": "0.0",
            "budget_usd": "1000",
        },
        {
            "case_id": "case_sample_002",
            "campaign_id": "camp_beta_02",
            "as_of": "2026-11-20",
            "objective": "minimize_cpa",
            "success_event": "signup",
            "secondary_metric": "churn_rate",
            "secondary_operator": "<=",
            "secondary_limit_pct": "10.0",
            "outcome_value_usd": "0.0",
            "incentive_cost_usd": "5.0",
            "budget_usd": "800",
        },
    ]
    with (DATASET_DIR / "sample_marketing_requests.csv").open("w", encoding="utf-8", newline="\n") as f:
        w = csv.DictWriter(f, fieldnames=req_headers, lineterminator="\n")
        w.writeheader()
        w.writerows(req_rows)

    out_headers = [
        "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
        "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
    ]
    gold_rows = [
        {
            "case_id": "case_sample_001",
            "allocations_json": json.dumps([{"ad_variant_id": "ad_101", "scope": {"scope_id": "scope_101"}, "allocation_usd": 500}]),
            "unallocated_budget_usd": "500",
            "decision_metrics_json": "[]",
            "creative_recommendations_json": "[]",
            "comparisons_json": "[]",
            "evidence_refs_json": json.dumps([{"source_id": "case_sample_001", "detail": "Synthetic gold reference"}]),
            "rationale": "Allocated $500 to ad_101 in scope_101 per ad spend limit; blocked scope_102 due to unsettled return rate.",
        },
        {
            "case_id": "case_sample_002",
            "allocations_json": json.dumps([{"ad_variant_id": "ad_201", "scope": {"scope_id": "scope_201"}, "allocation_usd": 500}]),
            "unallocated_budget_usd": "300",
            "decision_metrics_json": "[]",
            "creative_recommendations_json": "[]",
            "comparisons_json": "[]",
            "evidence_refs_json": json.dumps([{"source_id": "case_sample_002", "detail": "Synthetic gold reference"}]),
            "rationale": "Allocated $500 to ad_201 in scope_201; blocked scope_202 due to 15% churn rate exceeding 10% cap.",
        },
    ]
    with (DATASET_DIR / "sample_output.csv").open("w", encoding="utf-8", newline="\n") as f:
        w = csv.DictWriter(f, fieldnames=out_headers, lineterminator="\n")
        w.writeheader()
        w.writerows(gold_rows)

    print("Synthetic sample dataset generated in dataset/")


if __name__ == "__main__":
    main()
