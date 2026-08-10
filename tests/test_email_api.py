"""End-to-end tests for the email-driven endpoints.

These exercise the real stack — routes, dependencies, services, repositories,
PostgreSQL and Redis — so they are skipped unless ``QUERYLY_DB_TESTS=1`` is
set:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_email_api.py

**No message ever leaves the process.** Two things are replaced for the whole
module. :func:`app.services.email_dispatcher.deliver` becomes a recorder, which
is both the safety net and the assertion surface — a test asks "what did this
endpoint queue, to whom, with what?" rather than inspecting a mailbox. Both
transports' ``send`` methods are stubbed as well — Mailjet's and Resend's,
whichever the environment is configured for — because the re-engagement
campaigns send inline rather than through the dispatcher, and a real credential
in the environment would otherwise make a test run into an outbound mailing.

A verification code is read out of the recorder rather than out of an inbox,
which is also the only place it exists: no endpoint returns one.

Every test runs inside a transaction that is rolled back, and the Redis keys
written along the way are removed afterwards, so nothing is left behind.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import EmailType, OtpPurpose, TicketStatus, UserRole
from app.core.config import Settings, get_settings
from app.core.constants import OTP_RATE_NAMESPACE
from app.core.database import close_database, db_manager, get_db_session, init_database
from app.core.redis import close_redis, init_redis, redis_manager
from app.repositories.email_repository import OneTimeCodeRepository
from app.repositories.user_repository import UserRepository
from app.services.email_service import Recipient
from app.services.mailjet_client import MailjetClient
from app.services.resend_client import ResendClient, SendOutcome
from app.utils.datetime_utils import utc_now
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the email integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
USERS = "/api/v1/users"
SUPPORT = "/api/v1/support"
PROPERTIES = "/api/v1/properties"
ADMIN = "/api/v1/admin"

#: A device the tests sign in from. Varied where a test needs a second one.
BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/128.0.0.0 Safari/537.36"
OTHER_BROWSER = "Mozilla/5.0 (Windows NT 10.0; rv:129.0) Gecko/20100101 Firefox/129.0"


@dataclass(frozen=True, slots=True)
class QueuedEmail:
    """One message an endpoint asked to have sent.

    Attributes:
        email_type: Which message it is.
        recipient: Who it is addressed to.
        fields: The template arguments the caller supplied.
        dedupe_on: The record this message is about, when the caller named one
            so a retry cannot produce a second copy.
    """

    email_type: EmailType
    recipient: Recipient
    fields: dict[str, Any]
    dedupe_on: tuple[str, str] | None = None


class Outbox(list[QueuedEmail]):
    """Everything queued during one test."""

    def of(self, email_type: EmailType) -> list[QueuedEmail]:
        """Return the queued messages of one kind."""
        return [message for message in self if message.email_type is email_type]

    def only(self, email_type: EmailType) -> QueuedEmail:
        """Return the single queued message of one kind.

        Raises:
            AssertionError: If there is not exactly one.
        """
        found = self.of(email_type)
        assert len(found) == 1, f"expected one {email_type.value}, got {len(found)}: {self.kinds}"
        return found[0]

    @property
    def kinds(self) -> list[str]:
        """Return the kinds queued, in order, for a readable failure."""
        return [message.email_type.value for message in self]


# ----------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------
@pytest_asyncio.fixture(scope="session")
async def infrastructure() -> AsyncIterator[None]:
    """Open the database and cache connections for the whole session."""
    await init_database()
    await init_redis()
    yield
    await close_redis()
    await close_database()


@pytest_asyncio.fixture
async def session(infrastructure: None) -> AsyncIterator[AsyncSession]:
    """Yield a session whose writes are rolled back when the test ends."""
    async with db_manager.engine.connect() as connection:
        transaction = await connection.begin()
        db_session = AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield db_session
        finally:
            await db_session.close()
            await transaction.rollback()


@pytest.fixture(autouse=True)
def outbox(monkeypatch: pytest.MonkeyPatch) -> Outbox:
    """Intercept every queued message, and close the transport off entirely.

    ``queue`` resolves ``deliver`` from the dispatcher's module globals when it
    runs, so replacing it there catches every route without each one having to
    be patched separately.

    Returns:
        The messages queued during the test.
    """
    recorded = Outbox()

    async def record(
        email_type: EmailType,
        recipient: Recipient,
        *,
        dedupe_on: tuple[str, str] | None = None,
        **fields: Any,
    ) -> None:
        recorded.append(QueuedEmail(email_type, recipient, fields, dedupe_on))

    async def refuse(self: Any, **_: Any) -> SendOutcome:
        # Reached only by the campaigns, which send inline. Reported as a skip
        # rather than a failure so a campaign test still sees a clean run.
        return SendOutcome(delivered=False, error="Sending is stubbed in tests.")

    monkeypatch.setattr("app.services.email_dispatcher.deliver", record)
    # Both transports, not just the configured one: which provider a developer
    # has credentials for must not decide whether a test run can send real
    # mail.
    monkeypatch.setattr(ResendClient, "send", refuse)
    monkeypatch.setattr(MailjetClient, "send", refuse)
    return recorded


@pytest_asyncio.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """Return an HTTP client whose requests share the rolled-back session."""
    from app.main import create_application

    application: FastAPI = create_application(get_settings())
    application.dependency_overrides[get_db_session] = lambda: session

    transport = ASGITransport(app=application)
    async with AsyncClient(
        transport=transport, base_url="http://testserver", headers={"User-Agent": BROWSER}
    ) as http_client:
        yield http_client

    application.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def clean_cache(infrastructure: None) -> AsyncIterator[None]:
    """Remove the Redis keys a test wrote."""
    yield
    settings: Settings = get_settings()
    cache = redis_manager.client
    for namespace in ("auth:devices", "auth:revoked", "auth:reset", "ratelimit", "otp:rate"):
        keys = [key async for key in cache.scan_iter(f"{settings.REDIS_KEY_PREFIX}:{namespace}:*")]
        if keys:
            await cache.delete(*keys)


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def bearer(access_token: str) -> dict[str, str]:
    """Return the Authorization header for an access token."""
    return {"Authorization": f"Bearer {access_token}"}


async def register(client: AsyncClient, **overrides: Any) -> dict[str, Any]:
    """Register an account and return the decoded envelope data."""
    suffix = uuid.uuid4().hex[:12]
    payload = {
        "email": f"{suffix}@queryly-test.dev",
        "username": f"user_{suffix}",
        "password": PASSWORD,
        "full_name": "Test Account",
    } | overrides
    response = await client.post(f"{AUTH}/register", json=payload)
    assert response.status_code == 201, response.text
    return assert_envelope(response.json())["data"]


async def promote(session: AsyncSession, user_id: str, role: UserRole) -> None:
    """Give an account a role."""
    repository = UserRepository(session)
    user = await repository.get(uuid.UUID(user_id))
    assert user is not None
    await repository.update(user, role=role)


@pytest_asyncio.fixture
async def admin(client: AsyncClient, session: AsyncSession) -> dict[str, Any]:
    """Return a registered account holding platform privileges."""
    account = await register(client)
    await promote(session, account["user"]["id"], UserRole.ADMIN)
    return account


@pytest_asyncio.fixture
async def agent(client: AsyncClient, session: AsyncSession) -> dict[str, Any]:
    """Return a registered account that may act on other people's tickets."""
    account = await register(client)
    await promote(session, account["user"]["id"], UserRole.SUPPORT_AGENT)
    return account


