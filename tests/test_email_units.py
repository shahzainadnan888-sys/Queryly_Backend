"""Unit tests for the email subsystem: rendering, codes, devices, transport.

Everything here is hermetic. No database, no Redis and — importantly — **no
network**: the Resend transport is driven through an ``httpx`` mock transport,
so a test run can never send a real message however the environment happens to
be configured.

The centrepiece is :class:`TestEveryMessageRenders`, which walks the dispatcher
table and sends one of every :class:`~app.common.enums.EmailType` through the
real service against a recording transport. That single loop ties four things
together that would otherwise drift apart: the sender table, the service
methods, the subject and template tables, and the templates themselves. Because
the Jinja environment uses ``StrictUndefined``, a template that grows a variable
its service method does not supply fails here rather than in somebody's inbox.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.common.enums import OPTIONAL_EMAIL_TYPES, EmailStatus, EmailType, OtpPurpose
from app.core.config import Settings, get_settings
from app.core.constants import OTP_LENGTH, OTP_MAX_ATTEMPTS
from app.core.exceptions import BadRequestError
from app.core.security import hash_value
from app.models.email_log import EmailLog
from app.models.otp import OneTimeCode
from app.models.user import User
from app.schemas.email import OtpIssued, OtpVerifyRequest
from app.services.device_service import describe
from app.services.email_dispatcher import _SENDERS, deliver, queue
from app.services.email_renderer import EmailRenderer, to_text
from app.services.email_service import (
    SUBJECTS,
    TEMPLATES,
    EmailService,
    Recipient,
    format_datetime,
    map_link,
)
from app.services.email_transport import get_email_transport
from app.services.mailjet_client import MailjetClient
from app.services.reengagement_service import CampaignResult
from app.services.resend_client import ResendClient, SendOutcome
from app.services.verification_service import generate_code
from app.utils.datetime_utils import utc_now

SETTINGS = get_settings()

#: A plausible set of arguments for every message the platform sends, keyed the
#: same way the dispatcher keys its senders. Values are the shape the caller
#: actually passes — pre-formatted strings, because a template must never be
#: the place a date is localised.
SAMPLES: dict[EmailType, dict[str, Any]] = {
    EmailType.VERIFICATION_OTP: {"code": "048213"},
    EmailType.WELCOME: {},
    EmailType.PASSWORD_RESET: {"token": "reset-token-abc123"},
    EmailType.LOGIN_ALERT: {
        "login_time": "6 August 2026 at 15:30 UTC",
        "browser": "Chrome 128",
        "operating_system": "macOS 14",
        "location": None,
        "ip_address": "203.0.113.7",
    },
    EmailType.BOOKING_CONFIRMATION: {
        "booking_reference": "QV-8821",
        "booking_id": uuid.uuid4(),
        "property_title": "3 Bed Apartment, Gulberg",
        "property_address": "Gulberg III, Lahore",
        "price": "PKR 45,000/month",
        "visit_date": "8 August 2026",
        "visit_time": "15:30",
        "status": "Confirmed",
        "owner_name": "Ayesha Khan",
        "owner_phone": "+92 300 1234567",
        "latitude": 31.5204,
        "longitude": 74.3587,
    },
    EmailType.BOOKING_CANCELLED: {
        "booking_reference": "QV-8821",
        "property_id": uuid.uuid4(),
        "property_title": "3 Bed Apartment, Gulberg",
        "visit_date": "8 August 2026",
        "visit_time": "15:30",
        "reason": "The owner is no longer available at that time.",
    },
    EmailType.BOOKING_STATUS: {
        "booking_reference": "QV-8821",
        "booking_id": uuid.uuid4(),
        "property_title": "3 Bed Apartment, Gulberg",
        "visit_date": "8 August 2026",
        "visit_time": "15:30",
        "status": "Rescheduled",
        "headline": "Your viewing moved",
        "message": "The agent asked for an hour later.",
        "tone": "info",
    },
    EmailType.CONTACT_OWNER: {
        "sender_name": "Bilal Ahmed",
        "sender_contact": "bilal@queryly.test",
        "property_id": uuid.uuid4(),
        "property_title": "3 Bed Apartment, Gulberg",
        "property_address": "Gulberg III, Lahore",
        "message": "Is the parking included in the rent?",
    },
    EmailType.SUPPORT_TICKET: {
        "ticket_number": "TKT-00042",
        "ticket_id": uuid.uuid4(),
        "subject_line": "Refund not received",
        "category": "Billing",
        "status": "Open",
        "message": "I paid on the 3rd and the refund has not arrived.",
        "created_at": "6 August 2026 at 15:30 PKT",
    },
    EmailType.SUPPORT_TICKET_ADMIN: {
        "ticket_number": "TKT-00042",
        "ticket_id": uuid.uuid4(),
        "subject_line": "Refund not received",
        "category": "Billing",
        "priority": "High",
        "status": "Open",
        "message": "I paid on the 3rd and the refund has not arrived.",
        "created_at": "6 August 2026 at 15:30 PKT",
        "user_name": "Bilal Ahmed",
        "user_email": "bilal@queryly.test",
    },
    EmailType.SUPPORT_REPLY: {
        "ticket_number": "TKT-00042",
        "ticket_id": uuid.uuid4(),
        "subject_line": "Refund not received",
        "category": "Billing",
        "status": "Pending",
        "reply_body": "We have issued the refund; it clears in three days.",
        "reply_author": "Sana from Queryly",
    },
    EmailType.WEEKLY_RECOMMENDATIONS: {
        "sections": [
            {
                "title": "New this week",
                "items": [
                    {
                        "title": "2 Bed Flat, DHA",
                        "location": "DHA Phase 5, Lahore",
                        "price": "PKR 65,000/month",
                        "meta": "2 bed",
                        "url": "https://queryly.test/properties/1",
                        "thumbnail": None,
                    }
                ],
            }
        ],
        "city": "Lahore",
    },
    EmailType.COME_BACK: {
        "properties": [
            {
                "title": "2 Bed Flat, DHA",
                "location": "DHA Phase 5, Lahore",
                "price": "PKR 65,000/month",
                "meta": "2 bed",
                "url": "https://queryly.test/properties/1",
                "thumbnail": "https://queryly.test/media/1.jpg",
            }
        ]
    },
    EmailType.MISS_YOU: {
        "properties": [
            {
                "title": "5 Marla House, Bahria",
                "location": "Bahria Town, Lahore",
                "price": "PKR 1,20,00,000",
                "meta": "3 bed",
                "url": "https://queryly.test/properties/2",
                "thumbnail": None,
            }
        ]
    },
}


# ----------------------------------------------------------------------
# Doubles
# ----------------------------------------------------------------------
class FakeSession:
    """The two session calls :class:`EmailService` makes, and nothing else."""

    def __init__(self) -> None:
        """Start with nothing flushed."""
        self.flushes = 0

    async def flush(self) -> None:
        """Count a flush."""
        self.flushes += 1


class FakeLogRepository:
    """An :class:`EmailLogRepository` that keeps its rows in a list."""

    def __init__(self) -> None:
        """Start with an empty log and a session that only flushes."""
        self.session = FakeSession()
        self.entries: list[EmailLog] = []

    async def create(self, **fields: Any) -> EmailLog:
        """Build an unpersisted log row and remember it."""
        entry = EmailLog(**fields)
        entry.attempts = 0
        self.entries.append(entry)
        return entry


class RecordingClient:
    """A transport that records what it was asked to send.

    Stands in for :class:`~app.services.resend_client.ResendClient` wherever a
    test cares about the message rather than the HTTP exchange.
    """

    def __init__(self, outcome: SendOutcome | None = None, *, available: bool = True) -> None:
        """Bind the outcome every send should report.

        Args:
            outcome: What :meth:`send` returns. Defaults to acceptance.
            available: What the service should believe about the transport,
                which is what separates a skip from a failure.
        """
        self.sent: list[dict[str, Any]] = []
        self.outcome = outcome or SendOutcome(delivered=True, message_id="msg_1", attempts=1)
        self.is_available = available

    async def send(self, **fields: Any) -> SendOutcome:
        """Record one send and return the configured outcome."""
        self.sent.append(fields)
        return self.outcome


def build_service(
    client: RecordingClient | None = None,
) -> tuple[EmailService, FakeLogRepository, RecordingClient]:
    """Return a service wired to doubles, with the doubles alongside it."""
    logs = FakeLogRepository()
    transport = client or RecordingClient()
    service = EmailService(logs, client=transport, config=SETTINGS)  # type: ignore[arg-type]
    return service, logs, transport


def mock_transport_client(handler: Any, *, config: Settings) -> ResendClient:
    """Return a Resend client whose HTTP calls are answered in-process.

    The client is built normally and then handed a pre-made ``AsyncClient``, so
    everything above the socket — payload construction, retry policy, error
    interpretation — is the real code path.

    Args:
        handler: Callable taking a request and returning a response.
        config: Settings the client should read.

    Returns:
        A client that never opens a connection.
    """
    client = ResendClient(config)
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=config.RESEND_BASE_URL,
    )
    return client


def sending_settings(**overrides: Any) -> Settings:
    """Return settings with Resend switched on and the backoff made instant.

    Mailjet is explicitly cleared. The provider is chosen by what is
    configured, and the environment running the suite may well have Mailjet
    credentials in it — a Resend test has to describe a Resend deployment
    rather than inherit whichever one the developer happens to have.
    """
    return SETTINGS.model_copy(
        update={
            "EMAIL_ENABLED": True,
            "RESEND_API_KEY": "re_test_key",
            "RESEND_FROM_EMAIL": "hello@queryly.test",
            "RESEND_FROM_NAME": "Queryly",
            "RESEND_REPLY_TO": None,
            "MAILJET_API_KEY": None,
            "MAILJET_SECRET_KEY": None,
            "EMAIL_MAX_ATTEMPTS": 3,
            # Real backoff is seconds. A retry test must not spend them.
            "EMAIL_RETRY_BACKOFF_SECONDS": 0.001,
            **overrides,
        }
    )


#: Credentials the Mailjet tests run with. Fake, and asserted never to appear
#: in anything the client hands back.
MAILJET_KEY = "mj-test-api-key-0123456789abcdef"
MAILJET_SECRET = "mj-test-secret-fedcba9876543210"


def mailjet_settings(**overrides: Any) -> Settings:
    """Return settings describing a Mailjet deployment."""
    return SETTINGS.model_copy(
        update={
            "EMAIL_ENABLED": True,
            "MAILJET_API_KEY": MAILJET_KEY,
            "MAILJET_SECRET_KEY": MAILJET_SECRET,
            "MAILJET_FROM_EMAIL": "hello@queryly.test",
            "MAILJET_FROM_NAME": "Queryly",
            "RESEND_API_KEY": None,
            "EMAIL_MAX_ATTEMPTS": 3,
            "EMAIL_RETRY_BACKOFF_SECONDS": 0.001,
            **overrides,
        }
    )


class FakeResponse:
    """The two things :class:`MailjetClient` reads off a vendor response."""

    def __init__(self, status_code: int, body: Any) -> None:
        """Bind a status and a body; ``None`` means it will not decode."""
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        """Return the body, or raise the way a non-JSON response would."""
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


def accepted(message_id: str = "mj_msg_1") -> FakeResponse:
    """Return the response Mailjet gives for a message it took."""
    return FakeResponse(
        200,
        {
            "Messages": [
                {
                    "Status": "success",
                    "To": [{"Email": "user@queryly.test", "MessageUUID": message_id}],
                }
            ]
        },
    )


class FakeMailjet:
    """A stand-in for ``mailjet_rest.Client``.

    Answers each call with the next scripted response, repeating the last one
    once the script runs out, so a retry test can say "fails, then succeeds"
    or "always fails" without counting.
    """

    def __init__(self, *responses: Any) -> None:
        """Script the responses and start recording."""
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.closed = False
        self.send = self

    def create(self, *, data: dict[str, Any]) -> Any:
        """Record one payload and answer it, raising a scripted exception."""
        self.calls.append(data)
        index = min(len(self.calls) - 1, len(self._responses) - 1)
        answer = self._responses[index]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self) -> None:
        """Record that the session was closed."""
        self.closed = True


def mailjet_client(*responses: Any, **overrides: Any) -> tuple[MailjetClient, FakeMailjet]:
    """Return a Mailjet client whose vendor calls are answered in-process.

    The client is built normally and then handed the double, so everything
    above the socket — payload construction, retry policy, the reading of a
    per-message status out of a 200 — is the real code path.

    Args:
        *responses: What the vendor answers, in order. An ``Exception`` is
            raised instead of returned.
        **overrides: Settings overrides.

    Returns:
        The client and the double it will call.
    """
    client = MailjetClient(mailjet_settings(**overrides))
    vendor = FakeMailjet(*responses)
    client._client = vendor
    return client, vendor


# ----------------------------------------------------------------------
# One-time codes
# ----------------------------------------------------------------------
class TestCodeGeneration:
    """The code itself: how long, how random, how it is written down."""

    def test_a_code_is_six_digits(self) -> None:
        for _ in range(200):
            code = generate_code()
            assert len(code) == OTP_LENGTH
            assert code.isdigit()

    def test_a_leading_zero_is_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Trimming it would make one code in ten a digit short, and a short
        # code is one the verifier will never match.
        monkeypatch.setattr(
            "app.services.verification_service.secrets.randbelow", lambda _ceiling: 213
        )

        assert generate_code() == "000213"

    def test_codes_are_not_all_the_same(self) -> None:
        assert len({generate_code() for _ in range(50)}) > 1

    def test_the_code_is_stored_only_as_a_digest(self) -> None:
        code = "048213"
        record = OneTimeCode(
            user_id=uuid.uuid4(),
            purpose=OtpPurpose.EMAIL_VERIFICATION,
            code_hash=hash_value(code),
            email="user@queryly.test",
            expires_at=utc_now() + timedelta(minutes=10),
            attempts=0,
            consumed=False,
        )

        assert code not in record.code_hash
        assert record.code_hash == hash_value(code)
        # And not in the debug representation either, which ends up in logs.
        assert code not in repr(record)


class TestCodeLifecycle:
    """When a code stops being usable."""

    @staticmethod
    def build(**overrides: Any) -> OneTimeCode:
        fields: dict[str, Any] = {
            "user_id": uuid.uuid4(),
            "purpose": OtpPurpose.EMAIL_VERIFICATION,
            "code_hash": hash_value("048213"),
            "email": "user@queryly.test",
            "expires_at": utc_now() + timedelta(minutes=10),
            "consumed": False,
            "attempts": 0,
        }
        return OneTimeCode(**(fields | overrides))

    def test_a_fresh_code_is_usable(self) -> None:
        assert self.build().is_usable is True

    def test_an_expired_code_is_not(self) -> None:
        record = self.build(expires_at=utc_now() - timedelta(seconds=1))

        assert record.is_expired is True
        assert record.is_usable is False

    def test_a_spent_code_is_not(self) -> None:
        record = self.build()
        record.consume()

        assert record.consumed is True
        assert record.consumed_at is not None
        assert record.is_usable is False

    def test_wrong_guesses_burn_the_code_at_the_cap(self) -> None:
        record = self.build()

        for _ in range(OTP_MAX_ATTEMPTS - 1):
            record.record_failure()
        assert record.is_usable is True

        record.record_failure()

        # Six digits is a small keyspace: an attacker who may keep guessing
        # forever eventually wins, so the code is burnt rather than merely
        # rejected.
        assert record.is_exhausted is True
        assert record.consumed is True
        assert record.is_usable is False


class TestFailedAttemptsSurvive:
    """A wrong guess has to outlive the error it causes.

    ``verify_code`` raises straight after counting a failure, and the
    request-scoped session rolls back on the way out of a failed request. An
    increment that was only *flushed* would be rolled back with it, leaving the
    attempt cap counting towards five and never arriving — which is the entire
    defence a six-digit code has. These tests pin the counter to a **commit**,
    because the integration harness shares one session that never rolls back
    and so cannot tell the two apart.
    """

    class Session:
        """Records which durability call the service made."""

        def __init__(self) -> None:
            """Start with nothing flushed and nothing committed."""
            self.flushes = 0
            self.commits = 0

        async def flush(self) -> None:
            self.flushes += 1

        async def commit(self) -> None:
            self.commits += 1

    class Codes:
        """Just enough of ``OneTimeCodeRepository`` to answer one lookup."""

        def __init__(self, session: Any, record: OneTimeCode | None) -> None:
            """Bind the session and the one record ``find_active`` will return."""
            self.session = session
            self._record = record

        async def find_active(self, *, user_id: Any, purpose: Any) -> OneTimeCode | None:
            return self._record

    def build(self, record: OneTimeCode | None) -> tuple[Any, Any]:
        """Return a service wired to doubles, with the session alongside it."""
        from app.services.verification_service import VerificationService

        session = self.Session()
        codes = self.Codes(session, record)
        return VerificationService(codes=codes, users=object(), config=SETTINGS), session  # type: ignore[arg-type]

    @staticmethod
    def code_for(attempts: int = 0) -> OneTimeCode:
        return OneTimeCode(
            user_id=uuid.uuid4(),
            purpose=OtpPurpose.EMAIL_VERIFICATION,
            code_hash=hash_value("048213"),
            email="user@queryly.test",
            expires_at=utc_now() + timedelta(minutes=10),
            consumed=False,
            attempts=attempts,
        )

    async def test_a_wrong_guess_is_committed_not_merely_flushed(self) -> None:
        record = self.code_for()
        service, session = self.build(record)
        user = User(id=uuid.uuid4(), email="user@queryly.test", is_verified=False)

        with pytest.raises(BadRequestError):
            await service.verify_code(user, "999999")

        assert record.attempts == 1
        assert session.commits == 1, "the counter would be rolled back with the failed request"

    async def test_the_remaining_allowance_counts_down(self) -> None:
        record = self.code_for(attempts=3)
        service, _ = self.build(record)
        user = User(id=uuid.uuid4(), email="user@queryly.test", is_verified=False)

        with pytest.raises(BadRequestError) as raised:
            await service.verify_code(user, "999999")

        assert raised.value.details == {"attempts_remaining": 1}

    async def test_the_last_guess_burns_the_code(self) -> None:
        record = self.code_for(attempts=OTP_MAX_ATTEMPTS - 1)
        service, _ = self.build(record)
        user = User(id=uuid.uuid4(), email="user@queryly.test", is_verified=False)

        with pytest.raises(BadRequestError) as raised:
            await service.verify_code(user, "999999")

        assert record.consumed is True
        assert raised.value.details == {"attempts_remaining": 0}
        assert "Request a new code" in str(raised.value)


class TestCodeSchemas:
    """What a client may send, and what it is told back."""

    def test_a_pasted_code_with_spaces_is_accepted(self) -> None:
        assert OtpVerifyRequest(code="048 213").code == "048213"

    def test_a_pasted_code_with_dashes_is_accepted(self) -> None:
        assert OtpVerifyRequest(code="048-213").code == "048213"

    @pytest.mark.parametrize("value", ["04821", "0482134", "abcdef", "04821a", ""])
    def test_anything_that_is_not_six_digits_is_refused(self, value: str) -> None:
        with pytest.raises(ValidationError):
            OtpVerifyRequest(code=value)

    def test_the_issued_response_cannot_carry_the_code(self) -> None:
        # Not "does not" — cannot. A field that carries it in development is a
        # field somebody eventually reads in production.
        assert "code" not in OtpIssued.model_fields

        issued = OtpIssued(
            email="us***@queryly.test",
            purpose=OtpPurpose.EMAIL_VERIFICATION,
            expires_in=600,
            resend_after=60,
        )

        assert "048213" not in issued.model_dump_json()


class TestEmailLogTransitions:
    """A log row records what happened, including when nothing was attempted."""

    def entry(self) -> EmailLog:
        """Build an unpersisted, pending log row."""
        return EmailLog(
            email_type=EmailType.PASSWORD_RESET,
            recipient="user@queryly.test",
            subject="Welcome to Queryly",
            status=EmailStatus.PENDING,
        )

    def test_a_send_records_when_and_which_message(self) -> None:
        entry = self.entry()

        entry.mark_sent("msg_abc")

        assert entry.status is EmailStatus.SENT
        assert entry.provider_message_id == "msg_abc"
        assert entry.sent_at is not None
        assert entry.error is None

    def test_a_success_after_a_failure_clears_the_error(self) -> None:
        entry = self.entry()
        entry.mark_failed("Timed out.")

        entry.mark_sent("msg_abc")

        assert entry.error is None

    def test_a_failure_records_why(self) -> None:
        entry = self.entry()

        entry.mark_failed("The provider rejected the address.")

        assert entry.status is EmailStatus.FAILED
        assert entry.error == "The provider rejected the address."
        assert entry.sent_at is None

    def test_a_long_failure_reason_is_truncated_to_fit_the_column(self) -> None:
        entry = self.entry()

        entry.mark_failed("x" * 10_000)

        assert 0 < len(entry.error or "") < 10_000

    def test_a_skip_is_not_a_failure(self) -> None:
        # Switching email off in an environment must not look like an outage
        # in the delivery rate.
        entry = self.entry()

        entry.mark_skipped("Email delivery is disabled.")

        assert entry.status is EmailStatus.SKIPPED
        assert entry.status is not EmailStatus.FAILED

    @pytest.mark.parametrize(
        ("status", "terminal"),
        [
            (EmailStatus.PENDING, False),
            (EmailStatus.SENT, True),
            (EmailStatus.FAILED, True),
            (EmailStatus.SKIPPED, True),
        ],
    )
    def test_only_pending_expects_another_attempt(
        self, status: EmailStatus, terminal: bool
    ) -> None:
        assert status.is_terminal is terminal


# ----------------------------------------------------------------------
# Devices
# ----------------------------------------------------------------------
class TestDeviceDescription:
    """What a user agent is turned into, and what makes a device 'new'."""

    @pytest.mark.parametrize(
        ("agent", "browser", "system"),
        [
            (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Chrome 128",
                "macOS 10",
            ),
            (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36 Edg/127.0.0.0",
                "Edge 127",
                "Windows 10 or 11",
            ),
            (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:129.0) Gecko/20100101 Firefox/129.0",
                "Firefox 129",
                "Windows 10 or 11",
            ),
            (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5_1 like Mac OS X) AppleWebKit/605.1.15 "
                "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
                "Safari 17",
                "iOS 17",
            ),
            (
                "Mozilla/5.0 (Linux; Android 14; SM-S911B) AppleWebKit/537.36 "
                "(KHTML, like Gecko) SamsungBrowser/25.0 Chrome/121.0.0.0 Mobile Safari/537.36",
                "Samsung Internet 25",
                "Android 14",
            ),
        ],
    )
    def test_known_clients_are_named(self, agent: str, browser: str, system: str) -> None:
        # Edge reports itself as Chrome and Chrome reports itself as Safari, so
        # these assertions are really about the order of the pattern table.
        info = describe(agent, "203.0.113.7")

        assert info.browser == browser
        assert info.operating_system == system

    def test_an_unrecognisable_agent_is_described_rather_than_rejected(self) -> None:
        info = describe("curl/8.4.0", "203.0.113.7")

        assert info.browser == "Unknown browser"
        assert info.operating_system == "Unknown system"
        assert info.fingerprint

    def test_a_missing_agent_is_tolerated(self) -> None:
        info = describe(None, None)

        assert info.fingerprint
        assert info.raw_user_agent == ""

    def test_a_very_long_agent_is_truncated(self) -> None:
        info = describe("A" * 5_000, "203.0.113.7")

        assert len(info.raw_user_agent) == 400

    def test_a_patch_release_is_not_a_new_device(self) -> None:
        # Otherwise every browser update mails every user.
        chrome = "Mozilla/5.0 (Windows NT 10.0) Chrome/{}.0.0.0 Safari/537.36"

        first = describe(chrome.format("128"), "203.0.113.7")
        second = describe(chrome.format("128.6613.120"), "203.0.113.7")

        assert first.fingerprint == second.fingerprint

    def test_moving_within_one_network_is_the_same_device(self) -> None:
        # A phone changing cell tower keeps its /24. Alerting on that is the
        # noise that trains people to ignore the alert.
        agent = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) Version/17.5 Safari/604.1"

        first = describe(agent, "203.0.113.7")
        second = describe(agent, "203.0.113.204")

        assert first.fingerprint == second.fingerprint

    def test_moving_to_another_network_is_a_new_device(self) -> None:
        agent = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) Version/17.5 Safari/604.1"

        first = describe(agent, "203.0.113.7")
        second = describe(agent, "198.51.100.7")

        assert first.fingerprint != second.fingerprint

    def test_an_ipv6_address_is_narrowed_to_its_prefix(self) -> None:
        agent = "Mozilla/5.0 (Windows NT 10.0) Firefox/129.0"

        first = describe(agent, "2001:db8:abcd:0012::1")
        second = describe(agent, "2001:db8:abcd:ffff::9")

        assert first.fingerprint == second.fingerprint

    def test_a_malformed_address_does_not_raise(self) -> None:
        info = describe("Mozilla/5.0 (Windows NT 10.0) Firefox/129.0", "not-an-address")

        assert info.fingerprint
        assert info.ip_address == "not-an-address"

    def test_a_different_browser_on_one_network_is_a_new_device(self) -> None:
        network = "203.0.113.7"

        chrome = describe("Mozilla/5.0 (Windows NT 10.0) Chrome/128.0.0.0 Safari/537.36", network)
        firefox = describe("Mozilla/5.0 (Windows NT 10.0; rv:129.0) Firefox/129.0", network)

        assert chrome.fingerprint != firefox.fingerprint

    def test_the_fingerprint_is_a_digest_rather_than_the_address(self) -> None:
        info = describe("Mozilla/5.0 (Windows NT 10.0) Firefox/129.0", "203.0.113.7")

        assert "203.0.113" not in info.fingerprint
        assert len(info.fingerprint) == 64


# ----------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------
class TestTextAlternative:
    """Deriving the plain-text part from the rendered HTML."""

    def test_markup_is_removed_but_the_words_are_kept(self) -> None:
        text = to_text("<p>Hello <strong>there</strong></p>")

        assert "<" not in text
        assert "Hello there" in text

    def test_scripts_and_styles_are_removed_wholesale(self) -> None:
        text = to_text("<style>.a{color:red}</style><script>alert(1)</script><p>Body</p>")

        assert "color:red" not in text
        assert "alert" not in text
        assert "Body" in text

    def test_outlook_only_markup_is_removed(self) -> None:
        html = "<!--[if mso]><table><tr><td>Outlook</td></tr></table><![endif]--><p>Body</p>"

        text = to_text(html)

        assert "Outlook" not in text
        assert "Body" in text

    def test_comments_are_removed(self) -> None:
        text = to_text("<!-- a note to a maintainer --><p>Body</p>")

        assert "maintainer" not in text

    def test_entities_are_decoded(self) -> None:
        text = to_text("<p>Tom &amp; Jerry &copy; 2026</p>")

        assert "Tom & Jerry (c) 2026" in text

    def test_block_ends_become_line_breaks(self) -> None:
        text = to_text("<p>One</p><p>Two</p>")

        assert text.splitlines() == ["One", "Two"]

    def test_blank_runs_are_collapsed(self) -> None:
        text = to_text("<p>One</p>" + "<div></div>" * 20 + "<p>Two</p>")

        assert "\n\n\n" not in text


class TestRenderer:
    """Rendering a template into a message."""

    def test_a_message_has_both_parts(self) -> None:
        renderer = EmailRenderer(SETTINGS)

        message = renderer.render(
            "password_reset.html",
            subject="Reset your password",
            context={
                "name": "Ayesha",
                "reset_url": "https://queryly.test/reset-password?token=x",
                "expires_minutes": 30,
            },
        )

        assert message.subject == "Reset your password"
        assert message.html.strip().startswith("<!")
        assert message.text
        assert "Reset your password" in message.text

    def test_a_missing_variable_is_an_error_rather_than_an_empty_string(self) -> None:
        # StrictUndefined is the whole point: "Hi ," reaching an inbox is worse
        # than a failure that is recorded and visible.
        renderer = EmailRenderer(SETTINGS)

        with pytest.raises(Exception, match=r"undefined|reset_url"):
            renderer.render("password_reset.html", subject="Reset", context={"name": "Ayesha"})

    def test_user_supplied_markup_is_escaped(self) -> None:
        renderer = EmailRenderer(SETTINGS)

        message = renderer.render(
            "support_reply.html",
            subject="Reply",
            context={
                "name": "Ayesha",
                "headline": "Support has replied",
                "intro": "there is a reply.",
                "preview": "A reply.",
                "ticket_number": "TKT-1",
                "subject_line": "Help",
                "category": "Billing",
                "status": "Open",
                "reply_body": "<script>alert('xss')</script>",
                "reply_author": "Agent",
                "ticket_url": "https://queryly.test/support/tickets/1",
            },
        )

        assert "<script>alert" not in message.html
        assert "&lt;script&gt;" in message.html

    def test_an_optional_message_offers_to_stop(self) -> None:
        renderer = EmailRenderer(SETTINGS)

        message = renderer.render(
            "come_back.html",
            subject="Come back",
            context={
                "name": "Ayesha",
                "headline": "Come back",
                "intro": "you were looking.",
                "preview": "Come back.",
                "list_title": "Where you left off",
                "properties": [],
                "cta_label": "Browse",
                "cta_url": "https://queryly.test/properties",
            },
            is_optional=True,
        )

        assert "Manage preferences" in message.html

    def test_a_transactional_message_does_not(self) -> None:
        # Offering to unsubscribe from a password reset would be nonsense.
        renderer = EmailRenderer(SETTINGS)

        message = renderer.render(
            "password_reset.html",
            subject="Reset",
            context={
                "name": "Ayesha",
                "reset_url": "https://queryly.test/reset-password?token=x",
                "expires_minutes": 30,
            },
        )

        assert "Manage preferences" not in message.html


# ----------------------------------------------------------------------
# Every message, end to end down to the transport
# ----------------------------------------------------------------------
class TestEveryMessageRenders:
    """One of each message, through the real service and templates."""

    @pytest.mark.parametrize("email_type", list(EmailType), ids=lambda kind: kind.value)
    async def test_each_message_renders_and_is_sent(self, email_type: EmailType) -> None:
        service, logs, transport = build_service()

        entry = await getattr(service, _SENDERS[email_type])(
            Recipient(email="user@queryly.test", name="Ayesha", user_id=uuid.uuid4()),
            **SAMPLES[email_type],
        )

        assert entry.status is EmailStatus.SENT, entry.error
        assert len(transport.sent) == 1
        sent = transport.sent[0]
        # A message may append a reference to its subject — the admin ticket
        # notification carries the ticket number — but the table is still
        # where the wording comes from, so the sent line has to start with it.
        assert sent["subject"].startswith(SUBJECTS[email_type])
        # And whatever was sent is what was recorded, dynamic part included.
        assert entry.subject == sent["subject"]
        assert sent["html"].strip().startswith("<!")
        assert sent["text"].strip()
        assert "Undefined" not in sent["html"]
        assert logs.entries[0].payload["template"] == TEMPLATES[email_type]

    @pytest.mark.parametrize("email_type", list(EmailType), ids=lambda kind: kind.value)
    async def test_each_message_is_tagged_with_its_kind(self, email_type: EmailType) -> None:
        service, _, transport = build_service()

        await getattr(service, _SENDERS[email_type])(
            Recipient(email="user@queryly.test", name="Ayesha"),
            **SAMPLES[email_type],
        )

        assert transport.sent[0]["tags"] == {"email_type": email_type.value}

    @pytest.mark.parametrize("email_type", sorted(OPTIONAL_EMAIL_TYPES))
    async def test_the_messages_a_user_may_switch_off_say_so(self, email_type: EmailType) -> None:
        service, _, transport = build_service()

        await getattr(service, _SENDERS[email_type])(
            Recipient(email="user@queryly.test", name="Ayesha"),
            **SAMPLES[email_type],
        )

        assert "Manage preferences" in transport.sent[0]["html"]

    @pytest.mark.parametrize(
        "email_type", [kind for kind in EmailType if kind not in OPTIONAL_EMAIL_TYPES]
    )
    async def test_transactional_messages_do_not_offer_to_unsubscribe(
        self, email_type: EmailType
    ) -> None:
        service, _, transport = build_service()

        await getattr(service, _SENDERS[email_type])(
            Recipient(email="user@queryly.test", name="Ayesha"),
            **SAMPLES[email_type],
        )

        assert "Manage preferences" not in transport.sent[0]["html"]

    async def test_a_reset_token_reaches_the_link_but_not_the_log(self) -> None:
        service, _, transport = build_service()

        entry = await service.send_password_reset(
            Recipient(email="user@queryly.test", name="Ayesha"),
            token="reset-token-abc123",
        )

        assert "reset-token-abc123" in transport.sent[0]["html"]
        assert "reset-token-abc123" not in str(entry.payload)

    async def test_a_recipient_with_no_name_is_greeted_anyway(self) -> None:
        service, _, transport = build_service()

        await service.send_password_reset(
            Recipient(email="user@queryly.test"),
            token="reset-token-abc123",
        )

        assert "Hi there" in transport.sent[0]["text"]


class TestDispatchOutcomes:
    """What the log says when the transport does not accept a message."""

    async def test_the_attempt_is_recorded_before_the_transport_is_called(self) -> None:
        # A send that dies mid-flight has to leave a record of what was tried.
        recorded: list[EmailStatus] = []

        class Observer(RecordingClient):
            async def send(self, **fields: Any) -> SendOutcome:
                recorded.append(logs.entries[0].status)
                return await super().send(**fields)

        logs = FakeLogRepository()
        service = EmailService(logs, client=Observer(), config=SETTINGS)  # type: ignore[arg-type]

        await service.send_password_reset(
            Recipient(email="user@queryly.test"),
            token="reset-token-abc123",
        )

        assert recorded == [EmailStatus.PENDING]

    async def test_a_refused_message_is_recorded_as_failed(self) -> None:
        client = RecordingClient(
            SendOutcome(delivered=False, attempts=1, error="Address rejected.", retryable=False)
        )
        service, _, _ = build_service(client)

        entry = await service.send_password_reset(
            Recipient(email="user@queryly.test"),
            token="reset-token-abc123",
        )

        assert entry.status is EmailStatus.FAILED
        assert entry.error == "Address rejected."
        assert entry.attempts == 1

    async def test_a_disabled_transport_skips_rather_than_fails(self) -> None:
        client = RecordingClient(
            SendOutcome(delivered=False, error="Email delivery is disabled."),
            available=False,
        )
        service, _, _ = build_service(client)

        entry = await service.send_password_reset(
            Recipient(email="user@queryly.test"),
            token="reset-token-abc123",
        )

        assert entry.status is EmailStatus.SKIPPED

    async def test_a_broken_template_is_recorded_rather_than_raised(self) -> None:
        # Sending is a side effect of something the user already did. Losing
        # that because a template is wrong would be the wrong trade.
        class BrokenRenderer:
            def render(self, template: str, **_: Any) -> None:
                raise ValueError(f"{template} is broken")

        logs = FakeLogRepository()
        transport = RecordingClient()
        service = EmailService(
            logs,  # type: ignore[arg-type]
            client=transport,  # type: ignore[arg-type]
            renderer=BrokenRenderer(),  # type: ignore[arg-type]
            config=SETTINGS,
        )

        entry = await service.send_password_reset(
            Recipient(email="user@queryly.test"),
            token="reset-token-abc123",
        )

        assert entry.status is EmailStatus.FAILED
        assert "failed to render" in (entry.error or "")
        assert transport.sent == []

    async def test_the_provider_identifier_is_kept_for_support(self) -> None:
        client = RecordingClient(SendOutcome(delivered=True, message_id="msg_xyz", attempts=2))
        service, _, _ = build_service(client)

        entry = await service.send_password_reset(
            Recipient(email="user@queryly.test"),
            token="reset-token-abc123",
        )

        assert entry.provider_message_id == "msg_xyz"
        assert entry.attempts == 2


class TestMalformedDigestSections:
    """The digest is the one message built from a caller-supplied structure."""

    async def test_a_section_with_no_items_is_dropped_rather_than_raising(self) -> None:
        # Everything else here takes scalars. A missing key in this one must
        # not be the single way sending can throw at its caller.
        service, _, transport = build_service()

        entry = await service.send_weekly_recommendations(
            Recipient(email="user@queryly.test"), sections=[{"title": "Broken"}]
        )

        assert entry.status is EmailStatus.SENT
        assert len(transport.sent) == 1

    async def test_an_empty_section_is_dropped(self) -> None:
        service, _, transport = build_service()

        entry = await service.send_weekly_recommendations(
            Recipient(email="user@queryly.test"),
            sections=[{"title": "Nothing new", "items": []}],
        )

        assert entry.status is EmailStatus.SENT
        assert "Nothing new" not in transport.sent[0]["html"]

    async def test_no_sections_at_all_still_renders(self) -> None:
        service, _, transport = build_service()

        entry = await service.send_weekly_recommendations(
            Recipient(email="user@queryly.test"), sections=[]
        )

        assert entry.status is EmailStatus.SENT
        assert transport.sent[0]["text"].strip()

    async def test_the_populated_sections_survive(self) -> None:
        service, _, transport = build_service()

        await service.send_weekly_recommendations(
            Recipient(email="user@queryly.test"),
            sections=[
                {"title": "Empty"},
                SAMPLES[EmailType.WEEKLY_RECOMMENDATIONS]["sections"][0],
            ],
        )

        html = transport.sent[0]["html"]
        assert "New this week" in html
        assert "2 Bed Flat, DHA" in html
        assert "Empty" not in html


# ----------------------------------------------------------------------
# The transport
# ----------------------------------------------------------------------
class TestResendAvailability:
    """When the client believes it can send at all."""

    def test_it_is_unavailable_without_a_key(self) -> None:
        assert ResendClient(sending_settings(RESEND_API_KEY=None)).is_available is False

    def test_it_is_unavailable_when_the_key_is_blank(self) -> None:
        assert ResendClient(sending_settings(RESEND_API_KEY="   ")).is_available is False

    def test_it_is_unavailable_when_email_is_switched_off(self) -> None:
        assert ResendClient(sending_settings(EMAIL_ENABLED=False)).is_available is False

    def test_it_is_available_when_configured(self) -> None:
        assert ResendClient(sending_settings()).is_available is True

    def test_the_sandbox_sender_is_recognised(self) -> None:
        # Everything looks correct in this state until a real user signs up, so
        # it is worth being able to report it.
        client = ResendClient(sending_settings(RESEND_FROM_EMAIL="onboarding@resend.dev"))

        assert client.is_sandbox is True

    def test_a_verified_sender_is_not_the_sandbox(self) -> None:
        assert ResendClient(sending_settings()).is_sandbox is False

    def test_the_from_header_carries_a_display_name(self) -> None:
        assert ResendClient(sending_settings()).sender == "Queryly <hello@queryly.test>"

    def test_the_from_header_is_bare_without_one(self) -> None:
        client = ResendClient(sending_settings(RESEND_FROM_NAME="  "))

        assert client.sender == "hello@queryly.test"


class TestResendDelivery:
    """The HTTP exchange, its retries and its refusals."""

    async def test_a_disabled_transport_reports_why_without_calling_out(self) -> None:
        client = ResendClient(sending_settings(EMAIL_ENABLED=False))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert outcome.retryable is False
        assert "disabled" in (outcome.error or "")

    async def test_an_accepted_message_returns_its_identifier(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"id": "msg_abc"})

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is True
        assert outcome.message_id == "msg_abc"
        assert outcome.attempts == 1
        await client.aclose()

    async def test_the_payload_carries_both_parts_and_the_sender(self) -> None:
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "msg_abc"})

        client = mock_transport_client(handler, config=sending_settings())

        await client.send(
            to="user@queryly.test", subject="Hi", html="<p>Hi</p>", text="Hi", reply_to="a@b.test"
        )

        assert seen[0]["from"] == "Queryly <hello@queryly.test>"
        assert seen[0]["to"] == ["user@queryly.test"]
        assert seen[0]["text"] == "Hi"
        assert seen[0]["reply_to"] == "a@b.test"
        await client.aclose()

    async def test_tags_are_reduced_to_what_the_provider_accepts(self) -> None:
        # A rejected label must not cost the whole message.
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "msg_abc"})

        client = mock_transport_client(handler, config=sending_settings())

        await client.send(
            to="user@queryly.test",
            subject="Hi",
            html="<p>Hi</p>",
            tags={"email type": "booking/confirmation"},
        )

        assert seen[0]["tags"] == [{"name": "email_type", "value": "booking_confirmation"}]
        await client.aclose()

    async def test_a_rejection_is_not_retried(self) -> None:
        # A bad address is rejected identically however many times it is
        # presented; retrying only delays recording the failure.
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(422, json={"message": "Invalid recipient."})

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="nope", subject="Hi", html="<p>Hi</p>")

        assert calls == 1
        assert outcome.delivered is False
        assert outcome.retryable is False
        assert outcome.error == "Invalid recipient."
        await client.aclose()

    @pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
    async def test_a_transient_failure_is_retried_to_the_limit(self, status: int) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(status, json={"message": "Try later."})

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert calls == 3
        assert outcome.attempts == 3
        assert outcome.delivered is False
        assert outcome.retryable is True
        await client.aclose()

    async def test_a_retry_that_succeeds_is_reported_as_delivered(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(503, json={"message": "Down."})
            return httpx.Response(200, json={"id": "msg_abc"})

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is True
        assert outcome.attempts == 2
        await client.aclose()

    async def test_a_timeout_is_retried(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise httpx.ConnectTimeout("timed out")

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert calls == 3
        assert outcome.delivered is False
        assert "did not respond in time" in (outcome.error or "")
        await client.aclose()

    async def test_a_connection_failure_is_retried(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert "could not be reached" in (outcome.error or "")
        await client.aclose()

    async def test_the_sandbox_refusal_is_explained(self) -> None:
        # The one every new deployment hits, and the one whose bare message
        # ("You can only send testing emails…") explains nothing to an operator.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"message": "Not allowed."})

        client = mock_transport_client(
            handler, config=sending_settings(RESEND_FROM_EMAIL="onboarding@resend.dev")
        )

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert "sandbox" in (outcome.error or "")
        assert "RESEND_FROM_EMAIL" in (outcome.error or "")
        await client.aclose()

    async def test_a_non_json_error_body_is_still_reported(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="Bad Request")

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert "Bad Request" in (outcome.error or "")
        await client.aclose()

    async def test_an_accepted_message_with_no_identifier_is_still_delivered(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="")

        client = mock_transport_client(handler, config=sending_settings())

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is True
        assert outcome.message_id is None
        await client.aclose()


# ----------------------------------------------------------------------
# Mailjet
# ----------------------------------------------------------------------
class TestMailjetAvailability:
    """When the Mailjet client believes it can send at all."""

    def test_it_is_unavailable_without_a_key(self) -> None:
        assert MailjetClient(mailjet_settings(MAILJET_API_KEY=None)).is_available is False

    def test_it_is_unavailable_without_a_secret(self) -> None:
        # Both halves or neither: the API authenticates with the pair, so one
        # on its own is the same as none.
        assert MailjetClient(mailjet_settings(MAILJET_SECRET_KEY=None)).is_available is False

    def test_a_blank_credential_does_not_count_as_configured(self) -> None:
        assert MailjetClient(mailjet_settings(MAILJET_API_KEY="   ")).is_available is False

    def test_it_is_unavailable_when_email_is_switched_off(self) -> None:
        assert MailjetClient(mailjet_settings(EMAIL_ENABLED=False)).is_available is False

    def test_it_is_available_when_configured(self) -> None:
        assert MailjetClient(mailjet_settings()).is_available is True

    def test_the_from_header_carries_a_display_name(self) -> None:
        assert MailjetClient(mailjet_settings()).sender == "Queryly <hello@queryly.test>"

    def test_the_from_header_is_bare_without_one(self) -> None:
        client = MailjetClient(mailjet_settings(MAILJET_FROM_NAME="  "))

        assert client.sender == "hello@queryly.test"


class TestMailjetDelivery:
    """What Mailjet's answers are turned into."""

    async def test_a_disabled_transport_reports_why_without_calling_out(self) -> None:
        client = MailjetClient(mailjet_settings(EMAIL_ENABLED=False))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert outcome.retryable is False
        assert "disabled" in (outcome.error or "")

    async def test_an_accepted_message_returns_its_identifier(self) -> None:
        client, vendor = mailjet_client(accepted("11f0-abcd"))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is True
        assert outcome.message_id == "11f0-abcd"
        assert outcome.attempts == 1
        assert len(vendor.calls) == 1

    async def test_the_payload_is_the_v3_1_shape(self) -> None:
        client, vendor = mailjet_client(accepted())

        await client.send(
            to="user@queryly.test",
            subject="Verify your Queryly account",
            html="<p>Code</p>",
            text="Code",
            reply_to="support@queryly.test",
            tags={"email_type": "verification_otp"},
        )

        message = vendor.calls[0]["Messages"][0]
        assert message["From"] == {"Email": "hello@queryly.test", "Name": "Queryly"}
        assert message["To"] == [{"Email": "user@queryly.test"}]
        assert message["Subject"] == "Verify your Queryly account"
        assert message["HTMLPart"] == "<p>Code</p>"
        assert message["TextPart"] == "Code"
        assert message["ReplyTo"] == {"Email": "support@queryly.test"}
        assert message["CustomCampaign"] == "email_type:verification_otp"

    async def test_a_message_with_no_text_part_omits_it(self) -> None:
        client, vendor = mailjet_client(accepted())

        await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert "TextPart" not in vendor.calls[0]["Messages"][0]

    async def test_a_rejected_message_inside_a_200_is_not_a_delivery(self) -> None:
        # The one that matters. Mailjet answers 200 with a per-message status,
        # so reading only the status code would record a message that was
        # refused as one that was sent.
        client, vendor = mailjet_client(
            FakeResponse(
                200,
                {
                    "Messages": [
                        {
                            "Status": "error",
                            "Errors": [
                                {
                                    "ErrorCode": "mj-0013",
                                    "ErrorMessage": '"user@queryly.test" is an invalid address.',
                                }
                            ],
                        }
                    ]
                },
            )
        )

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert outcome.message_id is None
        # Settled, not transient: retrying would only learn the same thing.
        assert outcome.retryable is False
        assert len(vendor.calls) == 1
        assert "invalid address" in (outcome.error or "")

    async def test_an_unvalidated_sender_is_explained(self) -> None:
        client, _ = mailjet_client(
            FakeResponse(
                200,
                {
                    "Messages": [
                        {
                            "Status": "error",
                            "Errors": [
                                {
                                    "ErrorCode": "mj-0013",
                                    "ErrorMessage": "From email address is not authorised.",
                                }
                            ],
                        }
                    ]
                },
            )
        )

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        # The failure every new account hits, named rather than left as a
        # bare provider string.
        assert "validated in the account" in (outcome.error or "")
        assert "hello@queryly.test" in (outcome.error or "")

    async def test_a_bad_credential_is_not_retried(self) -> None:
        client, vendor = mailjet_client(FakeResponse(401, {"ErrorMessage": "Unauthorized"}))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert outcome.retryable is False
        assert len(vendor.calls) == 1

    async def test_a_server_error_is_retried_to_the_limit(self) -> None:
        client, vendor = mailjet_client(FakeResponse(503, {"ErrorMessage": "Service unavailable"}))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert outcome.retryable is True
        assert len(vendor.calls) == 3
        assert outcome.attempts == 3

    async def test_a_transient_failure_that_clears_is_delivered(self) -> None:
        client, vendor = mailjet_client(
            FakeResponse(500, {"ErrorMessage": "Boom"}), accepted("recovered")
        )

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is True
        assert outcome.message_id == "recovered"
        assert outcome.attempts == 2
        assert len(vendor.calls) == 2

    async def test_an_unreachable_provider_is_retried_and_reported(self) -> None:
        client, vendor = mailjet_client(TimeoutError("timed out"))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is False
        assert outcome.retryable is True
        assert len(vendor.calls) == 3
        assert "could not be reached" in (outcome.error or "")

    async def test_a_failure_never_carries_the_credential(self) -> None:
        # Everything a caller may see or store: the log row keeps `error`, and
        # a support request quotes it.
        client, _ = mailjet_client(FakeResponse(401, {"ErrorMessage": "Unauthorized"}))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert MAILJET_KEY not in (outcome.error or "")
        assert MAILJET_SECRET not in (outcome.error or "")

    async def test_an_unparseable_body_on_a_200_is_still_a_delivery(self) -> None:
        # HTTP said yes and there is no per-message refusal to read. Recording
        # that as a failure would put a message that did go out in the failure
        # rate.
        client, _ = mailjet_client(FakeResponse(200, None))

        outcome = await client.send(to="user@queryly.test", subject="Hi", html="<p>Hi</p>")

        assert outcome.delivered is True
        assert outcome.message_id is None


