import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.services.bloom_classification import (
    BLOOM_LEVELS,
    BloomClassificationService,
    GeminiClassificationError,
    GeminiTransientError,
    GeminiBloomProvider,
    validate_classification,
)
from app.services.question_bank_store import QuestionBankStore


QUESTION = "Explain how evaporation changes the water cycle."


def classification(level, confidence=0.9, second_level=None, second_score=0.02):
    scores = {bloom_level: 0.0 for bloom_level in BLOOM_LEVELS}
    scores[level] = confidence
    if second_level:
        scores[second_level] = second_score
    remaining = [name for name in BLOOM_LEVELS if name not in {level, second_level}]
    leftover = 1 - confidence - (second_score if second_level else 0)
    if remaining and leftover >= 0:
        for name in remaining:
            scores[name] = leftover / len(remaining)
    return {
        "bloom_level": level,
        "scores": scores,
        "explanation": "The student must explain a process and its effect on a system.",
        "evidence": ["Explain how evaporation"],
    }


class FakeProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def classify(self, question_text, attempt_type, previous_results=None):
        self.calls.append((attempt_type, previous_results))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return {"result": response, "model": f"fake-{attempt_type.lower()}"}


class BloomClassificationTests(unittest.IsolatedAsyncioTestCase):
    def test_gemini_interaction_text_is_read_from_model_output_step(self):
        response = {
            "steps": [
                {"type": "user_input", "content": []},
                {"type": "model_output", "content": [{"type": "text", "text": "{\"ok\":true}"}]},
            ]
        }
        self.assertEqual(GeminiBloomProvider._extract_text(response), '{"ok":true}')

    async def test_missing_gemini_configuration_is_clearly_held_without_retries(self):
        provider = GeminiBloomProvider(SimpleNamespace(
            gemini_api_key=None,
            gemini_model="configured-model",
            gemini_verifier_model="configured-verifier",
            gemini_timeout_seconds=1,
            gemini_request_retries=1,
            bloom_confidence_threshold=0.78,
            bloom_min_confidence_margin=0.15,
            bloom_max_reclassifications=1,
        ))
        result = await BloomClassificationService(provider=provider).classify_question({"text": QUESTION})
        self.assertEqual(result["status"], "HELD")
        self.assertIsNone(result["classification"])
        self.assertIn("Configuration error", result["hold_reason"])
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(result["validation"]["decision"], "HELD_CONFIGURATION")

    async def test_connectivity_check_without_key_does_not_make_network_request(self):
        provider = GeminiBloomProvider(SimpleNamespace(gemini_api_key=None))
        with patch("app.services.bloom_classification.httpx.AsyncClient") as client:
            result = await provider.check_connectivity()
        self.assertEqual(result["configured"], False)
        self.assertEqual(result["reachable"], False)
        client.assert_not_called()

    async def test_readiness_reports_key_scoped_model_access_and_sanitized_diagnostics(self):
        key = "synthetic-key-do-not-print"
        configured = ("gemini-3.8-flash", "gemini-3.6-flash",
                      "gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
        captured = []

        class FakeAsyncClient:
            def __init__(self, **kwargs):
                self.timeout = kwargs["timeout"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, headers, params):
                captured.append(("GET", url, headers, params, self.timeout.read, self.timeout.connect))
                return httpx.Response(200, request=httpx.Request("GET", url), json={
                    "models": [{"name": f"models/{name}", "supportedGenerationMethods": ["generateContent"]}
                               for name in configured]})

            async def post(self, url, headers, json):
                captured.append(("POST", url, headers, json, self.timeout.read, self.timeout.connect))
                return httpx.Response(200, request=httpx.Request("POST", url), json={
                    "steps": [{"type": "model_output", "content": [{"type": "text", "text": "READY"}]}]})

        provider = GeminiBloomProvider(SimpleNamespace(
            gemini_api_key=key, gemini_model=configured[0], gemini_verifier_model=configured[1],
            gemini_fallback_model=None, gemini_timeout_seconds=45,
            gemini_connect_timeout_seconds=8, gemini_readiness_timeout_seconds=15,
            gemini_request_retries=0))
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient):
            result = await provider.check_connectivity(include_free_tier_candidates=True)
        self.assertTrue(result["reachable"])
        self.assertEqual(set(provider.verified_available_models), set(configured))
        self.assertEqual(result["timeout_settings"]["connect_seconds"], 8)
        self.assertEqual(result["timeout_settings"]["classification_read_seconds"], 45)
        for model in configured:
            self.assertTrue(result["models"][model]["available_to_key"])
            self.assertTrue(result["models"][model]["reachable"])
            self.assertIn("timestamp_utc", result["models"][model])
            self.assertIn("duration_ms", result["models"][model])
            self.assertIn("endpoint", result["models"][model])
        self.assertNotIn(key, json.dumps(result))
        self.assertTrue(all(key not in item[1] for item in captured))

    async def test_readiness_sanitizes_http_error_body_and_records_timing(self):
        key = "synthetic-secret-value"

        class FakeAsyncClient:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, url, headers, params):
                return httpx.Response(200, request=httpx.Request("GET", url), json={
                    "models": [{"name": "models/test-model", "supportedGenerationMethods": ["generateContent"]}]})
            async def post(self, url, headers, json):
                return httpx.Response(503, request=httpx.Request("POST", url), json={
                    "error": {"code": 503, "status": "UNAVAILABLE",
                              "message": f"temporary outage {key}"}})

        provider = GeminiBloomProvider(SimpleNamespace(
            gemini_api_key=key, gemini_model="test-model", gemini_verifier_model="test-model",
            gemini_fallback_model=None, gemini_timeout_seconds=4,
            gemini_connect_timeout_seconds=2, gemini_readiness_timeout_seconds=3,
            gemini_request_retries=0))
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient):
            result = await provider.check_connectivity()
        entry = result["models"]["test-model"]
        self.assertEqual(entry["http_status_code"], 503)
        self.assertEqual(entry["sanitized_error_response"]["status"], "UNAVAILABLE")
        self.assertNotIn(key, json.dumps(result))
        self.assertIn("[REDACTED]", entry["sanitized_error_response"]["message"])
        self.assertGreaterEqual(entry["duration_ms"], 0)
        self.assertTrue(entry["timestamp_utc"])

    async def test_successful_authenticated_minimal_prompt_verifies_fallback_if_model_list_fails(self):
        class FakeAsyncClient:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, url, headers, params):
                return httpx.Response(503, request=httpx.Request("GET", url))
            async def post(self, url, headers, json):
                if json["model"] == "primary":
                    return httpx.Response(503, request=httpx.Request("POST", url))
                return httpx.Response(200, request=httpx.Request("POST", url), json={
                    "steps": [{"type": "model_output", "content": [{"type": "text", "text": "READY"}]}]})

        provider = GeminiBloomProvider(SimpleNamespace(
            gemini_api_key="synthetic", gemini_model="primary", gemini_verifier_model="primary",
            gemini_fallback_model="verified-candidate", gemini_request_retries=0,
            gemini_max_attempts=1, gemini_total_request_deadline_seconds=5,
            gemini_connect_timeout_seconds=1, gemini_readiness_timeout_seconds=1,
            gemini_timeout_seconds=1))
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient):
            result = await provider.check_connectivity()
        self.assertFalse(result["model_inventory"]["available_to_key"])
        self.assertTrue(result["models"]["verified-candidate"]["reachable"])
        self.assertTrue(result["fallback_ready"])
        self.assertTrue(result["reachable"])

    def test_sanitized_google_error_keeps_status_reason_and_quota_without_secrets(self):
        from app.services.bloom_classification import _safe_response_error
        key = "synthetic-error-test-key"
        response = httpx.Response(
            429,
            request=httpx.Request("POST", GeminiBloomProvider.endpoint),
            json={"error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": f"quota blocked key={key}",
                "details": [{
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "RATE_LIMIT_EXCEEDED",
                    "domain": "googleapis.com",
                    "metadata": {"quota_metric": "requests_per_minute", "consumer": "private-project"},
                }],
            }},
        )
        result = _safe_response_error(response, key)
        serialized = json.dumps(result)
        self.assertEqual(result["http_status_code"], 429)
        self.assertEqual(result["status"], "RESOURCE_EXHAUSTED")
        self.assertEqual(result["details"][0]["reason"], "RATE_LIMIT_EXCEEDED")
        self.assertIn("requests_per_minute", serialized)
        self.assertNotIn(key, serialized)
        self.assertNotIn("private-project", serialized)

    async def test_classification_retries_timeout_with_bounded_jitter(self):
        output = classification("Understand")
        responses = [httpx.ReadTimeout("temporary read timeout"),
                     httpx.Response(200, request=httpx.Request("POST", GeminiBloomProvider.endpoint),
                         json={"steps": [{"type": "model_output", "content": [
                             {"type": "text", "text": json.dumps(output)}]}]})]
        calls = []

        class FakeAsyncClient:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, url, headers, json):
                calls.append(url)
                value=responses.pop(0)
                if isinstance(value, Exception): raise value
                return value

        provider=GeminiBloomProvider(SimpleNamespace(
            gemini_api_key="synthetic", gemini_model="synthetic-model",
            gemini_verifier_model="synthetic-model", gemini_fallback_model=None,
            gemini_timeout_seconds=1, gemini_connect_timeout_seconds=1,
            gemini_request_retries=1))
        provider.verified_available_models.add("synthetic-model")
        delay=AsyncMock()
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient), \
             patch("app.services.bloom_classification._retry_wait", delay):
            result=await provider.classify(QUESTION, "CLASSIFIER")
        self.assertEqual(result["result"]["bloom_level"], "Understand")
        self.assertEqual(len(calls), 2)
        self.assertEqual(delay.await_count, 1)

    async def test_rate_limit_retry_honors_provider_cooldown_with_bounded_jitter(self):
        from app.services.bloom_classification import _retry_wait
        response = httpx.Response(
            429,
            request=httpx.Request("POST", GeminiBloomProvider.endpoint),
            json={"error": {"message": "Rate limit. Please retry in 29s."}},
        )
        sleeper = AsyncMock()
        with patch("app.services.bloom_classification.asyncio.sleep", sleeper), \
             patch("app.services.bloom_classification.random.uniform", return_value=0.5):
            await _retry_wait(0, response)
        sleeper.assert_awaited_once_with(29.5)

    async def test_retry_after_beyond_deadline_stops_instead_of_retrying_early(self):
        from app.services.bloom_classification import _retry_wait
        response = httpx.Response(
            429, request=httpx.Request("POST", GeminiBloomProvider.endpoint),
            headers={"Retry-After": "120"},
        )
        sleeper = AsyncMock()
        with patch("app.services.bloom_classification.asyncio.sleep", sleeper):
            retried = await _retry_wait(0, response, remaining_seconds=60)
        self.assertFalse(retried)
        sleeper.assert_not_awaited()

    async def test_service_unavailable_retry_respects_retry_after_header(self):
        from app.services.bloom_classification import _retry_wait
        response = httpx.Response(
            503, request=httpx.Request("POST", GeminiBloomProvider.endpoint),
            headers={"Retry-After": "12"},
        )
        sleeper = AsyncMock()
        with (
            patch("app.services.bloom_classification.asyncio.sleep", sleeper),
            patch("app.services.bloom_classification.random.uniform", return_value=0.5),
        ):
            retried = await _retry_wait(0, response, remaining_seconds=20)
        self.assertTrue(retried)
        sleeper.assert_awaited_once_with(12.5)

    async def test_classification_sends_no_question_before_connectivity_is_verified(self):
        provider = GeminiBloomProvider(SimpleNamespace(
            gemini_api_key="synthetic", gemini_model="model-a",
            gemini_verifier_model="model-b", gemini_fallback_model=None))
        with patch.object(provider, "check_connectivity", new=AsyncMock(return_value={"reachable": False})) as readiness, \
             patch("app.services.bloom_classification.httpx.AsyncClient") as client:
            with self.assertRaisesRegex(GeminiTransientError, "no question content was sent"):
                await provider.classify(QUESTION, "CLASSIFIER")
        readiness.assert_awaited_once()
        client.assert_not_called()

    async def test_request_attempts_are_capped_and_invalid_requests_are_not_retried(self):
        from app.services.bloom_classification import _request_with_bounded_retry
        request = httpx.Request("POST", GeminiBloomProvider.endpoint)
        responses = [httpx.Response(503, request=request), httpx.Response(503, request=request)]
        calls = []

        class FakeAsyncClient:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, url, headers, json):
                calls.append(url)
                return responses.pop(0)

        config = SimpleNamespace(gemini_max_attempts=2, gemini_total_request_deadline_seconds=5,
                                 gemini_timeout_seconds=1, gemini_connect_timeout_seconds=1)
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient), \
             patch("app.services.bloom_classification._retry_wait", AsyncMock()):
            result = await _request_with_bounded_retry(config, "POST", GeminiBloomProvider.endpoint,
                                                       headers={}, json_body={})
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["response"].status_code, 503)
        self.assertEqual(len(calls), 2)

        responses.append(httpx.Response(400, request=request))
        calls.clear()
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient), \
             patch("app.services.bloom_classification._retry_wait", AsyncMock()) as wait:
            result = await _request_with_bounded_retry(config, "POST", GeminiBloomProvider.endpoint,
                                                       headers={}, json_body={})
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(result["response"].status_code, 400)
        wait.assert_not_awaited()

    async def test_total_request_deadline_stops_a_slow_attempt(self):
        from app.services.bloom_classification import _request_with_bounded_retry

        class SlowAsyncClient:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, exc_type, *args):
                if exc_type is asyncio.CancelledError:
                    await asyncio.sleep(0.3)
                return False
            async def post(self, url, headers, json):
                await asyncio.Event().wait()

        config = SimpleNamespace(gemini_max_attempts=3, gemini_total_request_deadline_seconds=0.01,
                                 gemini_timeout_seconds=2, gemini_connect_timeout_seconds=2)
        with patch("app.services.bloom_classification.httpx.AsyncClient", SlowAsyncClient):
            result = await _request_with_bounded_retry(config, "POST", GeminiBloomProvider.endpoint,
                                                       headers={}, json_body={})
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(result["transport_error"]["type"], "DeadlineExceeded")
        self.assertLess(result["duration_ms"], 250)

    def test_circuit_breaker_opens_and_suppresses_probes_until_cooldown(self):
        from app.services.bloom_classification import GeminiCircuitBreaker
        breaker = GeminiCircuitBreaker(SimpleNamespace(
            gemini_circuit_failure_threshold=2, gemini_circuit_cooldown_seconds=30,
            gemini_circuit_max_cooldown_seconds=60))
        breaker.record_failure("HTTP 503")
        self.assertEqual(breaker.snapshot()["state"], "CLOSED")
        breaker.record_failure("HTTP 503")
        self.assertEqual(breaker.snapshot()["state"], "OPEN")
        allowed, retry_after = breaker.acquire_connectivity_probe()
        self.assertFalse(allowed)
        self.assertGreater(retry_after, 0)

    async def test_configured_fallback_runs_only_after_key_scoped_verification(self):
        fallback="gemini-3.5-flash-lite"
        body=classification("Understand")
        responses=[
            httpx.Response(503, request=httpx.Request("POST", GeminiBloomProvider.endpoint),
                           json={"error":{"code":503,"status":"UNAVAILABLE","message":"temporary"}}),
            httpx.Response(200, request=httpx.Request("POST", GeminiBloomProvider.endpoint),
                           json={"steps":[{"type":"model_output","content":[
                               {"type":"text","text":json.dumps(body)}]}]}),
        ]
        submitted=[]
        class FakeAsyncClient:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self,url,headers,json):
                submitted.append(json["model"])
                return responses.pop(0)
        provider=GeminiBloomProvider(SimpleNamespace(
            gemini_api_key="synthetic", gemini_model="primary",
            gemini_verifier_model="verifier", gemini_fallback_model=fallback,
            gemini_timeout_seconds=1, gemini_connect_timeout_seconds=1,
            gemini_request_retries=0))
        provider._last_connectivity_result = {"reachable": False}
        provider._last_connectivity_check_at = time.monotonic()
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient):
            with self.assertRaises(GeminiTransientError):
                await provider.classify(QUESTION,"CLASSIFIER")
        self.assertEqual(submitted, [])
        provider.verified_available_models.add("primary")
        with patch("app.services.bloom_classification.httpx.AsyncClient",FakeAsyncClient), \
             patch("app.services.bloom_classification._retry_wait",AsyncMock()):
            with self.assertRaises(GeminiTransientError):
                await provider.classify(QUESTION,"CLASSIFIER")
        self.assertEqual(submitted,["primary"])
        provider.verified_available_models.add(fallback)
        responses[:]=[
            httpx.Response(503, request=httpx.Request("POST", GeminiBloomProvider.endpoint),
                           json={"error":{"code":503,"status":"UNAVAILABLE","message":"temporary"}}),
            httpx.Response(200, request=httpx.Request("POST", GeminiBloomProvider.endpoint),
                           json={"steps":[{"type":"model_output","content":[
                               {"type":"text","text":json.dumps(body)}]}]}),
        ]
        with patch("app.services.bloom_classification.httpx.AsyncClient",FakeAsyncClient):
            result=await provider.classify(QUESTION,"CLASSIFIER")
        self.assertEqual(submitted[-2:],["primary",fallback])
        self.assertEqual(result["model"],fallback)

    async def test_all_six_revised_bloom_levels_can_be_approved(self):
        for level in BLOOM_LEVELS:
            with self.subTest(level=level):
                provider = FakeProvider([classification(level), classification(level), classification(level)])
                service = BloomClassificationService(
                    provider=provider, confidence_threshold=0.78,
                    minimum_margin=0.15, max_reclassifications=1,
                )

                result = await service.classify_question({"text": QUESTION})

                self.assertEqual(result["status"], "APPROVED")
                self.assertEqual(result["classification"]["bloom_level"], level)
                self.assertEqual(result["validation"]["decision"], "AUTO_APPROVED")

    def test_structured_output_requires_grounded_evidence_and_six_scores(self):
        result, errors = validate_classification(classification("Understand"), QUESTION)
        self.assertEqual(errors, [])
        self.assertEqual(result["bloom_level"], "Understand")
        self.assertAlmostEqual(sum(result["scores"].values()), 1.0)

        invalid = classification("Understand")
        invalid["evidence"] = ["Invented phrase"]
        result, errors = validate_classification(invalid, QUESTION)
        self.assertIsNone(result)
        self.assertIn("Evidence must quote text present in the question.", errors)

    async def test_high_confidence_agreeing_classifications_are_automatically_approved(self):
        provider = FakeProvider([classification("Understand")] * 3)
        service = BloomClassificationService(
            provider=provider, confidence_threshold=0.78, minimum_margin=0.15,
            max_reclassifications=1,
        )

        result = await service.classify_question({"text": QUESTION})

        self.assertEqual(result["status"], "APPROVED")
        self.assertEqual([call[0] for call in provider.calls], ["CLASSIFIER", "VERIFIER", "RECLASSIFIER"])
        self.assertEqual(result["validation"]["decision"], "AUTO_APPROVED")
        self.assertEqual(result["validation"]["approval_method"], "AUTOMATIC")

    async def test_uncertain_result_requires_agreeing_verifier_and_reclassification(self):
        provider = FakeProvider([
            classification("Understand", confidence=0.46, second_level="Analyze", second_score=0.36),
            classification("Understand"),
            classification("Understand"),
        ])
        service = BloomClassificationService(
            provider=provider, confidence_threshold=0.78, minimum_margin=0.15,
            max_reclassifications=1,
        )

        result = await service.classify_question({"text": QUESTION})

        self.assertEqual(result["status"], "HELD")
        self.assertEqual(result["validation"]["decision"], "HELD")
        self.assertEqual(
            [call[0] for call in provider.calls],
            ["CLASSIFIER", "VERIFIER", "RECLASSIFIER"],
        )
        self.assertTrue(result["validation"]["reclassification"]["agrees_with_verifier"])

    async def test_conflicting_results_are_held(self):
        provider = FakeProvider([
            classification("Understand", confidence=0.46, second_level="Analyze", second_score=0.36),
            classification("Analyze"),
            classification("Evaluate"),
        ])
        service = BloomClassificationService(
            provider=provider, confidence_threshold=0.78, minimum_margin=0.15,
            max_reclassifications=1,
        )

        result = await service.classify_question({"text": QUESTION})

        self.assertEqual(result["status"], "HELD")
        self.assertIn("disagree", result["hold_reason"])
        self.assertTrue(any(event["event"] == "QUESTION_HELD" for event in result["events"]))

    async def test_persistently_low_confidence_result_is_held(self):
        low_confidence = classification(
            "Understand", confidence=0.46, second_level="Analyze", second_score=0.36
        )
        provider = FakeProvider([low_confidence, low_confidence, low_confidence])
        service = BloomClassificationService(
            provider=provider, confidence_threshold=0.78,
            minimum_margin=0.15, max_reclassifications=1,
        )

        result = await service.classify_question({"text": QUESTION})

        self.assertEqual(result["status"], "HELD")
        self.assertIn("below threshold", result["hold_reason"])
        self.assertEqual(len(provider.calls), 3)

    async def test_malformed_initial_result_is_held_without_redundant_model_calls(self):
        malformed = classification("Understand")
        malformed["scores"]["Remember"] = 1.3
        provider = FakeProvider([malformed, malformed, malformed])
        service = BloomClassificationService(
            provider=provider, confidence_threshold=0.78,
            minimum_margin=0.15, max_reclassifications=1,
        )

        result = await service.classify_question({"text": QUESTION})

        self.assertEqual(result["status"], "HELD")
        self.assertFalse(result["validation"]["initial"]["valid"])
        self.assertEqual(len(provider.calls), 1)

    async def test_gemini_http_retries_once_and_keeps_key_out_of_url(self):
        api_key = "synthetic-test-key"
        output = classification("Understand")
        api_responses = [
            httpx.Response(503, request=httpx.Request("POST", GeminiBloomProvider.endpoint)),
            httpx.Response(
                200,
                request=httpx.Request("POST", GeminiBloomProvider.endpoint),
                json={"steps": [{"type": "model_output", "content": [
                    {"type": "text", "text": json.dumps(output)}
                ]}]},
            ),
        ]
        captured = []

        class FakeAsyncClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers, json):
                captured.append((url, headers, json))
                return api_responses.pop(0)

        config = SimpleNamespace(
            gemini_api_key=api_key,
            gemini_model="synthetic-model",
            gemini_verifier_model="synthetic-verifier",
            gemini_timeout_seconds=1,
            gemini_request_retries=1,
        )
        provider = GeminiBloomProvider(config)
        provider.verified_available_models.add("synthetic-model")

        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient):
            result = await provider.classify(QUESTION, "CLASSIFIER")

        self.assertEqual(result["result"]["bloom_level"], "Understand")
        self.assertEqual(len(captured), 2)
        self.assertNotIn(api_key, captured[0][0])
        self.assertEqual(captured[0][1]["x-goog-api-key"], api_key)
        self.assertFalse(captured[0][2]["store"])

    async def test_gemini_api_failure_is_sanitized_and_held(self):
        api_key = "synthetic-test-key"
        captured = []

        class FakeAsyncClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers, json):
                captured.append((url, headers))
                request = httpx.Request("POST", url)
                return httpx.Response(401, request=request)

        config = SimpleNamespace(
            gemini_api_key=api_key,
            gemini_model="synthetic-model",
            gemini_verifier_model="synthetic-verifier",
            gemini_timeout_seconds=1,
            gemini_request_retries=1,
        )
        provider = GeminiBloomProvider(config)
        provider.verified_available_models.add("synthetic-model")
        with patch("app.services.bloom_classification.httpx.AsyncClient", FakeAsyncClient):
            with self.assertRaises(GeminiClassificationError) as raised:
                await provider.classify(QUESTION, "CLASSIFIER")

        self.assertIn("HTTP 401", str(raised.exception))
        self.assertEqual(len(captured), 1)
        self.assertNotIn(api_key, str(raised.exception))
        self.assertNotIn(api_key, captured[0][0])

        failed_provider = FakeProvider([
            GeminiClassificationError("synthetic Gemini unavailable")
            for _ in range(3)
        ])
        service = BloomClassificationService(
            provider=failed_provider, confidence_threshold=0.78,
            minimum_margin=0.15, max_reclassifications=1,
        )
        result = await service.classify_question({"text": QUESTION})
        self.assertEqual(result["status"], "HELD")
        self.assertIn("synthetic Gemini unavailable", result["hold_reason"])


class QuestionBankDatabaseFailureTests(unittest.TestCase):
    def test_database_connection_failure_is_propagated_to_route_boundary(self):
        store = QuestionBankStore(dsn="host=synthetic-unreachable dbname=synthetic")
        with patch(
            "app.services.question_bank_store._connect",
            side_effect=RuntimeError("synthetic database unavailable"),
        ):
            with self.assertRaisesRegex(RuntimeError, "synthetic database unavailable"):
                store.create_bank(
                    bank_id="synthetic-bank",
                    owner_center_id=None,
                    filename="synthetic.pdf",
                    source_path="/tmp/synthetic.pdf",
                    source_sha256="0" * 64,
                    questions=[],
                )


if __name__ == "__main__":
    unittest.main()
