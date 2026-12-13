import glob
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _repo_root() -> Path:
    here = Path(__file__).resolve().parent
    if (here.parent / "dataset").exists():
        return here.parent
    if (here / "dataset").exists():
        return here
    return Path.cwd()


REPO_ROOT = _repo_root()
DATASET_DIR = REPO_ROOT / "dataset"


def _connect(db_name: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(DATASET_DIR / db_name))
    conn.row_factory = sqlite3.Row
    return conn


def _rows(db_name: str, query: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    conn = _connect(db_name)
    try:
        cur = conn.execute(query, params)
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def ms_to_mmss(ms: int) -> str:
    sec = int(round(ms / 1000.0))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def format_timestamp_range(start_ms: int, end_ms: int) -> str:
    return f"{ms_to_mmss(start_ms)}–{ms_to_mmss(end_ms)}"


def load_campaign_brief(campaign_id: str) -> Dict[str, Any]:
    for path in sorted(glob.glob(str(DATASET_DIR / "campaign_briefs" / "*.md"))):
        text = Path(path).read_text(encoding="utf-8")
        if f"`{campaign_id}`" in text or campaign_id in text:
            return {
                "campaign_id": campaign_id,
                "brief_file": os.path.basename(path),
                "content": text,
            }
    return {"campaign_id": campaign_id, "brief_file": None, "content": "Brief not found."}


def check_secondary_limit(value: Optional[float], operator: str, limit: Optional[float]) -> Optional[bool]:
    if value is None or limit is None or not operator:
        return None
    op = operator.strip()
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
    return None


def is_minimize_objective(objective: str) -> bool:
    obj = (objective or "").strip().lower()
    return ("cost_per" in obj) or ("cpa" in obj) or ("cpl" in obj) or ("cpi" in obj) or ("cac" in obj) or obj.startswith("min_")


def compute_primary_metric(
    objective: str,
    spend_usd: float,
    outcome_count: Optional[int],
    outcome_value_usd: Optional[float] = None,
    incentive_cost_usd: Optional[float] = None,
) -> Tuple[Optional[float], str]:
    obj = (objective or "").strip().lower()
    if is_minimize_objective(obj):
        if outcome_count is None or outcome_count <= 0:
            return None, "USD"
        total_cost = spend_usd + (outcome_count * (incentive_cost_usd or 0.0))
        return round(total_cost / outcome_count, 2), "USD"
    if "roas" in obj or "return_on_ad_spend" in obj:
        if spend_usd <= 0 or outcome_count is None:
            return None, "ratio"
        rev = outcome_count * (outcome_value_usd or 0.0)
        return round(rev / spend_usd, 2), "ratio"
    if "net_" in obj or "profit" in obj or "contribution" in obj:
        if outcome_count is None:
            return None, "USD"
        rev = outcome_count * (outcome_value_usd or 0.0)
        inc = outcome_count * (incentive_cost_usd or 0.0)
        return round(rev - spend_usd - inc, 2), "USD"
    if "outcome" in obj or "conversion" in obj or obj.startswith("max_"):
        if outcome_count is None:
            return None, "count"
        return int(outcome_count), "count"
    if outcome_count is not None and outcome_count > 0:
        return round(spend_usd / outcome_count, 2), "USD"
    return None, "USD"


def _clean_num(val: Optional[float]) -> Any:
    if val is None:
        return None
    if abs(val - round(val)) < 1e-6:
        return int(round(val))
    return round(val, 2)


def get_case_evidence(request_row: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically retrieves and computes all cutoff-valid evidence for a marketing request."""
    case_id = request_row["case_id"]
    campaign_id = request_row["campaign_id"]
    as_of = request_row["as_of"]
    objective = request_row["objective"]
    success_event = request_row["success_event"]
    secondary_metric = request_row["secondary_metric"]
    secondary_op = request_row["secondary_operator"]
    secondary_limit = float(request_row["secondary_limit_pct"]) if request_row.get("secondary_limit_pct") not in (None, "") else None
    outcome_val = float(request_row["outcome_value_usd"]) if request_row.get("outcome_value_usd") not in (None, "") else None
    incentive_cost = float(request_row["incentive_cost_usd"]) if request_row.get("incentive_cost_usd") not in (None, "") else None
    budget_usd = float(request_row["budget_usd"])

    brief = load_campaign_brief(campaign_id)

    scopes = _rows("case_scopes.sqlite", "SELECT * FROM case_scopes WHERE case_id = ?", (case_id,))
    case_scope_ids = {s["scope_id"] for s in scopes}
    scope_map = {s["scope_id"]: s for s in scopes}

    campaign_ads = _rows("ads.sqlite", "SELECT * FROM ads WHERE campaign_id = ?", (campaign_id,))
    ads_map = {a["ad_id"]: a for a in campaign_ads}

    deliveries: List[Dict[str, Any]] = []
    if case_scope_ids:
        placeholders = ",".join("?" for _ in case_scope_ids)
        deliveries = _rows(
            "delivery_report.sqlite",
            f"SELECT * FROM delivery_report WHERE scope_id IN ({placeholders}) AND delivery_date <= ?",
            tuple(case_scope_ids) + (as_of,),
        )

    delivery_ids = [d["delivery_id"] for d in deliveries]
    ab_rows: List[Dict[str, Any]] = []
    if delivery_ids:
        placeholders = ",".join("?" for _ in delivery_ids)
        ab_rows = _rows(
            "ab_tests.sqlite",
            f"SELECT * FROM ab_tests WHERE reported_on <= ? AND comparison_id IN (SELECT DISTINCT comparison_id FROM ab_tests WHERE delivery_id IN ({placeholders}))",
            (as_of,) + tuple(delivery_ids),
        )
        extra_deliv_ids = {r["delivery_id"] for r in ab_rows} - set(delivery_ids)
        if extra_deliv_ids:
            ph2 = ",".join("?" for _ in extra_deliv_ids)
            extra_dels = _rows(
                "delivery_report.sqlite",
                f"SELECT * FROM delivery_report WHERE delivery_id IN ({ph2}) AND delivery_date <= ?",
                tuple(extra_deliv_ids) + (as_of,),
            )
            deliveries.extend(extra_dels)
            delivery_ids = [d["delivery_id"] for d in deliveries]
            for d in extra_dels:
                if d["scope_id"] not in scope_map:
                    sc = _rows("case_scopes.sqlite", "SELECT * FROM case_scopes WHERE scope_id = ?", (d["scope_id"],))
                    if sc:
                        scope_map[d["scope_id"]] = sc[0]

    for d in deliveries:
        if d["ad_id"] not in ads_map:
            extra_ad = _rows("ads.sqlite", "SELECT * FROM ads WHERE ad_id = ?", (d["ad_id"],))
            if extra_ad:
                ads_map[d["ad_id"]] = extra_ad[0]

    ad_limits: List[Dict[str, Any]] = []
    if scope_map:
        s_ids = list(scope_map.keys())
        ph = ",".join("?" for _ in s_ids)
        ad_limits = _rows(
            "ad_limits.sqlite",
            f"SELECT * FROM ad_limits WHERE scope_id IN ({ph}) AND reported_on <= ? AND effective_on <= ?",
            tuple(s_ids) + (as_of, as_of),
        )

    outcomes_by_deliv: Dict[str, List[Dict[str, Any]]] = {did: [] for did in delivery_ids}
    secondary_by_deliv: Dict[str, List[Dict[str, Any]]] = {did: [] for did in delivery_ids}
    segments_by_deliv: Dict[str, List[Dict[str, Any]]] = {did: [] for did in delivery_ids}

    if delivery_ids:
        ph = ",".join("?" for _ in delivery_ids)
        for r in _rows(
            "outcome_reports.sqlite",
            f"SELECT * FROM outcome_reports WHERE delivery_id IN ({ph}) AND reported_on <= ? ORDER BY reported_on ASC",
            tuple(delivery_ids) + (as_of,),
        ):
            r["is_settled_at_cutoff"] = (r["count"] is not None) and (r["settles_on"] is None or r["settles_on"] <= as_of)
            outcomes_by_deliv[r["delivery_id"]].append(r)

        for r in _rows(
            "secondary_reports.sqlite",
            f"SELECT * FROM secondary_reports WHERE delivery_id IN ({ph}) AND reported_on <= ? ORDER BY reported_on ASC",
            tuple(delivery_ids) + (as_of,),
        ):
            is_settled = (r["numerator"] is not None and r["denominator"] is not None) and (r["settles_on"] is None or r["settles_on"] <= as_of)
            r["is_settled_at_cutoff"] = is_settled
            if is_settled and r["denominator"] > 0:
                r["exact_pct"] = 100.0 * r["numerator"] / r["denominator"]
                r["computed_pct"] = round(r["exact_pct"], 2)
            else:
                r["exact_pct"] = None
                r["computed_pct"] = None
            secondary_by_deliv[r["delivery_id"]].append(r)

        for r in _rows(
            "video_segment_metrics.sqlite",
            f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({ph}) AND reported_on <= ? ORDER BY segment_start_ms ASC",
            tuple(delivery_ids) + (as_of,),
        ):
            r["timestamp_range"] = format_timestamp_range(r["segment_start_ms"], r["segment_end_ms"])
            r["retention_pct"] = round(100.0 * r["playbacks_at_end"] / r["playbacks_at_start"], 2) if r["playbacks_at_start"] > 0 else None
            segments_by_deliv[r["delivery_id"]].append(r)

    enriched_deliveries = []
    canonical_metrics: List[Dict[str, Any]] = []
    seen_pairs = set()

    for d in deliveries:
        did = d["delivery_id"]
        outs = outcomes_by_deliv.get(did, [])
        secs = secondary_by_deliv.get(did, [])

        matching_outs = [o for o in outs if o["event"] == success_event]
        latest_out = matching_outs[-1] if matching_outs else None
        out_count = latest_out["count"] if (latest_out and latest_out["is_settled_at_cutoff"]) else None
        out_status = (
            "confirmed" if (latest_out and latest_out["is_settled_at_cutoff"] and out_count is not None)
            else ("pending" if latest_out else "unavailable")
        )
        prim_val, prim_unit = compute_primary_metric(objective, d["spend_usd"], out_count, outcome_val, incentive_cost)
        if prim_val is None and out_status == "confirmed":
            out_status = "unavailable"

        matching_secs = [s for s in secs if s["metric"] == secondary_metric]
        latest_sec = matching_secs[-1] if matching_secs else None
        sec_val = latest_sec["computed_pct"] if (latest_sec and latest_sec["is_settled_at_cutoff"]) else None
        exact_sec = latest_sec["exact_pct"] if (latest_sec and latest_sec["is_settled_at_cutoff"]) else None
        sec_status = (
            "confirmed" if (latest_sec and latest_sec["is_settled_at_cutoff"] and sec_val is not None)
            else ("pending" if latest_sec else "unavailable")
        )
        meets = check_secondary_limit(exact_sec, secondary_op, secondary_limit) if sec_status == "confirmed" else None

        snap = {
            "ad_variant_id": d["ad_id"],
            "scope": {"scope_id": d["scope_id"]},
            "spend_usd": _clean_num(float(d["spend_usd"])),
            "qualifying_outcomes": int(out_count) if out_count is not None else None,
            "primary": {
                "name": objective,
                "unit": prim_unit,
                "value": prim_val,
                "status": out_status,
            },
            "secondary": {
                "name": secondary_metric,
                "unit": "percent",
                "value": sec_val,
                "status": sec_status,
                "limit": _clean_num(secondary_limit),
                "operator": secondary_op,
                "meets_limit": meets,
            },
        }

        if d["scope_id"] in case_scope_ids and (d["ad_id"], d["scope_id"]) not in seen_pairs:
            seen_pairs.add((d["ad_id"], d["scope_id"]))
            canonical_metrics.append(snap)

        enriched_deliveries.append({
            **d,
            "scope_info": scope_map.get(d["scope_id"]),
            "ad_info": ads_map.get(d["ad_id"]),
            "all_outcome_reports": outs,
            "all_secondary_reports": secs,
            "video_segments": segments_by_deliv.get(did, []),
            "computed_decision_snapshot": snap,
        })

    limit_map: Dict[Tuple[str, str], float] = {}
    for lim in ad_limits:
        if lim.get("max_spend_usd") is not None:
            limit_map[(lim["ad_id"], lim["scope_id"])] = float(lim["max_spend_usd"])

    minimize = is_minimize_objective(objective)
    candidates = []
    for m in canonical_metrics:
        sid = m["scope"]["scope_id"]
        aid = m["ad_variant_id"]
        sc = scope_map.get(sid) or {}
        if sc.get("eligible") != 1:
            continue
        sc_cap = float(sc.get("max_spend_usd") or 0)
        if sc_cap <= 0:
            continue
        if m["primary"]["status"] != "confirmed" or m["primary"]["value"] is None:
            continue
        if m["secondary"]["status"] != "confirmed" or m["secondary"]["meets_limit"] is not True:
            continue
        ad_cap = limit_map.get((aid, sid), sc_cap)
        max_alloc = min(sc_cap, ad_cap)
        if max_alloc <= 0:
            continue
        score_key = float(m["primary"]["value"]) if minimize else -float(m["primary"]["value"])
        candidates.append((score_key, aid, sid, max_alloc))

    candidates.sort(key=lambda x: (x[0], x[1]))

    remaining = budget_usd
    used_scopes = set()
    recommended_allocs: List[Dict[str, Any]] = []
    for _, aid, sid, max_alloc in candidates:
        if sid in used_scopes or remaining <= 0:
            continue
        alloc = min(remaining, max_alloc)
        if alloc > 0:
            alloc_clean = int(round(alloc)) if abs(alloc - round(alloc)) < 1e-6 else round(alloc, 2)
            recommended_allocs.append({
                "ad_variant_id": aid,
                "scope": {"scope_id": sid},
                "allocation_usd": alloc_clean,
            })
            used_scopes.add(sid)
            remaining = round(remaining - alloc_clean, 2)

    rec_unalloc = int(round(remaining)) if abs(remaining - round(remaining)) < 1e-6 else round(remaining, 2)

    ab_grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in ab_rows:
        ab_grouped.setdefault(row["comparison_id"], []).append(row)

    valid_source_ids = set()
    valid_source_ids.add(case_id)
    valid_source_ids.update(scope_map.keys())
    valid_source_ids.update(ads_map.keys())
    valid_source_ids.update(l["limit_id"] for l in ad_limits)
    valid_source_ids.update(d["delivery_id"] for d in deliveries)
    valid_source_ids.update(ab_grouped.keys())
    for d in enriched_deliveries:
        for o in d["all_outcome_reports"]:
            valid_source_ids.add(o["report_id"])
        for s in d["all_secondary_reports"]:
            valid_source_ids.add(s["report_id"])
        for v in d["video_segments"]:
            valid_source_ids.add(v["segment_report_id"])

    return {
        "request": request_row,
        "budget_usd": budget_usd,
        "campaign_brief": brief,
        "case_scopes": scopes,
        "all_scopes": list(scope_map.values()),
        "ads": list(ads_map.values()),
        "ad_limits": ad_limits,
        "deliveries": enriched_deliveries,
        "canonical_decision_metrics": canonical_metrics,
        "recommended_allocations": recommended_allocs,
        "recommended_unallocated_usd": rec_unalloc,
        "ab_tests": ab_grouped,
        "valid_source_ids": sorted(valid_source_ids),
    }


def _build_seed_evidence_refs(evidence: Dict[str, Any]) -> List[Dict[str, str]]:
    req = evidence["request"]
    case_scope_ids = {s["scope_id"] for s in evidence["case_scopes"]}
    refs: List[Dict[str, str]] = [{
        "source_id": req["case_id"],
        "detail": f"Objective {req['objective']}, budget ${req['budget_usd']}, cutoff {req['as_of']}.",
    }]
    for sc in evidence["case_scopes"]:
        refs.append({
            "source_id": sc["scope_id"],
            "detail": f"Scope eligible={sc.get('eligible')}, max_spend_usd=${sc.get('max_spend_usd')}.",
        })
    for lim in evidence["ad_limits"]:
        refs.append({
            "source_id": lim["limit_id"],
            "detail": f"Ad {lim['ad_id']} in {lim['scope_id']} capped at ${lim.get('max_spend_usd')}.",
        })
    for cid in evidence["ab_tests"]:
        refs.append({
            "source_id": cid,
            "detail": f"A/B comparison {cid} reported by cutoff.",
        })
    for d in evidence["deliveries"]:
        if d["scope_id"] not in case_scope_ids:
            continue
        refs.append({
            "source_id": d["delivery_id"],
            "detail": f"{d['ad_id']} in {d['scope_id']} on {d['delivery_date']} spent ${d['spend_usd']}.",
        })
        for o in d["all_outcome_reports"][-1:]:
            refs.append({
                "source_id": o["report_id"],
                "detail": f"Outcome report for {d['ad_id']} in {d['scope_id']}: count={o.get('count')}.",
            })
        for s in d["all_secondary_reports"][-1:]:
            refs.append({
                "source_id": s["report_id"],
                "detail": f"Secondary report for {d['ad_id']} in {d['scope_id']}: {s.get('numerator')}/{s.get('denominator')}.",
            })
        for v in d["video_segments"]:
            if v.get("notes"):
                refs.append({
                    "source_id": v["segment_report_id"],
                    "detail": f"Video segment {v['timestamp_range']}: {v['notes']}",
                })
    return refs


def validate_and_reconcile_plan(
    plan: Dict[str, Any],
    evidence: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Deterministic guardrail check & reconciliation before writing CSV."""
    issues: List[str] = []
    budget = float(evidence["budget_usd"])
    scope_map = {s["scope_id"]: s for s in evidence["case_scopes"]}
    limit_map: Dict[Tuple[str, str], float] = {}
    for lim in evidence["ad_limits"]:
        if lim.get("max_spend_usd") is not None:
            limit_map[(lim["ad_id"], lim["scope_id"])] = float(lim["max_spend_usd"])

    confirmed_pass: set = set()
    for m in evidence["canonical_decision_metrics"]:
        pair = (m["ad_variant_id"], m["scope"]["scope_id"])
        if m["secondary"]["status"] == "confirmed" and m["secondary"]["meets_limit"] is True and m["primary"]["status"] == "confirmed":
            confirmed_pass.add(pair)

    clean_allocs = []
    total_alloc = 0.0
    used_scopes = set()
    for item in plan.get("allocations_json", []):
        ad_id = item.get("ad_variant_id")
        scope_obj = item.get("scope") or {}
        scope_id = scope_obj.get("scope_id") if isinstance(scope_obj, dict) else None
        amt = float(item.get("allocation_usd") or 0)

        if amt <= 0 or scope_id in used_scopes:
            continue
        if scope_id not in scope_map or scope_map[scope_id].get("eligible") != 1:
            issues.append(f"Removed ineligible or unknown scope allocation: {ad_id} @ {scope_id}")
            continue
        if (ad_id, scope_id) not in confirmed_pass:
            issues.append(f"Blocked allocation without confirmed passing guardrail: {ad_id} @ {scope_id}")
            continue

        sc_cap = scope_map[scope_id].get("max_spend_usd")
        if sc_cap is not None and amt > float(sc_cap):
            issues.append(f"Capped {ad_id}@{scope_id} from {amt} to scope max {sc_cap}")
            amt = float(sc_cap)
        ad_cap = limit_map.get((ad_id, scope_id))
        if ad_cap is not None and amt > ad_cap:
            issues.append(f"Capped {ad_id}@{scope_id} from {amt} to ad_limit {ad_cap}")
            amt = ad_cap

        if total_alloc + amt > budget + 1e-6:
            amt = max(0.0, round(budget - total_alloc, 2))
            issues.append(f"Trimmed {ad_id}@{scope_id} to stay within total budget {budget}")

        if amt > 0:
            amt_clean = int(round(amt)) if abs(amt - round(amt)) < 1e-6 else round(amt, 2)
            clean_allocs.append({
                "ad_variant_id": ad_id,
                "scope": {"scope_id": scope_id},
                "allocation_usd": amt_clean,
            })
            used_scopes.add(scope_id)
            total_alloc += amt_clean

    if not clean_allocs and evidence["recommended_allocations"]:
        clean_allocs = evidence["recommended_allocations"]
        total_alloc = sum(float(x["allocation_usd"]) for x in clean_allocs)
        issues.append("Used deterministic optimal allocation fallback.")

    unalloc = round(budget - total_alloc, 2)
    if abs(unalloc - round(unalloc)) < 1e-6:
        unalloc = int(round(unalloc))

    plan["allocations_json"] = clean_allocs
    plan["unallocated_budget_usd"] = unalloc

    if evidence["canonical_decision_metrics"]:
        plan["decision_metrics_json"] = evidence["canonical_decision_metrics"]

    valid_ids = set(evidence["valid_source_ids"])
    clean_refs = []
    seen_sids = set()
    for ref in plan.get("evidence_refs_json", []):
        sid = ref.get("source_id")
        if sid in valid_ids and sid not in seen_sids:
            clean_refs.append({"source_id": sid, "detail": ref.get("detail", "")})
            seen_sids.add(sid)
        elif sid not in valid_ids:
            issues.append(f"Dropped unverified evidence source_id: {sid}")

    for seed in _build_seed_evidence_refs(evidence):
        if seed["source_id"] not in seen_sids:
            clean_refs.append(seed)
            seen_sids.add(seed["source_id"])

    plan["evidence_refs_json"] = clean_refs

    rat = (plan.get("rationale") or "").replace(chr(10), " ").strip()
    if not rat:
        if clean_allocs:
            parts = [f"${a['allocation_usd']} to {a['ad_variant_id']} in {a['scope']['scope_id']}" for a in clean_allocs]
            rat = f"Allocated {', '.join(parts)}, leaving ${unalloc} unallocated after enforcing spend caps and confirmed guardrail limits."
        else:
            rat = f"Left full ${unalloc} unallocated because no eligible scope had a confirmed ad passing the secondary guardrail within spend limits."
        issues.append("Synthesized fallback rationale.")
    plan["rationale"] = rat

    return plan, issues