class TestTransportSelection:
    """Which provider a deployment ends up sending through."""

    def test_mailjet_credentials_select_mailjet(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("app.services.email_transport._transport", None)

        transport = get_email_transport(mailjet_settings())

        assert isinstance(transport, MailjetClient)

    def test_resend_is_used_when_mailjet_is_not_configured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("app.services.email_transport._transport", None)

        transport = get_email_transport(sending_settings())

        assert isinstance(transport, ResendClient)

    def test_the_provider_is_derived_rather_than_declared(self) -> None:
        assert mailjet_settings().email_provider == "mailjet"
        assert sending_settings().email_provider == "resend"
        # Half a credential is not a credential.
        assert mailjet_settings(MAILJET_SECRET_KEY=None).email_provider == "resend"

    async def test_the_log_records_which_provider_carried_the_message(self) -> None:
        logs = FakeLogRepository()
        service = EmailService(
            logs,  # type: ignore[arg-type]
            client=RecordingClient(),  # type: ignore[arg-type]
            config=mailjet_settings(),
        )

        await service.send_verification_otp(Recipient(email="user@queryly.test"), code="048213")

        assert logs.entries[0].provider == "mailjet"


# ----------------------------------------------------------------------
# The dispatcher
# ----------------------------------------------------------------------
class TestDispatcherTable:
    """Every message has a sender, and every sender exists."""

    def test_every_kind_of_message_can_be_dispatched(self) -> None:
        assert set(_SENDERS) == set(EmailType)

    @pytest.mark.parametrize("email_type", list(EmailType), ids=lambda kind: kind.value)
    def test_each_sender_is_a_method_on_the_service(self, email_type: EmailType) -> None:
        assert callable(getattr(EmailService, _SENDERS[email_type]))

    def test_every_kind_has_a_subject_and_a_template(self) -> None:
        assert set(SUBJECTS) == set(EmailType)
        assert set(TEMPLATES) == set(EmailType)


class TestIdempotentDispatch:
    """A message named against a record is raised about it once."""

    @staticmethod
    def install(monkeypatch: pytest.MonkeyPatch, *, already_sent: bool) -> list[str]:
        """Point the dispatcher at doubles and return what got sent.

        Returns:
            A list the sender appends to, so a test can assert on emptiness.
        """
        sent: list[str] = []

        class FakeLogs:
            def __init__(self, session: Any) -> None:
                self.session = session

            async def exists_for_record(self, *, email_type: Any, key: str, value: str) -> bool:
                return already_sent

        class FakeService:
            def __init__(self, logs: Any) -> None:
                self.logs = logs

            async def send_support_ticket_confirmation(self, recipient: Any, **fields: Any) -> None:
                sent.append(fields["ticket_number"])

        class FakeManager:
            def session(self) -> Any:
                class Ctx:
                    async def __aenter__(self) -> object:
                        return object()

                    async def __aexit__(self, *_: Any) -> bool:
                        return False

                return Ctx()

        monkeypatch.setattr("app.services.email_dispatcher.EmailLogRepository", FakeLogs)
        monkeypatch.setattr("app.services.email_dispatcher.EmailService", FakeService)
        monkeypatch.setattr("app.services.email_dispatcher.db_manager", FakeManager())
        return sent

    async def test_a_second_copy_is_dropped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent = self.install(monkeypatch, already_sent=True)

        await deliver(
            EmailType.SUPPORT_TICKET,
            Recipient(email="user@queryly.test"),
            dedupe_on=("ticket_id", "the-ticket"),
            **SAMPLES[EmailType.SUPPORT_TICKET],
        )

        assert sent == []

    async def test_the_first_copy_goes_out(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent = self.install(monkeypatch, already_sent=False)

        await deliver(
            EmailType.SUPPORT_TICKET,
            Recipient(email="user@queryly.test"),
            dedupe_on=("ticket_id", "the-ticket"),
            **SAMPLES[EmailType.SUPPORT_TICKET],
        )

        assert sent == ["TKT-00042"]

    async def test_without_a_key_nothing_is_checked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Most messages are not about a record and must not be suppressed by a
        # question nobody asked.
        sent = self.install(monkeypatch, already_sent=True)

        await deliver(
            EmailType.SUPPORT_TICKET,
            Recipient(email="user@queryly.test"),
            **SAMPLES[EmailType.SUPPORT_TICKET],
        )

        assert sent == ["TKT-00042"]


class TestQueueing:
    """Handing a message to a background queue."""

    def test_queueing_without_a_queue_does_nothing(self) -> None:
        # So a scheduled job or a test can call a service that sends email
        # without there being a request behind it.
        queue(None, EmailType.PASSWORD_RESET, Recipient(email="user@queryly.test"))

    def test_a_queued_message_is_added_as_a_task(self) -> None:
        tasks: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

        class Tasks:
            def add_task(self, func: Any, /, *args: Any, **kwargs: Any) -> None:
                tasks.append((func, args, kwargs))

        recipient = Recipient(email="user@queryly.test")
        queue(Tasks(), EmailType.PASSWORD_RESET, recipient, token="reset-token")

        assert len(tasks) == 1
        _, args, kwargs = tasks[0]
        assert args == (EmailType.PASSWORD_RESET, recipient)
        assert kwargs == {"token": "reset-token", "dedupe_on": None}

    def test_a_dedupe_key_is_carried_through_to_the_task(self) -> None:
        tasks: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

        class Tasks:
            def add_task(self, func: Any, /, *args: Any, **kwargs: Any) -> None:
                tasks.append((func, args, kwargs))

        ticket_id = str(uuid.uuid4())
        queue(
            Tasks(),
            EmailType.SUPPORT_TICKET,
            Recipient(email="user@queryly.test"),
            dedupe_on=("ticket_id", ticket_id),
            **SAMPLES[EmailType.SUPPORT_TICKET],
        )

        _, _, kwargs = tasks[0]
        assert kwargs["dedupe_on"] == ("ticket_id", ticket_id)


# ----------------------------------------------------------------------
# Campaigns and helpers
# ----------------------------------------------------------------------
class TestCampaignResult:
    """What a re-engagement run reports."""

    def test_skips_are_counted_by_reason(self) -> None:
        result = CampaignResult(campaign="come_back")

        result.skip("cooldown")
        result.skip("cooldown")
        result.skip("opted_out")

        assert result.skipped == {"cooldown": 2, "opted_out": 1}

    def test_the_report_names_the_campaign(self) -> None:
        result = CampaignResult(campaign="miss_you", considered=5, sent=2)
        result.skip("nothing_to_show")

        assert result.as_dict() == {
            "campaign": "miss_you",
            "considered": 5,
            "sent": 2,
            "skipped": {"nothing_to_show": 1},
        }


class TestFormattingHelpers:
    """The two things a template is not allowed to work out for itself."""

    def test_a_coordinate_pair_becomes_a_map_link(self) -> None:
        link = map_link(31.5204, 74.3587)

        assert link is not None
        assert "openstreetmap.org" in link
        assert "31.5204" in link

    @pytest.mark.parametrize(("lat", "lon"), [(None, 74.3587), (31.5204, None), (None, None)])
    def test_a_missing_coordinate_yields_no_link(
        self, lat: float | None, lon: float | None
    ) -> None:
        assert map_link(lat, lon) is None

    def test_an_instant_is_formatted_for_a_reader(self) -> None:
        from datetime import UTC, datetime

        formatted = format_datetime(datetime(2026, 8, 6, 10, 30, tzinfo=UTC), timezone_name="UTC")

        assert formatted.startswith("6 August 2026 at 10:30")

    def test_an_unknown_timezone_falls_back_rather_than_raising(self) -> None:
        from datetime import UTC, datetime

        formatted = format_datetime(
            datetime(2026, 8, 6, 10, 30, tzinfo=UTC), timezone_name="Mars/Olympus"
        )

        assert "6 August 2026" in formatted
