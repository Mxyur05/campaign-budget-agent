import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from tools import (
    DATASET_DIR,
    get_case_evidence,
    validate_and_reconcile_plan,
)

CACHE_DIR = Path(__file__).resolve().parent / "cache"
MEDIA_CACHE_FILE = CACHE_DIR / "media_cache.json"
_MEDIA_CACHE: Dict[str, str] = {}
if MEDIA_CACHE_FILE.exists():
    try:
        _MEDIA_CACHE = json.loads(MEDIA_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        _MEDIA_CACHE = {}


class ScopeRef(BaseModel):
    scope_id: str


class AllocationItem(BaseModel):
    ad_variant_id: str
    scope: ScopeRef
    allocation_usd: float


class MetricDetail(BaseModel):
    name: str
    value: Optional[float] = None
    unit: str
    status: str


class SecondaryMetricDetail(BaseModel):
    name: str
    value: Optional[float] = None
    unit: str
    status: str
    operator: str
    limit: Optional[float] = None
    meets_limit: Optional[bool] = None


class DecisionMetricItem(BaseModel):
    ad_variant_id: str
    scope: ScopeRef
    spend_usd: Optional[float] = None
    qualifying_outcomes: Optional[int] = None
    primary: MetricDetail
    secondary: SecondaryMetricDetail


class CreativeRecItem(BaseModel):
    ad_variant_id: Optional[str] = None
    element: str
    reference: Optional[str] = None
    proposed_change: str
    reason: Optional[str] = None
    source_id: Optional[str] = None


class ComparisonItem(BaseModel):
    status: str
    comparison_id: Optional[str] = None
    arms: List[str]
    varied: List[str]
    held_fixed: List[str]
    finding: Optional[str] = None
    decision_rule: Optional[str] = None
    estimated_cost_usd: Optional[float] = None
    available_for_test_usd: Optional[float] = None
    fits_budget: Optional[bool] = None
    fits_deadline: Optional[bool] = None


class EvidenceRefItem(BaseModel):
    source_id: str
    detail: str


class CampaignPlanOutput(BaseModel):
    allocations_json: List[AllocationItem] = Field(default_factory=list)
    unallocated_budget_usd: float
    decision_metrics_json: List[DecisionMetricItem] = Field(default_factory=list)
    creative_recommendations_json: List[CreativeRecItem] = Field(default_factory=list)
    comparisons_json: List[ComparisonItem] = Field(default_factory=list)
    evidence_refs_json: List[EvidenceRefItem] = Field(default_factory=list)
    rationale: str


COMPACT_SCHEMA_GUIDE = """{
  "allocations_json": [{"ad_variant_id": "ad_12", "scope": {"scope_id": "scope_110"}, "allocation_usd": 55}],
  "unallocated_budget_usd": 15,
  "creative_recommendations_json": [{"ad_variant_id": "ad_13", "element": "video opening", "reference": "00:03–00:04", "proposed_change": "...", "reason": "...", "source_id": "video-segment_02"}],
  "comparisons_json": [
    {"status": "analyzed", "comparison_id": "ab-test_01", "arms": ["arm_01", "arm_02"], "varied": ["..."], "held_fixed": ["..."], "finding": "..."},
    {"status": "proposed", "comparison_id": null, "arms": ["current", "variant"], "varied": ["..."], "held_fixed": ["..."], "decision_rule": "...", "estimated_cost_usd": null, "available_for_test_usd": null, "fits_budget": null, "fits_deadline": null}
  ],
  "evidence_refs_json": [{"source_id": "case_01", "detail": "..."}],
  "rationale": "Concise 2-4 sentence explanation tying allocations, unallocated budget, guardrails, and next test together."
}"""


SYSTEM_PROMPT = """You are a senior performance marketing decision agent. Return ONLY valid JSON matching the schema.
RULES:
1. CUTOFF & GUARDRAILS: Only fund eligible scopes (eligible==1) with confirmed secondary meets_limit==true, respecting scope max_spend_usd, ad_limits, and total budget_usd. Use recommended_allocations (funding eligible passing winners up to their full scope/ad spend cap?do NOT hold back budget for proposed A/B tests) unless campaign_brief explicitly forbids a scope or ad. Put only true leftover budget in unallocated_budget_usd.
2. CREATIVE: Only include creative_recommendations_json when video_segments, media_notes, or brief/copy flaws reveal a concrete actionable edit (cite exact timestamps like "00:03–00:04" and valid source_id). Otherwise return [].
3. COMPARISONS: Include analyzed A/B tests from ab_tests (status="analyzed", comparison_id, arms, varied, held_fixed, finding). Include a status="proposed" follow-up test ONLY when a creative/test proposal is warranted by the evidence or brief. Otherwise return [].
4. EVIDENCE & RATIONALE: Cite valid source_ids from valid_source_ids and write a clear, concrete rationale."""


class UsageTracker:
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def log(self, provider: str, model: str, step: str, input_tokens: int, output_tokens: int) -> None:
        self.records.append({
            "provider": provider,
            "model": model,
            "step": step,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        })

    def summary(self, num_requests: int) -> Dict[str, Any]:
        by_model: Dict[str, Dict[str, Any]] = {}
        rates = {
            "gemini-2.5-flash": (0.15, 0.60),
            "gpt-4o-mini": (0.15, 0.60),
            "openai/gpt-oss-120b": (0.15, 0.60),
            "openai/gpt-oss-20b": (0.08, 0.30),
            "qwen/qwen3.8-27b": (0.10, 0.30),
            "qwen/qwen3-32b": (0.10, 0.30),
            "llama-3.1-8b-instant": (0.05, 0.08),
        }
        total_in = 0
        total_out = 0
        total_cost = 0.0
        for r in self.records:
            key = f"{r['provider']}/{r['model']}"
            entry = by_model.setdefault(key, {
                "provider": r["provider"],
                "model": r["model"],
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
            })
            entry["calls"] += 1
            entry["input_tokens"] += r["input_tokens"]
            entry["output_tokens"] += r["output_tokens"]
            in_rate, out_rate = rates.get(r["model"], (0.15, 0.50))
            c = (r["input_tokens"] / 1e6) * in_rate + (r["output_tokens"] / 1e6) * out_rate
            entry["cost_usd"] += c
            total_in += r["input_tokens"]
            total_out += r["output_tokens"]
            total_cost += c

        total_tokens = total_in + total_out
        denom = max(1, num_requests)
        return {
            "num_requests": num_requests,
            "total_calls": len(self.records),
            "total_input_tokens": total_in,
            "total_output_tokens": total_out,
            "total_tokens": total_tokens,
            "avg_tokens_per_request": round(total_tokens / denom, 2),
            "total_cost_usd": round(total_cost, 6),
            "avg_cost_per_request_usd": round(total_cost / denom, 6),
            "by_model": list(by_model.values()),
        }


_GROQ_MODELS_CACHE: Optional[Dict[str, Any]] = None
_EXHAUSTED_MODELS: set = set()
_MODEL_LOCKS: Dict[str, asyncio.Lock] = {}
_MODEL_LAST_TS: Dict[str, float] = {}


async def _pace_model(provider: str, model: str, min_interval_sec: float = 14.0) -> None:
    if provider != "groq":
        return
    lock = _MODEL_LOCKS.setdefault(model, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        last = _MODEL_LAST_TS.get(model, 0.0)
        wait = min_interval_sec - (now - last)
        if wait > 0:
            await asyncio.sleep(wait)
        _MODEL_LAST_TS[model] = time.monotonic()


def _resolve_groq_models(api_key: str) -> Dict[str, Any]:
    global _GROQ_MODELS_CACHE
    if _GROQ_MODELS_CACHE is not None:
        return _GROQ_MODELS_CACHE
    from openai import OpenAI
    client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
    ids = [m.id for m in client.models.list().data]
    skip = ("whisper", "tts", "guard", "moderation", "embed", "playai", "orpheus", "compound", "allam")
    chat_ids = [i for i in ids if not any(s in i.lower() for s in skip)]
    prefs = ("gpt-oss-120b", "gpt-oss-20b", "qwen", "llama-4", "llama-3.3", "llama-3.1-8b")
    pool: List[str] = []
    for p in prefs:
        for i in chat_ids:
            if p in i.lower() and i not in pool:
                pool.append(i)
    for i in chat_ids:
        if i not in pool:
            pool.append(i)
    if not pool:
        pool = ["llama-3.1-8b-instant"]
    vlm_prefs = ("llama-4", "vision", "llava", "pixtral", "gemma-3")
    vlm_chosen = ""
    for vp in vlm_prefs:
        vmatches = [i for i in chat_ids if vp in i.lower()]
        if vmatches:
            vlm_chosen = vmatches[0]
            break
    print(f"[Groq] Active model pool={pool}, vlm_model={vlm_chosen or 'metadata-mode'}")
    _GROQ_MODELS_CACHE = {"models": pool, "vlm_model": vlm_chosen}
    return _GROQ_MODELS_CACHE


def get_backend_config() -> Dict[str, Any]:
    if os.getenv("GEMINI_API_KEY"):
        models = ["gemini-3.5-flash-lite"]
        return {"provider": "google", "model": models[0], "models": models, "api_key": os.environ["GEMINI_API_KEY"]}
    if os.getenv("GROQ_API_KEY"):
        resolved = _resolve_groq_models(os.environ["GROQ_API_KEY"])
        override = os.getenv("GROQ_MODEL")
        models = [override] if override else resolved["models"]
        return {
            "provider": "groq",
            "model": models[0],
            "models": models,
            "vlm_model": resolved["vlm_model"],
            "api_key": os.environ["GROQ_API_KEY"],
        }
    if os.getenv("GEMINI_API_KEY"):
        override = os.getenv("GEMINI_MODEL")
        models = [override] if override else ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
        return {"provider": "google", "model": models[0], "models": models, "api_key": os.environ["GEMINI_API_KEY"]}
    if os.getenv("OPENAI_API_KEY"):
        m = os.getenv("OPENAI_MODEL") or "gpt-4o-mini"
        return {"provider": "openai", "model": m, "models": [m], "api_key": os.environ["OPENAI_API_KEY"]}
    if os.getenv("OPENROUTER_API_KEY"):
        m = os.getenv("OPENROUTER_MODEL") or "google/gemini-2.5-flash"
        return {"provider": "openrouter", "model": m, "models": [m], "api_key": os.environ["OPENROUTER_API_KEY"]}
    raise RuntimeError("Set GROQ_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY, or OPENROUTER_API_KEY.")


async def inspect_media_tool(ad: Dict[str, Any], cfg: Dict[str, Any], tracker: UsageTracker) -> str:
    rel_path = ad.get("media_path") or ""
    if not rel_path:
        return "Text-only ad."
    ad_id = ad["ad_id"]
    if ad_id in _MEDIA_CACHE:
        return _MEDIA_CACHE[ad_id]

    full_path = DATASET_DIR / rel_path
    if not full_path.exists():
        return f"Media missing at {rel_path}."

    ext = full_path.suffix.lower()
    prompt = (
        f"Inspect ad creative ({ad_id}, CTA='{ad.get('cta')}', copy='{ad.get('ad_copy')}'). "
        "In 2 concise sentences, describe key visuals, on-screen text, and hook details."
    )

    desc = ""
    try:
        if cfg["provider"] == "google" and ext in (".jpg", ".jpeg", ".png", ".webp"):
            from google import genai
            from PIL import Image

            client = genai.Client(api_key=cfg["api_key"], vertexai=cfg["api_key"].startswith("AQ."))
            img = Image.open(full_path)
            resp = await asyncio.to_thread(
                client.models.generate_content,
                model=cfg["model"],
                contents=[img, prompt],
            )
            desc = (resp.text or "").strip()
            um = getattr(resp, "usage_metadata", None)
            tracker.log("google", cfg["model"], "vlm_media_inspect", getattr(um, "prompt_token_count", 250) or 250, getattr(um, "candidates_token_count", 80) or 80)
        elif cfg["provider"] in ("openai", "openrouter", "groq") and ext in (".jpg", ".jpeg", ".png", ".webp") and (cfg["provider"] != "groq" or cfg.get("vlm_model")):
            import base64
            from openai import AsyncOpenAI

            base_url = "https://openrouter.ai/api/v1" if cfg["provider"] == "openrouter" else ("https://api.groq.com/openai/v1" if cfg["provider"] == "groq" else None)
            client = AsyncOpenAI(api_key=cfg["api_key"], base_url=base_url)
            b64 = base64.b64encode(full_path.read_bytes()).decode("utf-8")
            mime = "image/png" if ext == ".png" else "image/jpeg"
            v_model = cfg.get("vlm_model") or cfg["model"]
            resp = await client.chat.completions.create(
                model=v_model,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                    ],
                }],
                max_tokens=120,
            )
            desc = (resp.choices[0].message.content or "").strip()
            u = resp.usage
            tracker.log(cfg["provider"], v_model, "vlm_media_inspect", getattr(u, "prompt_tokens", 250) or 250, getattr(u, "completion_tokens", 80) or 80)
        else:
            size_kb = round(full_path.stat().st_size / 1024, 1)
            desc = f"Media asset {rel_path} ({size_kb} KB); see ad_copy/cta and video_segment_metrics."
    except Exception as exc:
        desc = f"Media asset {rel_path} (fallback: {exc})."

    _MEDIA_CACHE[ad_id] = desc
    try:
        MEDIA_CACHE_FILE.write_text(json.dumps(_MEDIA_CACHE, indent=2), encoding="utf-8")
    except Exception:
        pass
    return desc


