"""Unit tests for the chat building blocks: prompts, tokens and SSE framing."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from app.core.constants import SSE_DONE_SENTINEL
from app.models.user import User
from app.services.prompts import (
    BASE_SYSTEM_PROMPT,
    IdentitySection,
    PromptContext,
    SystemPromptBuilder,
    TemporalSection,
    UserProfileSection,
    default_sections,
    get_prompt_builder,
)
from app.utils.sse import sse_comment, sse_error, sse_event, sse_sentinel
from app.utils.tokens import (
    TokenUsage,
    estimate_messages_tokens,
    estimate_tokens,
    prompt_text,
)

NOW = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)


def make_user(**overrides: object) -> User:
    """Build a transient user for prompt personalisation."""
    defaults: dict[str, object] = {
        "id": uuid.uuid4(),
        "email": "mubashir@queryly-test.dev",
        "username": "mubashir",
        "hashed_password": "digest",
        "first_name": "Mubashir",
        "last_name": "Gul",
        "timezone": "Asia/Karachi",
        "language": "en",
        "is_active": True,
        "is_verified": False,
        "is_superuser": False,
    }
    return User(**(defaults | overrides))


class TestSystemPrompt:
    """The prompt is assembled from independent sections."""

    def test_the_base_prompt_is_always_present(self) -> None:
        prompt = SystemPromptBuilder().build(PromptContext(now=NOW))

        assert BASE_SYSTEM_PROMPT.splitlines()[0] in prompt

    def test_the_current_date_is_stated(self) -> None:
        prompt = SystemPromptBuilder().build(PromptContext(now=NOW))

        assert "2026-08-03" in prompt

    def test_the_profile_personalises_the_prompt(self) -> None:
        user = make_user(city="Karachi", country="PK")

        prompt = SystemPromptBuilder().build(PromptContext(user=user, now=NOW))

        assert "Mubashir Gul" in prompt
        assert "Karachi, PK" in prompt
        assert "Asia/Karachi" in prompt

    def test_a_non_english_preference_is_stated(self) -> None:
        prompt = SystemPromptBuilder().build(PromptContext(user=make_user(language="ur"), now=NOW))

        assert "'ur'" in prompt

    def test_an_anonymous_context_omits_the_profile_block(self) -> None:
        assert UserProfileSection().render(PromptContext(now=NOW)) is None

    def test_sections_render_in_order(self) -> None:
        builder = SystemPromptBuilder()

        assert [section.name for section in builder.sections] == [
            "identity",
            "temporal",
            "user_profile",
            # Contribute nothing until a turn carries search results or places.
            "web_search",
            "nearby_places",
        ]

    def test_the_prompt_is_a_system_message(self) -> None:
        message = SystemPromptBuilder().as_message(PromptContext(now=NOW))

        assert message["role"] == "system"
        assert message["content"]

    def test_the_default_builder_uses_the_default_sections(self) -> None:
        assert [s.name for s in get_prompt_builder().sections] == [
            s.name for s in default_sections()
        ]


class TestPromptExtensibility:
    """A future capability plugs in without touching the builder."""

    def test_a_new_section_is_composed_in(self) -> None:
        """This is how Prompt #6 will add web search, maps or location."""

        @dataclass(frozen=True, slots=True)
        class WebSearchSection:
            """Grounds the answer in search results, when there are any."""

            name: str = "web_search"

            def render(self, context: PromptContext) -> str | None:
                if not context.search_results:
                    return None
                lines = [f"- {item['title']}: {item['url']}" for item in context.search_results]
                return "Use these search results:\n" + "\n".join(lines)

        builder = SystemPromptBuilder()
        builder.register_section(WebSearchSection())

        without = builder.build(PromptContext(now=NOW))
        with_results = builder.build(
            PromptContext(
                now=NOW,
                search_results=[{"title": "Indexes", "url": "https://example.dev/indexes"}],
            )
        )

        assert "search results" not in without
        assert "https://example.dev/indexes" in with_results

    def test_a_section_can_be_inserted_at_a_position(self) -> None:
        builder = SystemPromptBuilder(sections=[IdentitySection()])
        builder.register_section(TemporalSection(), index=0)

        assert [section.name for section in builder.sections] == ["temporal", "identity"]

    def test_the_context_carries_the_future_capability_fields(self) -> None:
        context = PromptContext(
            location={"city": "Karachi"},
            search_results=[{"title": "x"}],
            places=[{"name": "y"}],
            businesses=[{"name": "z"}],
            extras={"anything": True},
        )

        assert context.location and context.search_results
        assert context.places and context.businesses and context.extras


