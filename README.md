

https://github.com/user-attachments/assets/0fd3680a-3956-443a-a3d8-f77b0390157f

﻿# Campaign Budget Allocation Agent

An AI agent and automated verification pipeline built in Python to recommend cross-channel ad budget allocations across client campaigns while enforcing primary KPIs, secondary metric caps, and strict point-in-time data cutoffs.

---

## System Architecture

Every campaign request passes through an evidence-gating, multi-provider synthesis, and deterministic reconciliation pipeline before predictions are written:

```mermaid
flowchart LR
    subgraph Inputs["1. Inputs (dataset/)"]
        REQ["Campaign Requests (CSV / JSON)"]
        DATA["Campaign & Ad Performance Records"]
        MEDIA["Creative Assets (Copy, Image, Video)"]
    end

    subgraph Engine["2. Agent & Guardrail Pipeline (code/)"]
        MAIN["main.py (Async Batch Runner)"]
        TOOLS["tools.py (Point-in-Time Data Gate)"]
        AGENT["agent.py (Multi-LLM + Media Cache)"]
        GUARD["Deterministic Budget Reconciler"]
    end

    subgraph Outputs["3. Outputs & Verification"]
        CSV["output.csv (Schema-Valid JSON)"]
        EVAL["evaluator.py (Independent Constraint Audit)"]
        REP["code/evaluation/ (Summary Reports)"]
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

## Key Engineering Highlights

| Component | Module | Responsibility |
| :--- | :--- | :--- |
| **Point-in-Time Data Gate** | `code/tools.py` | Enforces `as_of` cutoffs and `settles_on` settlement dates so future or unsettled metrics never leak into decisions. |
| **Multi-Provider Synthesis** | `code/agent.py` | Dynamically resolves Gemini, Groq, OpenAI, or OpenRouter backends and caches validated visual creative inspections. |
| **Deterministic Reconciliation** | `code/agent.py` | Enforces primary KPI ordering, secondary metric limits (return-rate/CPA caps), and exact budget conservation. |
| **Async Batch Runner** | `code/main.py` | Executes sample or full evaluation batches with configurable worker concurrency and row limits. |
| **Independent Verifier** | `code/evaluator.py` | Independently audits JSON schema validity, `valid_source_ids` grounding, leakage prevention, and constraint compliance. |

---

## Repository Structure

```text
├── code/
│   ├── agent.py          # Multi-provider LLM orchestration & deterministic budget reconciliation
│   ├── tools.py          # Brief, metrics, A/B test, and creative asset retrieval tools
│   ├── main.py           # Async CLI batch runner generating output.csv
│   ├── evaluator.py      # Independent schema, citation, leakage, and guardrail verifier
│   ├── requirements.txt  # Python dependencies
│   └── evaluation/       # Sample evaluation reports
├── dataset/
│   └── build_sample_dataset.py  # Generates synthetic CSV & SQLite fixtures
├── tests/
│   └── test_guardrails.py    # Unit tests for cutoff gates, budget caps, and cache resilience
└── README.md
```

---

## Setup & CLI Usage

1. **Create a virtual environment and install dependencies:**
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r code/requirements.txt
   ```

2. **Configure at least one LLM provider key in `.env`:**
   ```env
   GEMINI_API_KEY=your_key_here
   # Supported alternatives: GROQ_API_KEY, OPENAI_API_KEY, OPENROUTER_API_KEY
   ```

3. **Run the agent, verifier, and test suite:**
   ```bash
   # Smoke test on sample requests
   python code/main.py --mode sample --limit 5

   # Full batch run with concurrent workers
   python code/main.py --mode full --concurrency 10

   # Run independent schema, citation, and leakage verification
   python code/evaluator.py

   # Run unit tests
   pytest
   ```

---

## License

Released under the [MIT License](LICENSE).
