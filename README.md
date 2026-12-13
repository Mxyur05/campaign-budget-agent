# Campaign Budget Allocation Agent

An AI agent and automated evaluation pipeline built for **HackerRank Orchestrate (December 2026)** to recommend cross-channel ad budget allocations across client campaigns while enforcing primary KPIs, secondary metric caps, and point-in-time data cutoffs.

> Original challenge brief and submission guidelines are archived in [`CHALLENGE.md`](./CHALLENGE.md) and [`problem_statement.md`](./problem_statement.md).

## What It Does

Given client briefs, campaign performance records, and creative variants (copy, image, and video assets), the pipeline:

1. **Retrieves point-in-time evidence (`code/tools.py`):** Queries campaign metrics and creative details while enforcing `as_of` cutoffs and `settles_on` settlement rules so unsettled or post-cutoff records never leak into decisions.
2. **Synthesizes & reconciles allocations (`code/agent.py`, `code/main.py`):** Combines structured LLM reasoning with deterministic guardrails to rank eligible ads on the client's primary KPI, enforce secondary metric limits (such as return-rate or cost caps), and leave unsupported spend in `unallocated_budget_usd`.
3. **Evaluates end-to-end quality (`code/evaluator.py`):** Validates output schema compliance, source ID grounding, budget reconciliation, and constraint adherence, generating summary reports under `code/evaluation/`.

## Repository Structure

    ├── code/
    │   ├── agent.py          # Multi-provider LLM orchestration & decision synthesis
    │   ├── tools.py          # Brief, metrics, and creative asset retrieval tools
    │   ├── main.py           # Batch runner producing predictions CSV
    │   ├── evaluator.py      # Automated evaluation & guardrail checks
    │   ├── requirements.txt  # Python dependencies
    │   ├── README.md         # Detailed CLI flags and module notes
    │   └── evaluation/       # Evaluation reports and sample outputs
    ├── dataset/              # Input marketing requests, media, and JSON schemas
    ├── CHALLENGE.md          # Original HackerRank Orchestrate starter README
    ├── problem_statement.md  # Full problem specification and output schema
    └── README.md

## Setup & Usage

1. **Create a virtual environment and install dependencies:**

       python -m venv .venv
       .venv\Scripts\activate
       pip install -r code/requirements.txt

2. **Set at least one model provider API key in `.env`:**

       GEMINI_API_KEY=your_key_here
       # Supported alternatives: GROQ_API_KEY, OPENAI_API_KEY, OPENROUTER_API_KEY

3. **Run the agent and evaluator:**

       python code/main.py
       python code/evaluator.py

   See [`code/README.md`](./code/README.md) for full CLI arguments and configuration options.

## Known Limitations & Planned v2 Improvements

- **Independent evaluator retrieval:** Decouple evaluator data lookups from agent retrieval helpers to prevent shared-logic blind spots.
- **Transient API error handling in media cache:** Avoid persisting fallback error strings into `code/cache/` so transient 400/rate-limit errors retry cleanly on subsequent runs.
- **Fallback validator test coverage:** Add unit tests covering API timeout/error fallback paths and secondary-metric assertions across edge-case campaigns.