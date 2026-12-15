# Evaluation Report

- **Total Cases Evaluated:** 2
- **Passed All Evidence, Reasoning & Decision Checks:** 2/2 (100.0%)

| case_id | Verdict | Steps | Reason |
| --- | --- | --- | --- |
| case_sample_001 | PASS | independent_sqlite_audit -> cutoff_and_cap_check -> budget_reconciliation | Verified 14 valid evidence refs, 3 decision metrics, $500 allocated + $500 unallocated = $1000 budget. / gold_exact_alloc_match=True (pred_unalloc=500.0, gold_unalloc=500.0) |
| case_sample_002 | PASS | independent_sqlite_audit -> cutoff_and_cap_check -> budget_reconciliation | Verified 9 valid evidence refs, 2 decision metrics, $500 allocated + $300 unallocated = $800 budget. / gold_exact_alloc_match=True (pred_unalloc=300.0, gold_unalloc=300.0) |
