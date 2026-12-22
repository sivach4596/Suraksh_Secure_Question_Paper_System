"""Live, no-database benchmark of Groq and Gemini on a fixed synthetic set.

Run with: APP_ENV=development .venv/bin/python scripts/benchmark_groq_gemini.py
The script requires successful provider readiness checks before it sends the
synthetic classification prompts. It prints metrics only, never credentials.
"""
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.services.bloom_classification import GeminiBloomProvider, validate_classification
from app.services.groq_classification import GroqCloudProvider, validate_groq_result
from app.services.topic_classification import GeminiTopicProvider, validate_topic_result


QUESTIONS = [
    ("Remember", "Data Structures", "State the definition of a stack in one sentence."),
    ("Remember", "Color Theory", "Name the three primary colors used in additive color mixing."),
    ("Remember", "Cell Biology", "List the four nitrogenous bases found in DNA."),
    ("Understand", "Data Structures", "Explain why a stack follows the Last-In, First-Out principle."),
    ("Understand", "Earth Science", "Summarize how evaporation and condensation form part of the water cycle."),
    ("Understand", "Economics", "Explain how an increase in supply affects equilibrium price when demand is unchanged."),
    ("Apply", "Algebra", "Use the quadratic formula to solve x^2 - 5x + 6 = 0."),
    ("Apply", "Electrical Engineering", "Calculate the resistance when a 12 V source drives 3 A through a circuit."),
    ("Apply", "Physics", "A 2 kg object accelerates at 3 m/s^2; calculate the net force acting on it."),
    ("Analyze", "Algorithms", "Compare the control flow and memory use of iterative and recursive binary search."),
    ("Analyze", "Object-Oriented Design", "Examine the differences in two inheritance designs and identify where coupling occurs."),
    ("Analyze", "Chemistry", "Separate the observations into evidence of a physical change and a chemical change, and explain the distinction."),
    ("Evaluate", "Data Structures", "Judge whether an array or linked list is more suitable for frequent middle insertions, using time complexity as the criterion."),
    ("Evaluate", "Statistics", "Assess whether the reported mean or median better represents this skewed data set, and justify your choice."),
    ("Evaluate", "Software Testing", "Determine whether the test suite is adequate for the stated requirements and justify the largest coverage gap."),
    ("Create", "Software Design", "Design a small library checkout workflow that prevents two users from borrowing the same copy concurrently."),
    ("Create", "Renewable Energy", "Propose a hybrid solar and wind microgrid for a remote clinic and explain how it handles overnight demand."),
    ("Create", "Curriculum Design", "Develop a short lesson activity that helps learners distinguish correlation from causation."),
    ("Apply", "Accounting", "Calculate the new account balance after a 500 deposit and a 125 withdrawal from an opening balance of 900."),
    ("Analyze", "Networks", "Inspect the packet sequence and identify which event first causes the client-server connection to fail."),
]


def blank_metrics():
    return {"n": 0, "correct_level": 0, "correct_topic": 0, "json_valid": 0,
            "topic_valid": 0, "evidence_valid": 0, "rationale_valid": 0,
            "score_valid": 0, "confidence_valid": 0,
            "latencies_ms": [], "rate_limited": 0, "http_503": 0,
            "circuit_open": 0, "timeouts": 0, "errors": {}}


def record_error(metrics, error):
    rendered = str(error)
    category = rendered.split(":", 1)[0][:100]
    metrics["errors"][category] = metrics["errors"].get(category, 0) + 1
    lowered = rendered.lower()
    if "429" in rendered or "rate_limit" in lowered or "rate limited" in lowered:
        metrics["rate_limited"] += 1
    if "503" in rendered:
        metrics["http_503"] += 1
    if "circuit is open" in lowered:
        metrics["circuit_open"] += 1
    if "timed out" in lowered or "timeout" in lowered:
        metrics["timeouts"] += 1


async def run_gemini(provider, topic_provider, expected, topic, text):
    started = time.perf_counter()
    topic_result, response = await asyncio.gather(
        topic_provider.classify(text, [topic]),
        provider.classify(text, "CLASSIFIER"),
    )
    elapsed = round((time.perf_counter() - started) * 1000)
    bloom, errors = validate_classification(response["result"], text)
    topic_validated = validate_topic_result(topic_result, text)
    raw = response.get("result") or {}
    return {"level": bloom["bloom_level"] if bloom else raw.get("bloom_level"),
            "topic": topic_validated.get("topic"), "topic_valid": topic_validated.get("status") == "CLASSIFIED",
            "json_valid": isinstance(raw, dict),
            "evidence_valid": bool(bloom and bloom["evidence"]),
            "rationale_valid": bool(bloom and len(bloom["explanation"]) >= 20),
            "score_valid": bool(bloom and len(bloom["scores"]) == 6),
            "confidence_valid": bool(bloom and 0 <= bloom["confidence"] <= 1),
            "latency_ms": elapsed, "model": response.get("model")}


async def run_groq(provider, expected, topic, text):
    started = time.perf_counter()
    response = await provider.classify(text, "CLASSIFIER", context=topic)
    elapsed = round((time.perf_counter() - started) * 1000)
    validated, errors = validate_groq_result(response["result"], text)
    raw = response.get("result") or {}
    bloom, _ = validate_classification(raw, text)
    topic_result = validate_topic_result({"topic": raw.get("topic"),
                                          "confidence": raw.get("topic_confidence"),
                                          "evidence": raw.get("topic_evidence")}, text)
    declared = raw.get("confidence")
    return {"level": validated["bloom_level"] if validated else raw.get("bloom_level"),
            "topic": validated["topic"] if validated else raw.get("topic"),
            "topic_valid": topic_result.get("status") == "CLASSIFIED",
            "json_valid": True,
            "evidence_valid": bool(bloom and bloom["evidence"]),
            "rationale_valid": bool(bloom and len(bloom["explanation"]) >= 20),
            "score_valid": bool(bloom and len(bloom["scores"]) == 6),
            "confidence_valid": isinstance(declared, (int, float)) and not isinstance(declared, bool) and 0 <= declared <= 1,
            "latency_ms": elapsed, "model": response.get("model")}