class TestTokenAccounting:
    """Reported usage is preferred; estimates are flagged."""

    def test_provider_usage_is_taken_verbatim(self) -> None:
        usage = TokenUsage.from_provider(
            {"prompt_tokens": 42, "completion_tokens": 128, "total_tokens": 170}
        )

        assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (42, 128, 170)
        assert usage.estimated is False

    def test_a_missing_total_is_derived(self) -> None:
        usage = TokenUsage.from_provider({"prompt_tokens": 10, "completion_tokens": 5})

        assert usage.total_tokens == 15

    def test_absent_usage_is_reported_as_an_estimate(self) -> None:
        usage = TokenUsage.from_provider(None)

        assert usage.total_tokens == 0
        assert usage.estimated is True

    def test_usage_reads_from_an_object_too(self) -> None:
        @dataclass
        class ProviderUsage:
            prompt_tokens: int = 7
            completion_tokens: int = 3
            total_tokens: int = 10

        assert TokenUsage.from_provider(ProviderUsage()).total_tokens == 10

    def test_malformed_fields_do_not_raise(self) -> None:
        usage = TokenUsage.from_provider({"prompt_tokens": None, "completion_tokens": "many"})

        assert usage.total_tokens == 0

    def test_estimation_scales_with_length(self) -> None:
        assert estimate_tokens("") == 0
        assert estimate_tokens("a") == 1
        assert estimate_tokens("a" * 400) == 100

    def test_estimated_usage_is_flagged(self) -> None:
        usage = TokenUsage.estimate("a" * 40, "b" * 80)

        assert usage.prompt_tokens == 10
        assert usage.completion_tokens == 20
        assert usage.total_tokens == 30
        assert usage.estimated is True

    def test_message_estimation_includes_role_overhead(self) -> None:
        messages = [{"role": "user", "content": "a" * 40}]

        assert estimate_messages_tokens(messages) == 14

    def test_prompt_text_flattens_messages(self) -> None:
        text = prompt_text(
            [{"role": "system", "content": "one"}, {"role": "user", "content": "two"}]
        )

        assert text == "one\ntwo"

    def test_usage_serialises_for_the_wire(self) -> None:
        assert TokenUsage(1, 2, 3).as_dict() == {
            "prompt_tokens": 1,
            "completion_tokens": 2,
            "total_tokens": 3,
            "estimated": False,
        }


class TestSSEFraming:
    """Frames follow the EventSource wire format."""

    def test_an_event_is_a_single_data_frame(self) -> None:
        frame = sse_event({"event": "delta", "content": "hello"})

        assert frame.startswith("data: ")
        assert frame.endswith("\n\n")
        assert frame.count("\n\n") == 1

    def test_the_payload_round_trips(self) -> None:
        payload = {"event": "delta", "content": "héllo — ünicode"}

        decoded = json.loads(sse_event(payload).removeprefix("data: ").strip())

        assert decoded == payload

    def test_newlines_in_content_do_not_split_the_frame(self) -> None:
        """A literal newline inside the text must stay inside one frame."""
        frame = sse_event({"event": "delta", "content": "line one\nline two"})

        assert frame.count("\n\n") == 1
        assert json.loads(frame.removeprefix("data: ").strip())["content"] == "line one\nline two"

    def test_uuids_are_serialised(self) -> None:
        identifier = uuid.uuid4()

        frame = sse_event({"conversation_id": identifier})

        assert str(identifier) in frame

    def test_the_error_frame_carries_a_code(self) -> None:
        decoded = json.loads(sse_error("ai_timeout", "Too slow.").removeprefix("data: ").strip())

        assert decoded == {"event": "error", "code": "ai_timeout", "message": "Too slow."}

    def test_the_sentinel_closes_the_stream(self) -> None:
        assert sse_sentinel() == f"data: {SSE_DONE_SENTINEL}\n\n"

    def test_a_comment_frame_is_ignorable(self) -> None:
        assert sse_comment("keep-alive") == ": keep-alive\n\n"


class TestChatConfiguration:
    """Model parameters come from configuration."""

    def test_the_defaults_are_sane(self) -> None:
        from app.core.config import get_settings

        config = get_settings()

        assert config.GROQ_MODEL
        assert 0.0 <= config.GROQ_TEMPERATURE <= 2.0
        assert config.GROQ_MAX_TOKENS > 0
        assert config.GROQ_TIMEOUT_SECONDS > 0
        assert config.CHAT_CONTEXT_MESSAGE_LIMIT >= 2

    def test_ai_is_enabled_only_with_a_key(self) -> None:
        from app.core.config import get_settings

        config = get_settings()

        assert config.model_copy(update={"GROQ_API_KEY": None}).ai_enabled is False
        assert config.model_copy(update={"GROQ_API_KEY": "   "}).ai_enabled is False
        assert config.model_copy(update={"GROQ_API_KEY": "gsk_x"}).ai_enabled is True

    @pytest.mark.parametrize("temperature", [-0.1, 2.1])
    def test_out_of_range_temperature_is_rejected(self, temperature: float) -> None:
        from app.core.config import Settings, get_settings

        base = get_settings().model_dump()
        base["GROQ_TEMPERATURE"] = temperature

        with pytest.raises(ValueError, match="GROQ_TEMPERATURE"):
            Settings(_env_file=None, **base)
