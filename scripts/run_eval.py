"""Run the 30-question evaluation and write a results report.

    python scripts/run_eval.py --mode offline            # deterministic, no API key needed
    GROQ_API_KEY=... python scripts/run_eval.py --mode llm

Each question is graded with explicit, automatic checks (expected intent, required
facts, forbidden content, product cards, policy sources, hand-off). Results are
written to eval/results/ as JSON and Markdown. Nothing here is estimated: the
report only contains what the run produced.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from aura.agent.service import ChatService  # noqa: E402
from aura.catalog.service import CatalogService  # noqa: E402
from aura.config import Settings  # noqa: E402
from aura.knowledge.store import KnowledgeBase  # noqa: E402

DATASET = ROOT / "eval" / "dataset.jsonl"
RESULTS = ROOT / "eval" / "results"


def grade(case: dict, result) -> list[str]:
    """Return failure categories (empty list = correct)."""
    answer = result.answer.lower()
    product_ids = [p["id"] for p in result.products]
    failures: list[str] = []
    if result.intent not in case.get("intents", [result.intent]):
        failures.append("wrong_route")
    if any(s.lower() not in answer for s in case.get("must_include", [])):
        failures.append("missing_fact")
    if case.get("must_include_any") and not any(s.lower() in answer for s in case["must_include_any"]):
        failures.append("missing_fact")
    if any(s.lower() in answer for s in case.get("must_not_include", [])):
        failures.append("forbidden_content")
    if any(pid not in product_ids for pid in case.get("product_ids", [])):
        failures.append("missing_product_card")
    if len(product_ids) < case.get("min_products", 0):
        failures.append("missing_product_card")
    if "max_products" in case and len(product_ids) > case["max_products"]:
        failures.append("unexpected_product_card")
    if "max_price" in case and any(float(p["price_min"]) > case["max_price"] for p in result.products):
        failures.append("filter_violation")
    if "color" in case and any(
        not any(case["color"] in (c or "").lower() for c in p["colors"]) for p in result.products
    ):
        failures.append("filter_violation")
    if case.get("source") and case["source"] not in [s["doc_id"] for s in result.sources]:
        failures.append("missing_source")
    if case.get("handoff") and not result.handoff_suggested:
        failures.append("missing_handoff")
    return sorted(set(failures))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["offline", "llm"], default="offline")
    parser.add_argument("--retriever", choices=["keyword", "chroma"], default="keyword")
    args = parser.parse_args()

    settings = Settings.from_env()
    settings = replace(settings, memory_backend="memory", retriever_backend=args.retriever,
                       rate_limit_session_per_minute=0, daily_token_budget=0)
    if args.mode == "offline":
        settings = replace(settings, groq_api_key="", llm_provider="none")
    elif not settings.llm_enabled:
        print("LLM mode needs GROQ_API_KEY in the environment or .env. Nothing was run.", file=sys.stderr)
        return 2

    catalog = CatalogService.from_path(settings.catalog_path)
    kb = KnowledgeBase(settings.knowledge_dir, backend=args.retriever, chroma_dir=settings.chroma_dir,
                       top_k=settings.retrieval_top_k, min_score=settings.retrieval_min_score)
    kb.rebuild()
    service = ChatService(settings, catalog, kb, checkpointer=InMemorySaver())

    cases = [json.loads(line) for line in DATASET.read_text().splitlines() if line.strip()]
    rows, started = [], time.perf_counter()
    for index, case in enumerate(cases):
        session = f"eval-{index:03d}-{int(time.time())}"
        try:
            for setup in case.get("setup", []):
                service.chat(session, setup)
            t0 = time.perf_counter()
            result = service.chat(session, case["question"])
            latency = int((time.perf_counter() - t0) * 1000)
            failures = grade(case, result)
            rows.append({"id": case["id"], "category": case["category"], "question": case["question"],
                         "correct": not failures, "failures": failures, "intent": result.intent,
                         "mode": result.mode, "flags": result.flags, "latency_ms": latency,
                         "tokens": result.usage.get("total_tokens", 0),
                         "products": [p["id"] for p in result.products],
                         "sources": [s["doc_id"] for s in result.sources], "answer": result.answer})
        except Exception as exc:  # recorded, never hidden
            rows.append({"id": case["id"], "category": case["category"], "question": case["question"],
                         "correct": False, "failures": [f"error:{type(exc).__name__}"], "answer": ""})
        if args.mode == "llm":
            time.sleep(1.0)  # stay well inside free-tier rate limits

    correct = sum(r["correct"] for r in rows)
    by_category = {}
    for cat in sorted({r["category"] for r in rows}):
        subset = [r for r in rows if r["category"] == cat]
        by_category[cat] = {"correct": sum(r["correct"] for r in subset), "total": len(subset)}
    failure_counts = Counter(f for r in rows for f in r["failures"])
    summary = {
        "run_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "mode": args.mode,
        "model": settings.llm_model if args.mode == "llm" else None,
        "retriever": kb.backend,
        "correct": correct,
        "total": len(rows),
        "by_category": by_category,
        "failure_categories": dict(failure_counts),
        "answer_modes": dict(Counter(r.get("mode", "error") for r in rows)),
        "total_tokens": sum(r.get("tokens", 0) for r in rows),
        "duration_s": round(time.perf_counter() - started, 1),
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    stem = f"{args.mode}-{args.retriever}"
    (RESULTS / f"{stem}.json").write_text(json.dumps({"summary": summary, "results": rows}, indent=2))
    lines = [f"# Evaluation: {args.mode} mode, {kb.backend} retrieval", "",
             f"Run at {summary['run_at']}. **{correct}/{len(rows)} correct.**", "",
             "| Category | Correct |", "|---|---|"]
    lines += [f"| {c} | {v['correct']}/{v['total']} |" for c, v in by_category.items()]
    lines += ["", "Failure categories: " + (", ".join(f"{k} ({v})" for k, v in failure_counts.items()) or "none"),
              "", "| ID | Question | Result | Failures | Mode |", "|---|---|---|---|---|"]
    lines += [f"| {r['id']} | {r['question']} | {'✅' if r['correct'] else '❌'} | {', '.join(r['failures']) or '-'} | {r.get('mode', '-')} |"
              for r in rows]
    (RESULTS / f"{stem}.md").write_text("\n".join(lines) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
