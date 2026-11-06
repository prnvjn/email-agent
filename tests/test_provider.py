import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from email_agent import ModelError, ModelRequest
from email_agent.providers import ChatCompletionsModel


class ProviderTests(unittest.TestCase):
    def request(self):
        return ModelRequest("extract", "any/vendor-model", "Return JSON", {}, {"type": "object", "properties": {}, "required": [], "additionalProperties": False})

    def test_openrouter_structured_generation_retains_reported_usage(self):
        observed = {}
        def transport(url, headers, payload, timeout):
            observed.update(url=url, headers=headers, payload=payload)
            return {"id": "generation-123", "model": "google/gemma-4-31b-it",
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"answer":42}'}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 5, "cost": 0.00003}}
        model = ChatCompletionsModel("https://openrouter.ai/api/v1", "test-secret", transport=transport)
        request = ModelRequest("example", "google/gemma-4-31b-it", "Return JSON", {"question": "6 * 7"},
                               {"type": "object", "properties": {"answer": {"type": "integer"}}, "required": ["answer"], "additionalProperties": False})
        result = model.generate(request)
        self.assertEqual(result.data, {"answer": 42})
        self.assertEqual(result.cost_usd, 0.00003)
        self.assertEqual(result.request_id, "generation-123")
        self.assertEqual(observed["url"], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(observed["payload"]["response_format"]["type"], "json_schema")
        self.assertTrue(observed["payload"]["provider"]["require_parameters"])

    def test_generic_endpoint_does_not_receive_openrouter_specific_parameters(self):
        observed = {}
        def transport(url, headers, payload, timeout):
            observed.update(payload)
            return {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        model = ChatCompletionsModel("https://models.example/v1", "test", output_mode="json_object", transport=transport)
        result = model.generate(self.request())
        self.assertNotIn("provider", observed)
        self.assertEqual(observed["model"], "any/vendor-model")
        self.assertIsNone(result.cost_usd)
        self.assertIsNone(result.input_tokens)

    def test_truncated_or_refused_output_never_becomes_a_result(self):
        for finish, message, expected in [("length", {"content": "{}"}, "incomplete_model_output"),
                                           ("stop", {"content": "{}", "refusal": "blocked"}, "model_refusal")]:
            with self.subTest(finish=finish):
                def transport(*args):
                    return {"choices": [{"finish_reason": finish, "message": message}], "usage": {"cost": 0.003}}
                with self.assertRaises(ModelError) as raised:
                    ChatCompletionsModel("https://models.example/v1", "test", transport=transport).generate(self.request())
                self.assertEqual(raised.exception.code, expected)
                self.assertEqual(raised.exception.usage.cost_usd, 0.003)

    def test_duplicate_json_keys_and_nonfinite_numbers_are_rejected(self):
        for content in ['{"reference":"NS-1001","reference":"NS-1002"}', '{"confidence":NaN}', '```json\n{}\n```']:
            with self.subTest(content=content):
                def transport(*args):
                    return {"choices": [{"finish_reason": "stop", "message": {"content": content}}], "usage": {"cost": 0.002}}
                with self.assertRaises(ModelError) as raised:
                    ChatCompletionsModel("https://models.example/v1", "test", transport=transport).generate(self.request())
                self.assertEqual(raised.exception.code, "invalid_model_json")
                self.assertEqual(raised.exception.usage.cost_usd, 0.002)

    def test_http_error_details_and_credentials_are_not_exposed(self):
        with patch("email_agent.providers.build_opener") as opener:
            opener.return_value.open.side_effect = HTTPError("https://models.example/v1", 401, "secret-provider-body", {}, None)
            with self.assertRaises(ModelError) as raised:
                ChatCompletionsModel("https://models.example/v1", "test-secret").generate(self.request())
        self.assertEqual(str(raised.exception), "provider_http_401")
        self.assertNotIn("test-secret", str(raised.exception))

    def test_missing_credentials_do_not_make_a_network_request(self):
        def transport(*args):
            raise AssertionError("Credentials should be checked before HTTP")
        with self.assertRaises(ModelError) as raised:
            ChatCompletionsModel("https://models.example/v1", "", transport=transport).generate(self.request())
        self.assertEqual(raised.exception.code, "missing_api_key")


if __name__ == "__main__":
    unittest.main()
