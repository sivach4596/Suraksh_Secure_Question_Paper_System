import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace
from unittest.mock import patch

from app.services.topic_classification import GeminiTopicProvider, TopicClassificationService, validate_topic_result


class FixedProvider:
    def __init__(self, result):
        self.result = result
        self.seen_topics = None

    async def classify(self, text, candidate_topics=None):
        self.seen_topics = candidate_topics
        return self.result


class TopicClassificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_topic_gemini_does_not_send_question_before_bloom_readiness(self):
        provider = GeminiTopicProvider(SimpleNamespace(
            gemini_api_key="synthetic", gemini_model="model-a", gemini_connect_timeout_seconds=1,
            gemini_timeout_seconds=1, gemini_request_retries=0))
        provider.readiness_provider = SimpleNamespace(ensure_model_ready=AsyncMock(return_value=False))
        with patch("app.services.topic_classification.httpx.AsyncClient") as client:
            result = await provider.classify("Do not send this question")
        self.assertEqual(result, {"topic": "", "confidence": 0, "evidence": []})
        provider.readiness_provider.ensure_model_ready.assert_awaited_once_with("model-a")
        client.assert_not_called()

    async def test_heading_based_topic_is_preserved_without_ai(self):
        result = await TopicClassificationService().classify_question({"text": "Explain photosynthesis", "topic": "Unit 2: Plants"})
        self.assertEqual(result, {"topic": "Unit 2: Plants", "status": "HEADING", "confidence": 1.0})

    async def test_heading_free_question_is_classified_with_evidence(self):
        provider = FixedProvider({"topic": "Photosynthesis", "confidence": 0.91, "evidence": ["chlorophyll"]})
        service = TopicClassificationService(provider=provider)
        result = await service.classify_question({"text": "Describe chlorophyll in a leaf."}, ["Plant biology"])
        self.assertEqual(result["status"], "CLASSIFIED")
        self.assertEqual(result["topic"], "Photosynthesis")
        self.assertEqual(provider.seen_topics, ["Plant biology"])

    async def test_uncertain_or_unsupported_topic_stays_unknown(self):
        self.assertEqual(validate_topic_result({"topic": "Physics", "confidence": .5, "evidence": ["atom"]}, "Discuss an atom" )["status"], "UNKNOWN")
        self.assertEqual(validate_topic_result({"topic": "Physics", "confidence": .99, "evidence": ["not present"]}, "Discuss an atom")["topic"], None)


if __name__ == "__main__":
    unittest.main()
