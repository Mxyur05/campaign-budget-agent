# Campaign Budget Allocation Agent

![Python](https://img.shields.io/badge/Python-3.14-blue?logo=python&logoColor=white)
![LLM](https://img.shields.io/badge/LLM-Gemini%20%7C%20Groq%20%7C%20OpenAI-412991)
![Validation](https://img.shields.io/badge/Validation-Pydantic%20v2-E92063)
![Challenge](https://img.shields.io/badge/HackerRank-Orchestrate%20Dec%202026-00EA64)

An AI agent and automated evaluation pipeline built for **HackerRank Orchestrate (December 2026)** to recommend cross-channel ad budget allocations across client campaigns while enforcing primary KPIs, secondary metric caps, and point-in-time data cutoffs.

> Original challenge brief and submission rules are archived in [`CHALLENGE.md`](./CHALLENGE.md) and [`problem_statement.md`](./problem_statement.md).

---

## System Architecture

```mermaid
flowchart LR
    subgraph Inputs["1. Inputs (dataset/)"]
        REQ["marketing_requests.csv (500 Scored Briefs)"]
        DATA["Campaign & Ad Performance Records"]
        MEDIA["Creative Assets (Copy, Image, Video)"]
    end

    subgraph Engine["2. Agent & Guardrail Pipeline (code/)"]
        MAIN["main.py (Async Batch Runner)"]
        TOOLS["tools.py (Point-in-Time Retrieval)"]
        AGENT["agent.py (Multi-LLM + Media Cache)"]
        GUARD["Deterministic Budget Reconciler"]
    end

    subgraph Outputs["3. Outputs & Verification"]
        CSV["output.csv (Schema-Valid JSON)"]
        EVAL["evaluator.py (500/500 Constraint Audit)"]
        REP["code/evaluation/ Summary Reports"]
    end

    REQ --> MAIN
    DATA --> TOOLS
    MEDIA --> AGENT
    MAIN <--> TOOLS
    MAIN <--> AGENT
    AGENT --> GUARD
    GUARD --> CSV
    CSV --> EVAL
    EVAL --> REP
```

---

## Decision & Guardrail Pipeline

Every request passes through a strict evidence-gating and budget-reconciliation sequence before predictions are written:

```mermaid
flowchart TD
    A["Load Client Brief & as_of Cutoff"] --> B["Filter Metrics & A/B Tests (<= as_of & Settled)"]
    B --> C["Inspect Creative Variants & Media Cache"]
    C --> D{"Any Ads Pass Secondary Guardrails?"}
    D -- "No" --> E["Route 100% Spend to unallocated_budget_usd"]
    D -- "Yes" --> F["Rank Eligible Ads by Primary KPI"]
    F --> G["Allocate Supported Budget & Leave Remainder Unallocated"]
    E --> H["Attach valid_source_ids & Emit Output JSON"]
    G --> H
```

---

## Key Engineering Highlights

| Component | Module | Responsibility |
| :--- | :--- | :--- |
| **Point-in-Time Data Gate** | `code/tools.py` | Enforces `as_of` cutoffs and `settles_on` settlement dates so future or unsettled metrics never leak into decisions. |
| **Multi-Provider Synthesis** | `code/agent.py` | Dynamically resolves Gemini, Groq, OpenAI, or OpenRouter backends and caches visual creative inspections. |
| **Deterministic Reconciliation** | `code/agent.py` | Enforces primary KPI ordering, secondary metric limits (return-rate/cost caps), and exact budget conservation. |
| **Async Batch Runner** | `code/main.py` | Runs `sample` or full 500-case evaluation batches with configurable concurrency and smoke-test row limits. |
| **Automated Verifier** | `code/evaluator.py` | Audits JSON schema validity, `valid_source_ids` grounding, and constraint compliance (`500/500 PASS`). |

---

## Repository Structure

    ├── code/
    │   ├── agent.py          # Multi-provider LLM orchestration & budget reconciliation
    │   ├── tools.py          # Brief, metrics, A/B test, and creative asset retrieval tools
    │   ├── main.py           # CLI batch runner generating output.csv
    │   ├── evaluator.py      # Automated schema, citation, and guardrail verifier
    │   ├── requirements.txt  # Python dependencies
    │   ├── README.md         # Detailed CLI flags and module notes
    │   └── evaluation/       # Evaluation reports and sample outputs
    ├── dataset/              # Input marketing requests, media assets, and JSON schemas
    ├── CHALLENGE.md          # Original HackerRank Orchestrate starter README
    ├── problem_statement.md  # Full problem specification and output schema
    └── README.md

---

## Setup & CLI Usage

1. **Create a virtual environment and install dependencies:**

       python -m venv .venv
       .venv\Scripts\activate
       pip install -r code/requirements.txt

2. **Configure at least one LLM provider key in `.env`:**

       GEMINI_API_KEY=your_key_here
       # Supported alternatives: GROQ_API_KEY, OPENAI_API_KEY, OPENROUTER_API_KEY

3. **Run the agent and evaluator:**

       # Smoke test on 5 rows
       python code/main.py --mode sample --limit 5

       # Full 500-request run with 10 concurrent workers
       python code/main.py --mode full --concurrency 10

       # Verify output schema, citations, and budget constraints
       python code/evaluator.py

   See [`code/README.md`](./code/README.md) for additional module details.

---

## Known Limitations & Planned v2 Improvements

- **Independent evaluator retrieval:** Decouple evaluator data lookups from agent retrieval helpers to prevent shared-logic blind spots.
- **Transient API error handling in media cache:** Avoid persisting fallback error strings into `code/cache/` so transient 400 or rate-limit errors retry cleanly on subsequent runs.
- **Fallback validator test coverage:** Add unit tests covering API timeout/error fallback paths and secondary-metric assertions across edge-case campaigns.