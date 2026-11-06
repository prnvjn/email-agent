"""OpenRouter and other Chat Completions-compatible endpoints; no SDK dependency."""
import json
import math
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .types import ModelError, ModelResult


def strict_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite number")))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_transport(url, headers, payload, timeout):
    request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode(), headers=headers, method="POST")
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ModelError("provider_response_too_large")
        return strict_json(raw.decode("utf-8"))
    except HTTPError as exc:
        # Provider error bodies can contain credentials or the original email. Never log them.
        raise ModelError("provider_http_" + str(exc.code)) from None
    except (URLError, TimeoutError, OSError):
        raise ModelError("provider_connection_failed") from None
    except (ValueError, UnicodeError):
        raise ModelError("invalid_provider_response") from None


class ChatCompletionsModel:
    def __init__(self, base_url, api_key, *, output_mode="json_schema", timeout=45,
                 max_tokens=4096, transport=http_transport):
        parsed = urlparse(base_url)
        if not (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise ValueError("Model endpoint must use HTTPS (HTTP is allowed for localhost).")
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Invalid model endpoint")
        if output_mode not in ("json_schema", "json_object", "prompt"):
            raise ValueError("Unknown output mode")
        self.base_url, self.api_key = base_url.rstrip("/"), api_key
        self.output_mode, self.timeout, self.max_tokens, self.transport = output_mode, timeout, max_tokens, transport
        self.is_openrouter = parsed.hostname in ("openrouter.ai", "eu.openrouter.ai")

    def generate(self, request):
        if not self.api_key:
            raise ModelError("missing_api_key")
        system = request.system + "\nOutput JSON only. JSON Schema:\n" + json.dumps(request.schema)
        payload = {"model": request.model, "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(request.payload, ensure_ascii=False)}],
            "max_tokens": self.max_tokens, "stream": False}
        if self.output_mode == "json_schema":
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": request.stage, "strict": True, "schema": request.schema}}
        elif self.output_mode == "json_object":
            payload["response_format"] = {"type": "json_object"}
        if self.is_openrouter:
            payload["provider"] = {"require_parameters": True}
        response = self.transport(self.base_url + "/chat/completions",
                                  {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"},
                                  payload, self.timeout)
        if not isinstance(response, dict):
            raise ModelError("invalid_provider_response")
        usage = response.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        def count(key):
            value = usage.get(key)
            return value if type(value) is int and value >= 0 else None
        cost = usage.get("cost")
        if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
            cost = None
        result = ModelResult(None, response.get("model") or request.model,
                             count("prompt_tokens"), count("completion_tokens"), cost, response.get("id"))
        if response.get("error"):
            raise ModelError("provider_reported_error", result)
        try:
            choice = response["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ModelError("incomplete_model_output", result)
            if choice["message"].get("refusal"):
                raise ModelError("model_refusal", result)
            data = strict_json(choice["message"]["content"])
        except (KeyError, IndexError, TypeError, ValueError):
            raise ModelError("invalid_model_json", result) from None
        return ModelResult(data, result.model, result.input_tokens, result.output_tokens, result.cost_usd, result.request_id)
