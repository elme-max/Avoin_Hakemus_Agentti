"""Claude API wrapper: model calls, declines and token bookkeeping in one place.

Uses the official Anthropic Python SDK. Every call is recorded (agent, model,
tokens, web searches); the caller decides when the records are saved.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Self

import anthropic
from pydantic import BaseModel, ValidationError

# These models get a server-side fallback: if the model declines a request for
# safety reasons, the API retries it on a fallback model within the same call.
SERVER_FALLBACK_MODELS = {
    "claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"
}  # fmt: skip
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_CONTINUATIONS = 3  # "pause_turn": the server paused a long web search; we let it continue
# The SDK retries rate limits (429) and overloads itself, waiting as long as the API asks.
MAX_RETRIES = 4


class LLMError(Exception):
    """Claude gave no usable answer: it declined, was cut off, or broke the schema."""


@dataclass
class CallRecord:
    agent: str
    model: str
    input_tokens: int
    output_tokens: int
    web_searches: int = 0


class Claude:
    def __init__(self, client: anthropic.Anthropic) -> None:
        self.client = client
        self.records: list[CallRecord] = []
        self.use_fallbacks = True
        self.notes: list[str] = []  # things worth telling the user after the run

    @classmethod
    def create(cls, api_key: str) -> Self:
        return cls(anthropic.Anthropic(api_key=api_key, max_retries=MAX_RETRIES))

    def take_records(self) -> list[CallRecord]:
        """Return the records of the calls made since the last time, and forget them."""
        records, self.records = self.records, []
        return records

    def structured[T: BaseModel](
        self,
        *,
        agent: str,
        model: str,
        system: str,
        prompt: str,
        output_type: type[T],
        effort: str = "medium",
        max_tokens: int = 8000,
    ) -> T:
        """Ask for data, not prose: the answer is validated into output_type (structured output)."""
        try:
            response = self._call(
                self.client.beta.messages.parse,
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_format=output_type,
                output_config={"effort": effort},  # effort: how much the model thinks
            )
        except ValidationError as error:  # the text was not valid JSON for output_type
            raise LLMError(f"the answer did not match the expected format: {error}") from error
        self._record(agent, response)
        _check_stop_reason(response)
        if response.parsed_output is None:
            raise LLMError("the response had no structured answer")
        return response.parsed_output

    def ask_with_web_search(
        self,
        *,
        agent: str,
        model: str,
        prompt: str,
        max_searches: int,
        blocked_domains: list[str],
        effort: str = "low",
        max_tokens: int = 4000,
    ) -> str:
        """Let Claude search the web (server-side tool) and return its final text answer."""
        tool: dict[str, Any] = {
            "type": "web_search_20260209",
            "name": "web_search",
            "max_uses": max_searches,
            "user_location": {
                "type": "approximate",
                "country": "FI",
                "timezone": "Europe/Helsinki",
            },
        }
        if blocked_domains:
            tool["blocked_domains"] = blocked_domains
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        for _ in range(MAX_CONTINUATIONS + 1):
            response = self._call(
                self.client.beta.messages.create,
                model=model,
                max_tokens=max_tokens,
                messages=messages,
                tools=[tool],
                output_config={"effort": effort},
            )
            self._record(agent, response)
            if response.stop_reason != "pause_turn":
                break
            # Send the paused turn back as is: the server continues where it stopped.
            messages = [messages[0], {"role": "assistant", "content": response.content}]
        _check_stop_reason(response)
        return "\n".join(block.text for block in response.content if block.type == "text")

    def _call(self, method: Any, *, model: str, **request: Any) -> Any:
        """Make the API call, with the server-side fallback when the model has one.

        The fallback is a beta feature. If the account does not have it, the API
        answers 400 about the anthropic-beta header: then continue without it.
        """
        options = _fallback_options(model) if self.use_fallbacks else {}
        try:
            return method(model=model, **request, **options)
        except anthropic.BadRequestError as error:
            if not options or "anthropic-beta" not in str(error):
                raise
            self.use_fallbacks = False
            self.notes.append(
                "The server-side fallback (a beta feature) is not enabled for your account, "
                "so the calls were made without it."
            )
            return method(model=model, **request)

    def _record(self, agent: str, response: Any) -> None:
        usage = response.usage
        server_tools = getattr(usage, "server_tool_use", None)
        self.records.append(
            CallRecord(
                agent=agent,
                model=response.model,  # the model that actually answered
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                web_searches=(server_tools.web_search_requests or 0) if server_tools else 0,
            )
        )


def _fallback_options(model: str) -> dict[str, Any]:
    if model not in SERVER_FALLBACK_MODELS:
        return {}
    return {"betas": [FALLBACK_BETA], "fallbacks": "default"}


def _check_stop_reason(response: Any) -> None:
    # Always check the stop reason before trusting the content.
    if response.stop_reason == "refusal":
        raise LLMError("Claude declined the request")
    if response.stop_reason == "max_tokens":
        raise LLMError("the answer was cut off (max_tokens)")
    if response.stop_reason == "pause_turn":
        raise LLMError("the web search did not finish")