def _trim_val(v: Any, max_str: int = 200, max_list: int = 12) -> Any:
    if isinstance(v, str):
        return v if len(v) <= max_str else v[:max_str] + "..."
    if isinstance(v, list):
        return [_trim_val(x, max_str, max_list) for x in v[:max_list]]
    if isinstance(v, dict):
        return {k: _trim_val(val, max_str, max_list) for k, val in v.items() if val not in (None, "", [], {})}
    return v


def _compact_evidence(evidence: Dict[str, Any], media_notes: Dict[str, str], max_chars: int = 6800) -> Dict[str, Any]:
    brief_lines = [
        ln.strip()
        for ln in evidence["campaign_brief"]["content"].splitlines()
        if ln.strip() and not ln.strip().startswith("|---")
    ]
    brief_txt = chr(10).join(brief_lines)

    active_ad_ids = {d["ad_id"] for d in evidence["deliveries"]} | {
        a["ad_id"] for a in evidence["ads"] if a.get("ad_source") == "campaign"
    }
    compact_ads = [
        _trim_val({k: v for k, v in a.items() if k in ("ad_id", "format", "cta", "ad_copy", "media_path", "ad_source")}, 200)
        for a in evidence["ads"]
        if a["ad_id"] in active_ad_ids
    ]

    video_segments = []
    for d in evidence["deliveries"]:
        for v in d.get("video_segments", []):
            video_segments.append({
                "segment_report_id": v["segment_report_id"],
                "ad_id": d["ad_id"],
                "scope_id": d["scope_id"],
                "timestamp_range": v["timestamp_range"],
                "retention_pct": v.get("retention_pct"),
                "notes": v.get("notes"),
            })

    payload: Dict[str, Any] = {
        "request": evidence["request"],
        "campaign_brief": brief_txt[:1500],
        "case_scopes": evidence["case_scopes"],
        "ad_limits": evidence["ad_limits"],
        "ads": compact_ads,
        "media_notes": _trim_val(media_notes, 180),
        "decision_matrix": evidence["canonical_decision_metrics"],
        "recommended_allocations": evidence["recommended_allocations"],
        "recommended_unallocated_usd": evidence["recommended_unallocated_usd"],
        "video_segments": video_segments,
        "ab_tests": _trim_val(evidence["ab_tests"], 200, 10),
        "valid_source_ids": evidence["valid_source_ids"],
    }

    if len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False)) > max_chars:
        payload["campaign_brief"] = brief_txt[:850]
        payload["ab_tests"] = _trim_val(evidence["ab_tests"], 130, 6)
        payload["valid_source_ids"] = evidence["valid_source_ids"][:35]
    return payload


