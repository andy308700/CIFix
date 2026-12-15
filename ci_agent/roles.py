import json
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class RoleBackendError(RuntimeError):
    pass


class InvalidRoleAction(RoleBackendError):
    pass


class OllamaRoles:
    """Let a local model choose amongst approved actions for the bundled fixture."""

    backend = "ollama_fixture_actions"

    def __init__(self, model: str):
        self.model = model
        self.calls = 0
        self.lock = Lock()

    def choose(self, role: str, task: str, choices: list[str]) -> str:
        schema = {
            "type": "object", "properties": {"choice": {"type": "string", "enum": choices}},
            "required": ["choice"], "additionalProperties": False,
        }
        data = {
            "model": self.model, "stream": False, "think": False, "format": schema,
            "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 64},
            "messages": [
                {"role": "system", "content": f"You are the {role}. Choose one allowed action: {choices}."},
                {"role": "user", "content": task},
            ],
        }
        request = Request("http://127.0.0.1:11434/api/chat", data=json.dumps(data).encode(),
                          headers={"Content-Type": "application/json"})
        with self.lock:
            self.calls += 1
        try:
            with urlopen(request, timeout=90) as response:
                content = json.load(response)["message"]["content"]
            choice = json.loads(content)["choice"]
        except (TimeoutError, URLError, ValueError, KeyError, TypeError) as error:
            raise RoleBackendError(f"{role}: {error}") from error
        if choice not in choices:
            raise RoleBackendError(f"{role} returned an invalid action")
        return choice


class DeepSeekRoles:
    """Call DeepSeek Chat Completions for CIFix role decisions and edits."""

    backend = "deepseek_fixture_actions"

    def __init__(self, model: str, api_key: str, max_calls: int = 12):
        self.model = model
        self.api_key = api_key
        self.max_calls = max_calls
        self.calls = 0
        self.lock = Lock()
        self.history: dict[str, list[dict]] = {}
        self.tokens = {"prompt_tokens": 0, "completion_tokens": 0}

    def choose(self, role: str, task: str, choices: list[str]) -> str:
        instruction = (f"You are the {role}. Choose one action from {json.dumps(choices)}. "
                       'Return only a JSON object such as {"choice": "<action>"}.')
        choice = self.request_json(role, task, instruction, max_tokens=128).get("choice")
        if choice not in choices:
            raise InvalidRoleAction(f"{role}: DeepSeek returned an invalid action")
        return choice

    def propose_source(self, task: str, role: str = "repairer") -> str:
        instruction = (
            "You repair discount.py for a Python regression. Keep the public function signature. "
            "Only use assignments, if/else, integer arithmetic and comparisons, and return. "
            "Keep the change minimal. Return JSON with exactly one key, source, containing the "
            "complete updated discount.py file as a string, without Markdown fences."
        )
        source = self.request_json(role, task, instruction, max_tokens=512).get("source")
        if not isinstance(source, str) or not source.strip():
            raise RoleBackendError("repairer: DeepSeek did not return replacement source")
        return source

    def propose_tests(self, task: str, role: str = "verifier", *, derive_expected: bool = False) -> dict:
        instruction = (
            "Design independent regression tests from the issue and the original code. "
            "Return one JSON object with target and protections (exactly two items). Each example has "
            "subtotal_cents and discount_percent (integer or null). The target value is one object, "
            "and protections is a two-item array. The target must fail the original code; both "
            "protections must already pass. Use distinct inputs."
        )
        if not derive_expected:
            instruction += " Include integer expected_cents for each example."
        else:
            instruction += (
                ' Use this exact field layout: {"target":{"subtotal_cents":500,"discount_percent":0},'
                '"protections":[{"subtotal_cents":500,"discount_percent":null},'
                '{"subtotal_cents":500,"discount_percent":25}]}. Replace the example inputs as needed.'
            )
        return self.request_json(role, task, instruction, max_tokens=384)

    def request_json(self, role: str, task: str, instruction: str, *, max_tokens: int) -> dict:
        user = {"role": "user", "content": task}
        with self.lock:
            if self.calls >= self.max_calls:
                raise RoleBackendError(f"{role}: model call budget exhausted")
            self.calls += 1
            history = list(self.history.get(role, ()))
        data = {
            "model": self.model,
            "stream": False,
            "thinking": {"type": "disabled"},
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": instruction},
                *history,
                user,
            ],
        }
        request = Request(
            "https://api.deepseek.com/chat/completions",
            data=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
        )
        try:
            with urlopen(request, timeout=45) as response:
                payload = json.load(response)
            completion = payload["choices"][0]
            content = completion["message"]["content"]
            response_data = json.loads(content)
            if not isinstance(response_data, dict):
                raise ValueError("expected a JSON object")
        except HTTPError as error:
            hints = {
                401: "check the API key",
                402: "check the account balance",
                429: "the request was rate-limited",
            }
            hint = hints.get(error.code, "the API rejected or could not complete the request")
            raise RoleBackendError(f"{role}: DeepSeek HTTP {error.code}, {hint}") from error
        except (TimeoutError, URLError) as error:
            raise RoleBackendError(f"{role}: DeepSeek is unreachable or timed out") from error
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise RoleBackendError(f"{role}: DeepSeek returned an empty or invalid JSON decision") from error
        with self.lock:
            self.history.setdefault(role, []).extend([user, {"role": "assistant", "content": content}])
            for field in self.tokens:
                self.tokens[field] += (payload.get("usage") or {}).get(field, 0) or 0
        return response_data