def add_result(metrics, expected, topic, result):
    metrics["n"] += 1
    metrics["correct_level"] += result["level"] == expected
    metrics["correct_topic"] += isinstance(result["topic"], str) and result["topic"].casefold() == topic.casefold()
    metrics["json_valid"] += result["json_valid"]
    metrics["topic_valid"] += result["topic_valid"]
    metrics["evidence_valid"] += result["evidence_valid"]
    metrics["rationale_valid"] += result["rationale_valid"]
    metrics["score_valid"] += result["score_valid"]
    metrics["confidence_valid"] += result["confidence_valid"]
    metrics["latencies_ms"].append(result["latency_ms"])


def summary(metrics):
    n = metrics["n"]
    completed = n - sum(metrics["errors"].values())
    latencies = metrics["latencies_ms"]
    return {"n": n,
            "level_accuracy": round(metrics["correct_level"] / n, 3) if n else None,
            "exact_topic_accuracy": round(metrics["correct_topic"] / n, 3) if n else None,
            "json_validity": round(metrics["json_valid"] / n, 3) if n else None,
            "json_validity_given_response": round(metrics["json_valid"] / completed, 3) if completed else None,
            "topic_validity": round(metrics["topic_valid"] / n, 3) if n else None,
            "evidence_validity": round(metrics["evidence_valid"] / n, 3) if n else None,
            "evidence_validity_given_response": round(metrics["evidence_valid"] / completed, 3) if completed else None,
            "rationale_validity": round(metrics["rationale_valid"] / n, 3) if n else None,
            "score_validity": round(metrics["score_valid"] / n, 3) if n else None,
            "confidence_validity": round(metrics["confidence_valid"] / n, 3) if n else None,
            "mean_latency_ms": round(statistics.mean(latencies)) if latencies else None,
            "p95_latency_ms": round(sorted(latencies)[min(len(latencies)-1, int(len(latencies)*.95))]) if latencies else None,
            "rate_limited": metrics["rate_limited"], "http_503": metrics["http_503"],
            "circuit_open": metrics["circuit_open"], "timeouts": metrics["timeouts"],
            "errors": metrics["errors"]}


async def main():
    # Bound benchmark-only Gemini retries so one degraded request does not
    # stall the whole comparison for the application's full retry budget.
    benchmark_config = SimpleNamespace(**settings.model_dump())
    benchmark_config.gemini_max_attempts = 1
    benchmark_config.gemini_request_retries = 0
    benchmark_config.gemini_timeout_seconds = 18
    benchmark_config.gemini_total_request_deadline_seconds = 20
    benchmark_config.gemini_readiness_timeout_seconds = 12
    benchmark_config.gemini_readiness_total_deadline_seconds = 15
    gemini = GeminiBloomProvider(benchmark_config)
    groq = GroqCloudProvider(settings)
    topic_provider = GeminiTopicProvider(benchmark_config)
    topic_provider.readiness_provider = gemini
    gemini_ready = await gemini.check_connectivity()
    groq_ready = await groq.check_connectivity()
    print(json.dumps({"gemini_readiness": {
        "reachable": gemini_ready.get("reachable"),
        "configured_models": {k: {"http_status": v.get("http_status_code"), "reachable": v.get("reachable")}
                              for k, v in gemini_ready.get("models", {}).items()}},
        "groq_readiness": groq_ready}, sort_keys=True), flush=True)
    if not gemini_ready.get("reachable") or not groq_ready.get("available"):
        print("Benchmark not started: both exact configured models must pass readiness.", flush=True)
        return
    gemini_metrics, groq_metrics = blank_metrics(), blank_metrics()
    for index, (expected, topic, text) in enumerate(QUESTIONS, 1):
        for name, metrics, operation in (
            ("gemini", gemini_metrics, lambda: run_gemini(gemini, topic_provider, expected, topic, text)),
            ("groq", groq_metrics, lambda: run_groq(groq, expected, topic, text)),
        ):
            request_started = time.perf_counter()
            try:
                result = await operation()
                add_result(metrics, expected, topic, result)
                print(json.dumps({"index": index, "provider": name, "expected": expected,
                                  "actual": result["level"], "topic_match": isinstance(result["topic"], str) and result["topic"].casefold() == topic.casefold(),
                                  "evidence_valid": result["evidence_valid"], "latency_ms": result["latency_ms"],
                                  "model": result["model"]}), flush=True)
            except Exception as exc:
                metrics["n"] += 1
                metrics["latencies_ms"].append(round((time.perf_counter() - request_started) * 1000))
                record_error(metrics, type(exc).__name__ + ":" + str(exc))
                print(json.dumps({"index": index, "provider": name, "error": type(exc).__name__ + ":" + str(exc)[:180]}), flush=True)
            # Gemini free-tier budget observed in this project is 15 RPM.
            # Topic and Bloom probes are parallel; space question pairs by 8.5s.
            if name == "gemini":
                await asyncio.sleep(8.5)
    print(json.dumps({"benchmark_questions": len(QUESTIONS),
                      "gemini": summary(gemini_metrics), "groq": summary(groq_metrics),
                      "selected_application_provider": settings.question_classifier_provider}, sort_keys=True), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