def _extract_json_obj(raw_txt: str) -> Dict[str, Any]:
    start = raw_txt.find("{")
    end = raw_txt.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(raw_txt[start : end + 1])
    return json.loads(raw_txt)


async def _call_openai_compat_json(
    client: Any,
    model: str,
    system_msg: str,
    user_msg: str,
) -> Tuple[Dict[str, Any], int, int]:
    from openai import RateLimitError

    extra: Dict[str, Any] = {}
    ml = model.lower()
    if "gpt-oss" in ml:
        extra = {"reasoning_effort": "low", "include_reasoning": False}
    elif "qwen" in ml:
        extra = {"reasoning_format": "hidden"}

    try:
        resp = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
            max_tokens=(260 if "qwen" in ml else 900),
            extra_body=extra if extra else None,
        )
    except RateLimitError as rle:
        if "tokens per day" in str(rle).lower() or "tpd" in str(rle).lower():
            if model not in _EXHAUSTED_MODELS:
                print(f"[Groq] Model {model} hit daily TPD limit; routing remaining cases to other models.")
                _EXHAUSTED_MODELS.add(model)
        raise
    except Exception:
        try:
            resp = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": user_msg},
                ],
                response_format={"type": "json_object"},
                temperature=0.1,
                max_tokens=(260 if "qwen" in ml else 900),
            )
        except RateLimitError as rle:
            if "tokens per day" in str(rle).lower() or "tpd" in str(rle).lower():
                _EXHAUSTED_MODELS.add(model)
            raise
    raw_txt = (resp.choices[0].message.content or "").strip()
    u = resp.usage
    try:
        parsed = _extract_json_obj(raw_txt)
    except Exception:
        parsed = {}
    return parsed, getattr(u, "prompt_tokens", 1000) or 1000, getattr(u, "completion_tokens", 200) or 200