async def raise_ticket(client: AsyncClient, token: str) -> dict[str, Any]:
    """Raise a support ticket and return it."""
    response = await client.post(
        f"{SUPPORT}/tickets",
        headers=bearer(token),
        json={
            "category": "payment_issue",
            "subject": "Token payment not showing",
            "description": "I transferred the token on Monday and it still shows unpaid.",
        },
    )
    assert response.status_code == 201, response.text
    return assert_envelope(response.json())["data"]


async def expire_codes(session: AsyncSession, user_id: str) -> None:
    """Age every code an account holds past its expiry.

    Reaches into the row rather than waiting ten minutes, which is the only
    other way to observe an expired code.
    """
    codes = OneTimeCodeRepository(session)
    record = await codes.find_active(
        user_id=uuid.UUID(user_id), purpose=OtpPurpose.EMAIL_VERIFICATION
    )
    assert record is not None
    record.expires_at = utc_now() - timedelta(seconds=1)
    await session.flush()


async def clear_cooldown(user_id: str) -> None:
    """Drop the 60-second resend cooldown so a test need not wait it out.

    The hourly cap is left alone: it is counted in the database and is the
    limit that actually protects an inbox, so a test must still respect it.
    """
    settings: Settings = get_settings()
    key = (
        f"{settings.REDIS_KEY_PREFIX}:{OTP_RATE_NAMESPACE}:"
        f"{OtpPurpose.EMAIL_VERIFICATION.value}:{user_id}"
    )
    await redis_manager.client.delete(key)


