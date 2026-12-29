"""Regression tests for provider error classification after first-agent recovery."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tools import llm_router as router


class ProviderError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


class ProviderOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.outcomes = {}
        def client(model, **kwargs):
            strict = False
            def bind(**kwargs):
                nonlocal strict
                strict = True
                return obj
            def invoke(prompt):
                self.calls.append((model, strict))
                outcome = self.outcomes[model].pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return SimpleNamespace(content=outcome, usage_metadata={})
            obj = SimpleNamespace(bind=bind, invoke=invoke)
            return obj
        self.models = ["light", "deep", "fallback"]
        for name, value in {
            "PRIMARY_MODELS": self.models[:2],
            "FALLBACK_MODEL": self.models[2],
            "GROQ_API_KEYS": ["key"],
            "ChatGroq": client,
            "get_next_key": lambda: ("key", 0),
            "get_cached": lambda *args: None,
            "set_cached": lambda *args: None,
            "_record": lambda *args: None,
            "count_tokens": lambda text: len(text.split()),
        }.items():
            p = patch.object(router, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(router, "mark_rate_limited")
        self.mark = p.start()
        self.addCleanup(p.stop)

    async def test_valettrack_schema_and_missing_model_do_not_wait(self):
        invalid = ProviderError(400, "json_validate_failed")
        self.outcomes = {
            "light": [invalid, "not JSON", "not JSON"],
            "deep": [invalid, "not JSON", "not JSON"],
            "fallback": [ProviderError(404, "model_not_found")],
        }
        result = await router.invoke_llm("sample", "repo_mapper", task_class="LIGHT")
        self.assertEqual(result, {})
        self.assertEqual(self.calls, [
            ("light", True), ("light", False), ("light", False),
            ("deep", True), ("deep", False), ("deep", False),
            ("fallback", True),
        ])
        self.mark.assert_not_called()

    async def test_missing_model_falls_through_to_success(self):
        self.outcomes = {
            "light": [ProviderError(404, "model_not_found")],
            "deep": ['{"ok": true}'],
        }
        self.assertEqual(await router.invoke_llm("sample", "repo_mapper"), {"ok": True})
        self.assertEqual(self.calls, [("light", True), ("deep", True)])
        self.mark.assert_not_called()

    async def test_all_models_unavailable_not_capacity(self):
        self.outcomes = {m: [ProviderError(404, "model_not_found")] for m in self.models}
        with self.assertRaisesRegex(RuntimeError, "not a capacity wait"):
            await router.invoke_llm("sample", "repo_mapper")
        self.assertEqual(len(self.calls), 3)
        self.mark.assert_not_called()

    async def test_provider_error_containing_429_is_not_a_rate_limit(self):
        self.outcomes = {m: [ProviderError(400, "input included 429 rate limit")] * 3 for m in self.models}
        with self.assertRaisesRegex(RuntimeError, "not a capacity wait"):
            await router.invoke_llm("sample", "repo_mapper")
        self.mark.assert_not_called()

    async def test_real_429_survives_later_missing_model(self):
        self.outcomes = {
            "light": [ProviderError(429, "rate limit")] * 6,
            "deep": [ProviderError(404, "model_not_found")],
            "fallback": [ProviderError(404, "model_not_found")],
        }
        with self.assertRaises(router.LLMExhaustionError) as ctx:
            await router.invoke_llm("sample", "repo_mapper")
        self.assertEqual(ctx.exception.model, "light")
        self.assertEqual(ctx.exception.status, "WAITING_FOR_LLM_CAPACITY")
        self.assertEqual(self.mark.call_count, 6)

    async def test_database_failure_not_capacity(self):
        with patch.object(router, "get_next_key", side_effect=RuntimeError("database unavailable")):
            with self.assertRaisesRegex(RuntimeError, "database unavailable"):
                await router.invoke_llm("sample", "repo_mapper")
        self.mark.assert_not_called()


if __name__ == "__main__":
    unittest.main()