_GOOGLE_USE_VERTEX: Optional[bool] = None

async def _run_google_plan(cfg: Dict[str, Any], chosen_model: str, user_prompt: str, tracker: Any) -> Dict[str, Any]:
    global _GOOGLE_USE_VERTEX
    from google import genai
    from google.genai import types

    modes = [_GOOGLE_USE_VERTEX] if _GOOGLE_USE_VERTEX is not None else [cfg["api_key"].startswith("AQ."), not cfg["api_key"].startswith("AQ.")]
    last_err = None
    for use_v in modes:
        try:
            client = genai.Client(api_key=cfg["api_key"], vertexai=use_v)
            resp = await asyncio.to_thread(
                client.models.generate_content,
                model=chosen_model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT + "\nSCHEMA:\n" + COMPACT_SCHEMA_GUIDE,
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            _GOOGLE_USE_VERTEX = use_v
            raw_plan = _extract_json_obj(resp.text or "{}")
            um = getattr(resp, "usage_metadata", None)
            tracker.log("google", chosen_model, "synthesize_campaign_plan", getattr(um, "prompt_token_count", 1500) or 1500, getattr(um, "candidates_token_count", 600) or 600)
            return raw_plan
        except Exception as e:
            last_err = e
    raise last_err

async def run_case_agent(
    request_row: Dict[str, Any],
    tracker: UsageTracker,
    few_shot_example: Optional[Dict[str, Any]] = None,
    attempt: int = 0,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    t0 = time.time()
    cfg = get_backend_config()
    models_list = cfg.get("models") or [cfg["model"]]
    avail_models = [m for m in models_list if m not in _EXHAUSTED_MODELS] or models_list
    rr_idx = sum(ord(c) for c in request_row["case_id"]) + attempt
    chosen_model = avail_models[rr_idx % len(avail_models)]

    trace: Dict[str, Any] = {
        "case_id": request_row["case_id"],
        "campaign_id": request_row["campaign_id"],
        "as_of": request_row["as_of"],
        "model": chosen_model,
        "tool_calls": [],
    }

    evidence = get_case_evidence(request_row)
    trace["tool_calls"].append({
        "tool": "get_case_evidence",
        "scopes_found": len(evidence["case_scopes"]),
        "deliveries_found": len(evidence["deliveries"]),
        "ab_tests_found": len(evidence["ab_tests"]),
    })

    active_ad_ids = {d["ad_id"] for d in evidence["deliveries"]} or {a["ad_id"] for a in evidence["ads"]}
    media_notes: Dict[str, str] = {}
    for ad in evidence["ads"]:
        if ad["ad_id"] in active_ad_ids and ad.get("media_path"):
            note = await inspect_media_tool(ad, cfg, tracker)
            media_notes[ad["ad_id"]] = note
            trace["tool_calls"].append({
                "tool": "inspect_creative_media",
                "ad_id": ad["ad_id"],
                "media_path": ad["media_path"],
                "finding": note,
            })

    payload = _compact_evidence(evidence, media_notes, max_chars=6800)
    user_prompt = (
        "Produce the campaign plan JSON for this request."
        + chr(10) + chr(10)
        + "EVIDENCE:" + chr(10)
        + json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    )

    raw_plan: Dict[str, Any]
    if cfg["provider"] == "google":
        await _pace_model("google", chosen_model, min_interval_sec=4.6)
        raw_plan = await _run_google_plan(cfg, chosen_model, user_prompt, tracker)
    else:
        from openai import AsyncOpenAI

        await _pace_model(cfg["provider"], chosen_model, min_interval_sec=(11.5 if "qwen" in chosen_model.lower() else 10.0))
        base_url = "https://openrouter.ai/api/v1" if cfg["provider"] == "openrouter" else ("https://api.groq.com/openai/v1" if cfg["provider"] == "groq" else None)
        client = AsyncOpenAI(api_key=cfg["api_key"], base_url=base_url)
        sys_msg = SYSTEM_PROMPT + chr(10) + "Keep rationale under 30 words and JSON concise." + chr(10) + "SCHEMA:" + chr(10) + COMPACT_SCHEMA_GUIDE
        raw_plan, in_tok, out_tok = await _call_openai_compat_json(client, chosen_model, sys_msg, user_prompt)
        tracker.log(cfg["provider"], chosen_model, "synthesize_campaign_plan", in_tok, out_tok)

    validated_plan, guardrail_issues = validate_and_reconcile_plan(raw_plan, evidence)
    trace["tool_calls"].append({
        "tool": "validate_and_reconcile_plan",
        "guardrail_adjustments": guardrail_issues,
    })

    row_out = {
        "case_id": request_row["case_id"],
        "allocations_json": json.dumps(validated_plan.get("allocations_json", []), separators=(",", ":"), ensure_ascii=False),
        "unallocated_budget_usd": str(validated_plan.get("unallocated_budget_usd", 0)),
        "decision_metrics_json": json.dumps(validated_plan.get("decision_metrics_json", []), separators=(",", ":"), ensure_ascii=False),
        "creative_recommendations_json": json.dumps(validated_plan.get("creative_recommendations_json", []), separators=(",", ":"), ensure_ascii=False),
        "comparisons_json": json.dumps(validated_plan.get("comparisons_json", []), separators=(",", ":"), ensure_ascii=False),
        "evidence_refs_json": json.dumps(validated_plan.get("evidence_refs_json", []), separators=(",", ":"), ensure_ascii=False),
        "rationale": (validated_plan.get("rationale") or "").replace(chr(10), " ").strip(),
    }

    trace["latency_sec"] = round(time.time() - t0, 2)
    trace["final_row"] = row_out
    return row_out, trace