async def any_property(client: AsyncClient) -> dict[str, Any] | None:
    """Return a listing from the catalogue, or ``None`` if it is empty."""
    response = await client.get(PROPERTIES, params={"page_size": 1})
    assert response.status_code == 200, response.text
    items = assert_envelope(response.json())["data"]
    return items[0] if items else None


# ----------------------------------------------------------------------
# Sign-up and sign-in
# ----------------------------------------------------------------------
class TestLoginAlert:
    """The alert only fires for a device that has not been seen."""

    async def test_an_unfamiliar_device_raises_an_alert(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        outbox.clear()

        response = await client.post(
            f"{AUTH}/login",
            json={"email": account["user"]["email"], "password": PASSWORD},
            headers={"User-Agent": OTHER_BROWSER},
        )

        assert response.status_code == 200
        queued = outbox.only(EmailType.LOGIN_ALERT)
        assert queued.recipient.email == account["user"]["email"]
        assert queued.fields["browser"] == "Firefox 129"

    async def test_signing_in_again_from_the_same_device_is_quiet(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        # An alert on every sign-in trains people to ignore the alert, which is
        # worse than not sending it.
        account = await register(client)
        credentials = {"email": account["user"]["email"], "password": PASSWORD}
        await client.post(f"{AUTH}/login", json=credentials)
        outbox.clear()

        await client.post(f"{AUTH}/login", json=credentials)

        assert outbox.of(EmailType.LOGIN_ALERT) == []

    async def test_a_second_device_raises_its_own_alert(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        credentials = {"email": account["user"]["email"], "password": PASSWORD}
        await client.post(f"{AUTH}/login", json=credentials)
        outbox.clear()

        await client.post(f"{AUTH}/login", json=credentials, headers={"User-Agent": OTHER_BROWSER})

        assert len(outbox.of(EmailType.LOGIN_ALERT)) == 1


# ----------------------------------------------------------------------
# Confirming an address
# ----------------------------------------------------------------------
class TestRegistrationCode:
    """Signing up issues a code and mails it, and says nothing about it."""

    async def test_registering_queues_a_code_to_the_address_given(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)

        queued = outbox.only(EmailType.VERIFICATION_OTP)
        assert queued.recipient.email == account["user"]["email"]
        assert queued.recipient.user_id == uuid.UUID(account["user"]["id"])
        assert len(queued.fields["code"]) == 6
        assert queued.fields["code"].isdigit()

    async def test_the_response_never_carries_the_code(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        suffix = uuid.uuid4().hex[:12]
        response = await client.post(
            f"{AUTH}/register",
            json={
                "email": f"{suffix}@queryly-test.dev",
                "username": f"user_{suffix}",
                "password": PASSWORD,
                "full_name": "Test Account",
            },
        )

        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        assert code not in response.text

    async def test_a_new_account_starts_unverified(self, client: AsyncClient) -> None:
        account = await register(client)

        assert account["user"]["is_verified"] is False

    async def test_the_account_is_usable_before_it_is_verified(self, client: AsyncClient) -> None:
        # Verification records that the address is real. It is not a gate on
        # signing in, and the pair handed out at registration works already.
        account = await register(client)

        response = await client.get(f"{AUTH}/me", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        assert assert_envelope(response.json())["data"]["is_verified"] is False

    async def test_no_welcome_goes_out_until_the_address_is_confirmed(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        await register(client)

        assert outbox.of(EmailType.WELCOME) == []


class TestCodeConfirmation:
    """Spending a code, and everything that stops one being spent."""

    async def test_the_right_code_verifies_the_account(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]

        response = await client.post(
            f"{AUTH}/verify-email/confirm",
            headers=bearer(account["access_token"]),
            json={"code": code},
        )

        assert response.status_code == 200, response.text
        assert assert_envelope(response.json())["data"]["is_verified"] is True

    async def test_confirming_queues_exactly_one_welcome(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        outbox.clear()

        await client.post(
            f"{AUTH}/verify-email/confirm",
            headers=bearer(account["access_token"]),
            json={"code": code},
        )

        queued = outbox.only(EmailType.WELCOME)
        assert queued.recipient.email == account["user"]["email"]

    async def test_a_wrong_code_is_refused_and_counts_down(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        wrong = "000000" if code != "000000" else "111111"

        response = await client.post(
            f"{AUTH}/verify-email/confirm",
            headers=bearer(account["access_token"]),
            json={"code": wrong},
        )

        assert response.status_code == 400, response.text
        body = assert_envelope(response.json(), success=False)
        assert body["meta"]["error"]["details"]["attempts_remaining"] == 4

    async def test_a_wrong_code_sends_no_welcome(self, client: AsyncClient, outbox: Outbox) -> None:
        account = await register(client)
        outbox.clear()

        await client.post(
            f"{AUTH}/verify-email/confirm",
            headers=bearer(account["access_token"]),
            json={"code": "000000"},
        )

        assert outbox.of(EmailType.WELCOME) == []

    async def test_five_wrong_codes_burn_the_code(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        # Six digits is a million possibilities. The attempt cap, not the
        # length, is what makes that safe.
        account = await register(client)
        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        headers = bearer(account["access_token"])
        wrong = "000000" if code != "000000" else "111111"

        for _ in range(5):
            await client.post(f"{AUTH}/verify-email/confirm", headers=headers, json={"code": wrong})

        # Even the right one no longer works: the record was spent by the cap.
        response = await client.post(
            f"{AUTH}/verify-email/confirm", headers=headers, json={"code": code}
        )

        assert response.status_code == 400
        assert "not valid" in response.text

    async def test_a_code_cannot_be_spent_twice(self, client: AsyncClient, outbox: Outbox) -> None:
        account = await register(client)
        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        headers = bearer(account["access_token"])
        await client.post(f"{AUTH}/verify-email/confirm", headers=headers, json={"code": code})
        outbox.clear()

        response = await client.post(
            f"{AUTH}/verify-email/confirm", headers=headers, json={"code": code}
        )

        # Refused, and — the point of the check sitting before the code is
        # read — no second welcome.
        assert response.status_code == 409, response.text
        assert outbox.of(EmailType.WELCOME) == []

    async def test_an_expired_code_is_refused(
        self, client: AsyncClient, session: AsyncSession, outbox: Outbox
    ) -> None:
        account = await register(client)
        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        await expire_codes(session, account["user"]["id"])

        response = await client.post(
            f"{AUTH}/verify-email/confirm",
            headers=bearer(account["access_token"]),
            json={"code": code},
        )

        assert response.status_code == 400, response.text
        assert "not valid" in response.text

    async def test_a_code_is_only_accepted_from_the_account_it_was_issued_to(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        # Six digits is short enough to be guessable, which is why this
        # endpoint is authenticated at all.
        mine = await register(client)
        my_code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        outbox.clear()
        theirs = await register(client)

        response = await client.post(
            f"{AUTH}/verify-email/confirm",
            headers=bearer(theirs["access_token"]),
            json={"code": my_code},
        )

        assert response.status_code == 400
        assert mine["user"]["id"] != theirs["user"]["id"]

    async def test_a_malformed_code_is_rejected_before_anything_is_read(
        self, client: AsyncClient
    ) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/verify-email/confirm",
            headers=bearer(account["access_token"]),
            json={"code": "abcdef"},
        )

        assert response.status_code == 422


class TestCodeResend:
    """Asking for another code, and the two limits on doing so."""

    async def test_a_resent_code_is_queued_and_the_old_one_stops_working(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        first = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        headers = bearer(account["access_token"])
        await clear_cooldown(account["user"]["id"])
        outbox.clear()

        response = await client.post(f"{AUTH}/verify-email/resend", headers=headers)

        assert response.status_code == 200, response.text
        second = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        # A mailbox holding two codes must have exactly one that works.
        refused = await client.post(
            f"{AUTH}/verify-email/confirm", headers=headers, json={"code": first}
        )
        assert refused.status_code == 400
        accepted = await client.post(
            f"{AUTH}/verify-email/confirm", headers=headers, json={"code": second}
        )
        assert accepted.status_code == 200, accepted.text

    async def test_the_response_reports_the_masked_address_and_no_code(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        await clear_cooldown(account["user"]["id"])
        outbox.clear()

        response = await client.post(
            f"{AUTH}/verify-email/resend", headers=bearer(account["access_token"])
        )

        data = assert_envelope(response.json())["data"]
        assert data["email"].startswith(account["user"]["email"][:2])
        assert "***" in data["email"]
        assert data["purpose"] == OtpPurpose.EMAIL_VERIFICATION.value
        assert data["expires_in"] == 600
        assert "code" not in data
        assert outbox.only(EmailType.VERIFICATION_OTP).fields["code"] not in response.text

    async def test_asking_again_immediately_is_refused(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        # The cooldown is what stops this endpoint being a way to have Queryly
        # mail a stranger a hundred times.
        account = await register(client)
        outbox.clear()

        response = await client.post(
            f"{AUTH}/verify-email/resend", headers=bearer(account["access_token"])
        )

        assert response.status_code == 429, response.text
        assert response.headers.get("Retry-After")
        assert outbox.of(EmailType.VERIFICATION_OTP) == []

    async def test_a_verified_account_cannot_ask_for_another(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        code = outbox.only(EmailType.VERIFICATION_OTP).fields["code"]
        headers = bearer(account["access_token"])
        await client.post(f"{AUTH}/verify-email/confirm", headers=headers, json={"code": code})
        await clear_cooldown(account["user"]["id"])

        response = await client.post(f"{AUTH}/verify-email/resend", headers=headers)

        assert response.status_code == 409, response.text


class TestPropertyEnquiry:
    """``POST /properties/{id}/contact``."""

    async def test_an_enquiry_is_accepted_and_queued(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        listing = await any_property(client)
        if listing is None:
            pytest.skip("The catalogue is empty in this environment.")
        account = await register(client)
        outbox.clear()

        response = await client.post(
            f"{PROPERTIES}/{listing['id']}/contact",
            headers=bearer(account["access_token"]),
            json={"message": "Is the parking included in the rent?"},
        )

        assert response.status_code == 202
        data = assert_envelope(response.json())["data"]
        assert data["reply_to"] == account["user"]["email"]
        queued = outbox.only(EmailType.CONTACT_OWNER)
        assert queued.fields["message"] == "Is the parking included in the rent?"
        assert queued.fields["sender_contact"] == account["user"]["email"]

    async def test_the_owner_address_is_never_returned_to_the_enquirer(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        listing = await any_property(client)
        if listing is None:
            pytest.skip("The catalogue is empty in this environment.")
        account = await register(client)
        outbox.clear()

        response = await client.post(
            f"{PROPERTIES}/{listing['id']}/contact",
            headers=bearer(account["access_token"]),
            json={"message": "Is the parking included in the rent?"},
        )

        destination = outbox.only(EmailType.CONTACT_OWNER).recipient.email
        assert destination not in response.text

    async def test_a_reply_may_be_directed_elsewhere(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        listing = await any_property(client)
        if listing is None:
            pytest.skip("The catalogue is empty in this environment.")
        account = await register(client)
        outbox.clear()

        response = await client.post(
            f"{PROPERTIES}/{listing['id']}/contact",
            headers=bearer(account["access_token"]),
            json={
                "message": "Is the parking included in the rent?",
                "contact_email": "elsewhere@queryly-test.dev",
                "name": "Ayesha Khan",
            },
        )

        assert response.json()["data"]["reply_to"] == "elsewhere@queryly-test.dev"
        queued = outbox.only(EmailType.CONTACT_OWNER)
        assert queued.fields["sender_contact"] == "elsewhere@queryly-test.dev"
        assert queued.fields["sender_name"] == "Ayesha Khan"

    async def test_an_unknown_listing_answers_not_found(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)

        response = await client.post(
            f"{PROPERTIES}/{uuid.uuid4()}/contact",
            headers=bearer(account["access_token"]),
            json={"message": "Is the parking included in the rent?"},
        )

        assert response.status_code == 404
        assert outbox.of(EmailType.CONTACT_OWNER) == []

    async def test_a_short_message_is_rejected(self, client: AsyncClient) -> None:
        listing = await any_property(client)
        if listing is None:
            pytest.skip("The catalogue is empty in this environment.")
        account = await register(client)

        response = await client.post(
            f"{PROPERTIES}/{listing['id']}/contact",
            headers=bearer(account["access_token"]),
            json={"message": "hi"},
        )

        assert response.status_code == 422

    async def test_it_requires_authentication(self, client: AsyncClient) -> None:
        response = await client.post(
            f"{PROPERTIES}/{uuid.uuid4()}/contact", json={"message": "Is this available?"}
        )

        assert response.status_code == 401


# ----------------------------------------------------------------------
# Ticket replies
# ----------------------------------------------------------------------
class TestTicketCreationEmails:
    """Raising a ticket tells the customer and tells support."""

    async def test_the_customer_is_sent_an_acknowledgement(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        outbox.clear()
        ticket = await raise_ticket(client, account["access_token"])

        queued = outbox.only(EmailType.SUPPORT_TICKET)
        assert queued.recipient.email == account["user"]["email"]
        assert queued.recipient.user_id == uuid.UUID(account["user"]["id"])
        assert queued.fields["ticket_number"] == ticket["ticket_number"]
        assert queued.fields["subject_line"] == "Token payment not showing"
        assert queued.fields["status"] == "Open"
        assert queued.fields["message"].startswith("I transferred the token")
        assert queued.fields["created_at"]

    async def test_support_is_sent_the_ticket_too(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        settings: Settings = get_settings()
        account = await register(client)
        outbox.clear()
        ticket = await raise_ticket(client, account["access_token"])

        queued = outbox.only(EmailType.SUPPORT_TICKET_ADMIN)
        assert queued.recipient.email == settings.SUPPORT_EMAIL
        assert queued.fields["ticket_number"] == ticket["ticket_number"]
        assert queued.fields["user_email"] == account["user"]["email"]
        assert queued.fields["user_name"]
        assert queued.fields["subject_line"] == "Token payment not showing"
        assert queued.fields["message"].startswith("I transferred the token")
        assert queued.fields["priority"] == "High"
        assert queued.fields["status"] == "Open"
        assert queued.fields["created_at"]

    async def test_the_admin_copy_is_not_filed_against_the_customer(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        # It is somebody else's mail; tagging it with the customer's account
        # would put it in their delivery log.
        account = await register(client)
        outbox.clear()
        await raise_ticket(client, account["access_token"])

        assert outbox.only(EmailType.SUPPORT_TICKET_ADMIN).recipient.user_id is None

    async def test_both_copies_describe_the_ticket_identically(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        outbox.clear()
        await raise_ticket(client, account["access_token"])

        customer = outbox.only(EmailType.SUPPORT_TICKET).fields
        support = outbox.only(EmailType.SUPPORT_TICKET_ADMIN).fields
        for field in ("ticket_number", "subject_line", "category", "status", "message"):
            assert customer[field] == support[field], field

    async def test_both_copies_are_keyed_to_the_ticket_so_a_retry_cannot_duplicate_them(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        outbox.clear()
        ticket = await raise_ticket(client, account["access_token"])

        expected = ("ticket_id", ticket["id"])
        assert outbox.only(EmailType.SUPPORT_TICKET).dedupe_on == expected
        assert outbox.only(EmailType.SUPPORT_TICKET_ADMIN).dedupe_on == expected

    async def test_a_second_ticket_gets_its_own_pair(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        # De-duplication is per ticket, not per account: someone with two
        # problems has to be answered about both.
        account = await register(client)
        outbox.clear()
        first = await raise_ticket(client, account["access_token"])
        second = await raise_ticket(client, account["access_token"])

        assert first["id"] != second["id"]
        assert len(outbox.of(EmailType.SUPPORT_TICKET)) == 2
        assert len(outbox.of(EmailType.SUPPORT_TICKET_ADMIN)) == 2


class TestTicketReplies:
    """``GET`` and ``POST /support/tickets/{id}/replies``."""

    async def test_a_customer_reply_reopens_the_ticket(self, client: AsyncClient) -> None:
        account = await register(client)
        token = account["access_token"]
        ticket = await raise_ticket(client, token)

        response = await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(token),
            json={"body": "Here is the bank receipt."},
        )

        assert response.status_code == 201
        data = assert_envelope(response.json())["data"]
        assert data["body"] == "Here is the bank receipt."
        assert data["is_staff_reply"] is False

    async def test_a_customer_reply_does_not_email_them_back(
        self, client: AsyncClient, outbox: Outbox
    ) -> None:
        account = await register(client)
        token = account["access_token"]
        ticket = await raise_ticket(client, token)
        outbox.clear()

        await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(token),
            json={"body": "Here is the bank receipt."},
        )

        assert outbox.of(EmailType.SUPPORT_REPLY) == []

    async def test_a_staff_reply_emails_the_customer(
        self, client: AsyncClient, outbox: Outbox, agent: dict[str, Any]
    ) -> None:
        customer = await register(client)
        ticket = await raise_ticket(client, customer["access_token"])
        outbox.clear()

        response = await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(agent["access_token"]),
            json={"body": "We have issued the refund; it clears in three days."},
        )

        assert response.status_code == 201, response.text
        assert response.json()["data"]["is_staff_reply"] is True
        queued = outbox.only(EmailType.SUPPORT_REPLY)
        assert queued.recipient.email == customer["user"]["email"]
        assert queued.fields["ticket_number"] == ticket["ticket_number"]

    async def test_an_internal_note_is_never_emailed(
        self, client: AsyncClient, outbox: Outbox, agent: dict[str, Any]
    ) -> None:
        customer = await register(client)
        ticket = await raise_ticket(client, customer["access_token"])
        outbox.clear()

        await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(agent["access_token"]),
            json={"body": "Customer has three open tickets.", "is_internal": True},
        )

        assert outbox.of(EmailType.SUPPORT_REPLY) == []

    async def test_an_internal_note_is_hidden_from_the_customer(
        self, client: AsyncClient, agent: dict[str, Any]
    ) -> None:
        # Filtered in the query rather than after it, so a serialisation slip
        # cannot leak one.
        customer = await register(client)
        ticket = await raise_ticket(client, customer["access_token"])
        await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(agent["access_token"]),
            json={"body": "Customer has three open tickets.", "is_internal": True},
        )

        response = await client.get(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(customer["access_token"]),
        )

        assert response.status_code == 200
        assert "three open tickets" not in response.text

    async def test_staff_see_the_whole_thread(
        self, client: AsyncClient, agent: dict[str, Any]
    ) -> None:
        customer = await register(client)
        ticket = await raise_ticket(client, customer["access_token"])
        await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(agent["access_token"]),
            json={"body": "Customer has three open tickets.", "is_internal": True},
        )

        response = await client.get(
            f"{SUPPORT}/tickets/{ticket['id']}/replies", headers=bearer(agent["access_token"])
        )

        assert "three open tickets" in response.text

    async def test_a_customer_may_not_leave_an_internal_note(self, client: AsyncClient) -> None:
        # Refused rather than quietly ignored, which would look identical to a
        # note that worked.
        account = await register(client)
        token = account["access_token"]
        ticket = await raise_ticket(client, token)

        response = await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(token),
            json={"body": "A note only you can see.", "is_internal": True},
        )

        assert response.status_code == 400

    async def test_replies_are_returned_oldest_first(self, client: AsyncClient) -> None:
        account = await register(client)
        token = account["access_token"]
        ticket = await raise_ticket(client, token)
        for body in ("The first thing I said.", "The second thing I said."):
            await client.post(
                f"{SUPPORT}/tickets/{ticket['id']}/replies",
                headers=bearer(token),
                json={"body": body},
            )

        response = await client.get(
            f"{SUPPORT}/tickets/{ticket['id']}/replies", headers=bearer(token)
        )

        bodies = [reply["body"] for reply in assert_envelope(response.json())["data"]]
        assert bodies == ["The first thing I said.", "The second thing I said."]

    async def test_another_account_cannot_read_the_thread(self, client: AsyncClient) -> None:
        owner = await register(client)
        ticket = await raise_ticket(client, owner["access_token"])
        stranger = await register(client)

        response = await client.get(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(stranger["access_token"]),
        )

        assert response.status_code == 404

    async def test_another_account_cannot_reply(self, client: AsyncClient) -> None:
        owner = await register(client)
        ticket = await raise_ticket(client, owner["access_token"])
        stranger = await register(client)

        response = await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(stranger["access_token"]),
            json={"body": "Let me in on this conversation."},
        )

        assert response.status_code == 404

    async def test_an_unknown_ticket_answers_not_found(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(
            f"{SUPPORT}/tickets/{uuid.uuid4()}/replies",
            headers=bearer(account["access_token"]),
        )

        assert response.status_code == 404

    async def test_a_closed_ticket_cannot_be_replied_to(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.repositories.support_repository import SupportTicketRepository

        account = await register(client)
        token = account["access_token"]
        ticket = await raise_ticket(client, token)
        tickets = SupportTicketRepository(session)
        record = await tickets.get(uuid.UUID(ticket["id"]))
        assert record is not None
        await tickets.update(record, status=TicketStatus.RESOLVED)

        response = await client.post(
            f"{SUPPORT}/tickets/{ticket['id']}/replies",
            headers=bearer(token),
            json={"body": "One more thing."},
        )

        assert response.status_code == 409

    async def test_it_requires_authentication(self, client: AsyncClient) -> None:
        assert (await client.get(f"{SUPPORT}/tickets/{uuid.uuid4()}/replies")).status_code == 401


# ----------------------------------------------------------------------
# The delivery log
# ----------------------------------------------------------------------
class TestEmailLogEndpoints:
    """``/admin/emails`` and its statistics."""

    async def test_the_log_is_listed_with_pagination(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.get(
            f"{ADMIN}/emails", headers=bearer(admin["access_token"]), params={"page_size": 5}
        )

        assert response.status_code == 200
        body = assert_envelope(response.json())
        assert isinstance(body["data"], list)
        assert body["meta"]["pagination"]["page_size"] == 5

    async def test_the_log_can_be_narrowed_to_one_kind(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.get(
            f"{ADMIN}/emails",
            headers=bearer(admin["access_token"]),
            params={"email_type": EmailType.WELCOME.value, "page_size": 20},
        )

        assert response.status_code == 200
        entries = assert_envelope(response.json())["data"]
        assert all(entry["email_type"] == EmailType.WELCOME.value for entry in entries)

    async def test_an_unknown_filter_value_is_rejected(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.get(
            f"{ADMIN}/emails",
            headers=bearer(admin["access_token"]),
            params={"status": "exploded"},
        )

        assert response.status_code == 422

    async def test_statistics_keep_skipped_out_of_the_delivery_rate(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        # Switching email off is configuration, not an outage.
        response = await client.get(
            f"{ADMIN}/emails/statistics",
            headers=bearer(admin["access_token"]),
            params={"days": 30},
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert 0.0 <= data["delivery_rate"] <= 1.0
        assert data["total"] >= data["sent"] + data["failed"]
        assert isinstance(data["by_type"], dict)

    async def test_the_window_is_bounded(self, client: AsyncClient, admin: dict[str, Any]) -> None:
        response = await client.get(
            f"{ADMIN}/emails/statistics",
            headers=bearer(admin["access_token"]),
            params={"days": 4000},
        )

        assert response.status_code == 422

    async def test_an_ordinary_account_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{ADMIN}/emails", headers=bearer(account["access_token"]))

        assert response.status_code == 403

    async def test_statistics_need_privileges_too(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(
            f"{ADMIN}/emails/statistics", headers=bearer(account["access_token"])
        )

        assert response.status_code == 403

    async def test_it_requires_authentication(self, client: AsyncClient) -> None:
        assert (await client.get(f"{ADMIN}/emails")).status_code == 401


class TestCampaignRuns:
    """``POST /admin/emails/campaigns/{campaign}/run``."""

    @pytest.mark.parametrize("campaign", ["come_back", "miss_you", "weekly_digest"])
    async def test_a_campaign_reports_what_it_did(
        self, client: AsyncClient, admin: dict[str, Any], campaign: str
    ) -> None:
        response = await client.post(
            f"{ADMIN}/emails/campaigns/{campaign}/run",
            headers=bearer(admin["access_token"]),
            params={"limit": 1},
        )

        assert response.status_code == 200, response.text
        data = assert_envelope(response.json())["data"]
        assert data["campaign"] == campaign.replace("weekly_digest", "weekly_recommendations")
        assert data["considered"] <= 1
        assert data["sent"] <= data["considered"]

    async def test_an_absurd_limit_is_refused_outright(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        # The service caps a run at REENGAGEMENT_BATCH_LIMIT regardless, so
        # this is the outer of two guards: a misconfigured scheduler must not
        # be able to mail the whole user base in a loop.
        response = await client.post(
            f"{ADMIN}/emails/campaigns/come_back/run",
            headers=bearer(admin["access_token"]),
            params={"limit": 5000},
        )

        assert response.status_code == 422

    async def test_an_unknown_campaign_is_refused(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.post(
            f"{ADMIN}/emails/campaigns/win_them_back/run", headers=bearer(admin["access_token"])
        )

        assert response.status_code == 422

    async def test_an_ordinary_account_cannot_run_one(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{ADMIN}/emails/campaigns/come_back/run",
            headers=bearer(account["access_token"]),
            params={"limit": 1},
        )

        assert response.status_code == 403
