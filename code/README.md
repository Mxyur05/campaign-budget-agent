# Marketing Agency Budget & Creative Decision Agent

## Setup

    python -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    $env:GEMINI_API_KEY="your-key"

## Reproduce output.csv

From the repository root:

    python code/main.py --mode full --concurrency 10

## Architecture & Evaluation

1. Cutoff-Filtered Evidence Retrieval (tools.py): Queries campaign briefs and all 8 SQLite databases strictly enforcing as_of cutoffs and deterministically computing primary KPIs, secondary guardrail rates, A/B comparisons, and video segment timestamps.
2. Multimodal Creative Inspection (agent.py): Inspects ad copy, CTAs, video segment retention metrics, and local creative media files using a Vision-Language Model.
3. Structured Plan Synthesis & Guardrails (agent.py, tools.py): Synthesizes structured JSON plans and enforces scope eligibility, secondary limits, spend caps, budget reconciliation, and verified evidence IDs.
4. Evaluator & Usage Reports (evaluator.py): Evaluates every case across Evidence, Reasoning, and Decision checks, writing evaluation/evaluation.md, evaluation/usage_report.md, and traces.
