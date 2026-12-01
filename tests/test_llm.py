import json
from types import SimpleNamespace

import anthropic
import httpx2  # the HTTP library of the Anthropic SDK (a fork of httpx)
import pytest
from pydantic import BaseModel

from hakemusagentti.integrations.llm import FALLBACK_BETA, Claude, LLMError


class Answer(BaseModel):
    website: str | None
    sure: bool


def response(stop_reason="end_turn", parsed=None, text="", searches=None, model="m"):
    """An object shaped like the SDK's response."""
    server_tool_use = SimpleNamespace(web_search_requests=searches) if searches else None
    return SimpleNamespace(
        model=model,
        stop_reason=stop_reason,
        parsed_output=parsed,
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=100, output_tokens=20, server_tool_use=server_tool_use),
    )


class FakeAnthropic:
    """Duck-typed stand-in for anthropic.Anthropic: client.beta.messages.parse/create."""

    def __init__(self, *responses):
        self.calls = []
        self.responses = list(responses)
        self.beta = SimpleNamespace(
            messages=SimpleNamespace(parse=self._answer, create=self._answer)
        )

    def _answer(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def ask(claude, model="claude-sonnet-5-5"):
    return claude.structured(
        agent="test", model=model, system="system", prompt="prompt", output_type=Answer
    )


def test_structured_returns_the_parsed_answer_and_records_tokens():
    fake = FakeAnthropic(response(parsed=Answer(website="https://x.fi", sure=True)))
    claude = Claude(fake)

    assert ask(claude) == Answer(website="https://x.fi", sure=True)

    call = fake.calls[0]
    assert call["output_format"] is Answer
    assert call["output_config"] == {"effort": "medium"}
    assert call["fallbacks"] == "default" and call["betas"] == [FALLBACK_BETA]
    [record] = claude.take_records()
    assert (record.agent, record.input_tokens, record.output_tokens) == ("test", 100, 20)
    assert claude.take_records() == []  # taken records are forgotten


def test_models_without_server_fallback_get_no_fallback_options():
    fake = FakeAnthropic(response(parsed=Answer(website=None, sure=False)))
    ask(Claude(fake), model="claude-haiku-5-5")
    assert "fallbacks" not in fake.calls[0]


@pytest.mark.parametrize(
    ("stop_reason", "message"),
    [("refusal", "declined"), ("max_tokens", "cut off")],
)
def test_unusable_answers_raise_but_tokens_are_still_recorded(stop_reason, message):
    claude = Claude(FakeAnthropic(response(stop_reason=stop_reason)))
    with pytest.raises(LLMError, match=message):
        ask(claude)
    assert len(claude.take_records()) == 1  # the tokens were used (and paid) anyway


def test_web_search_continues_a_paused_turn_and_counts_searches():
    fake = FakeAnthropic(
        response(stop_reason="pause_turn", searches=2),
        response(text="Found it.\nWEBSITE: https://x.fi", searches=1),
    )
    claude = Claude(fake)

    answer = claude.ask_with_web_search(
        agent="search", model="claude-sonnet-5-5", prompt="Find", max_searches=3,
        blocked_domains=["finder.fi"],
    )  # fmt: skip

    assert answer.endswith("WEBSITE: https://x.fi")
    assert len(fake.calls) == 2  # the paused turn was sent back once
    tool = fake.calls[0]["tools"][0]
    assert tool["type"] == "web_search_20260209"
    assert tool["max_uses"] == 3 and tool["blocked_domains"] == ["finder.fi"]
    assert fake.calls[1]["messages"][1]["role"] == "assistant"
    assert sum(record.web_searches for record in claude.take_records()) == 3


def message_json(text: str = '{"website": "https://x.fi", "sure": true}') -> dict:
    """A Messages API response, as the real server would send it."""
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1500, "output_tokens": 250},
    }


def real_client(server) -> anthropic.Anthropic:
    """The real Anthropic SDK, talking to a fake HTTP server instead of the internet."""
    return anthropic.Anthropic(
        api_key="test-key-not-real",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(server)),
        max_retries=0,
    )


def test_real_sdk_sends_the_expected_request():
    """The real Anthropic SDK against a fake HTTP server: checks the actual request body."""
    seen = {}

    def server(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = json.loads(request.content)
        seen["beta"] = request.headers.get("anthropic-beta", "")
        return httpx2.Response(200, json=message_json())

    claude = Claude(real_client(server))

    assert ask(claude) == Answer(website="https://x.fi", sure=True)

    body = seen["body"]
    assert body["model"] == "claude-sonnet-5-5"
    assert body["fallbacks"] == "default"
    assert FALLBACK_BETA in seen["beta"]
    assert body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert set(body["output_config"]["format"]["schema"]["properties"]) == {"website", "sure"}
    assert claude.take_records()[0].input_tokens == 1500


def test_account_without_the_fallback_beta_continues_without_it():
    """The API answers 400 to a beta the account does not have: retry once without it."""
    betas_sent = []

    def server(request: httpx2.Request) -> httpx2.Response:
        beta = request.headers.get("anthropic-beta", "")
        betas_sent.append(FALLBACK_BETA in beta)
        if FALLBACK_BETA in beta:
            error = f"Unexpected value(s) `{FALLBACK_BETA}` for the `anthropic-beta` header."
            return httpx2.Response(
                400,
                json={
                    "type": "error",
                    "error": {"type": "invalid_request_error", "message": error},
                },
            )
        return httpx2.Response(200, json=message_json())

    claude = Claude(real_client(server))

    assert ask(claude).website == "https://x.fi"
    assert ask(claude).website == "https://x.fi"
    assert betas_sent == [True, False, False]  # tried once, then never again in this run
    assert "not enabled for your account" in claude.notes[0]


def test_other_bad_requests_are_not_retried():
    def server(request: httpx2.Request) -> httpx2.Response:
        error = {"type": "invalid_request_error", "message": "prompt is too long"}
        return httpx2.Response(400, json={"type": "error", "error": error})

    with pytest.raises(anthropic.BadRequestError, match="prompt is too long"):
        ask(Claude(real_client(server)))
