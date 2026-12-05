import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import fakeredis
import pytest

from wanwan.infrastructure.providers.smtp import MailDeliveryError
from wanwan.modules.accounts.email_verification import (
    EmailVerificationService,
    VerificationPolicy,
    VerificationRateLimited,
    VerificationTarget,
    VerificationUnavailable,
)
from wanwan.modules.accounts.verification_repository import RedisVerificationStore

SECRET = b"x" * 32
TARGET = VerificationTarget(" MEMBER@example.test ", "register")


def delivered_code(text: str) -> str:
    found = re.search(r"[0-9]{6}", text)
    assert found is not None
    return found[0]


def test_parallel_requests_and_consumption_have_single_winners() -> None:
    client = fakeredis.FakeRedis()
    codes = []
    mail_entered = Event()
    release_mail = Event()

    def send(email: str, _subject: str, text: str) -> None:
        assert email == "member@example.test"
        codes.append(delivered_code(text))
        mail_entered.set()
        assert release_mail.wait(timeout=5)

    service = EmailVerificationService(RedisVerificationStore(client), SECRET, send)
    with ThreadPoolExecutor(max_workers=4) as executor:
        request = executor.submit(service.request, TARGET)
        assert mail_entered.wait(timeout=5)
        try:
            with pytest.raises(VerificationRateLimited):
                service.request(TARGET)
            assert not service.consume(TARGET, codes[0])
        finally:
            release_mail.set()
        assert request.result(timeout=5).expires_in_seconds == 600

        barrier = Barrier(4, timeout=5)

        def consume() -> bool:
            barrier.wait()
            return service.consume(TARGET, codes[0])

        consumers = [executor.submit(consume) for _ in range(4)]
        assert sum(future.result(timeout=5) for future in consumers) == 1
    assert len(codes) == 1
    with pytest.raises(VerificationRateLimited):
        service.request(TARGET)


def test_policy_scopes_and_expires_codes() -> None:
    client = fakeredis.FakeRedis()
    codes = []
    policy = VerificationPolicy(120, 15, 2)
    service = EmailVerificationService(
        RedisVerificationStore(client),
        SECRET,
        lambda *mail: codes.append(delivered_code(mail[2])),
        policy,
    )
    account = "acct_abcdefgh12345678"
    bind = VerificationTarget(TARGET.email, "bind", account)
    reset = VerificationTarget(TARGET.email, "password-reset", account)
    other = VerificationTarget(TARGET.email, "bind", "acct_12345678abcdefgh")
    assert service.request(bind).expires_in_seconds == 120
    code = codes[0]
    assert not service.consume(reset, code) and not service.consume(other, code)
    active = next(client.scan_iter(match="*:active"))
    assert b"member@example.test" not in active
    assert set(client.hgetall(active)) == {b"digest", b"attempts"}
    assert len(client.hget(active, "digest")) == 64
    assert 0 < client.ttl(active) <= 120
    wrong = "000000" if code != "000000" else "000001"
    assert not service.consume(bind, wrong) and not service.consume(bind, wrong)
    assert not service.consume(bind, code)
    assert service.request(reset).resend_after_seconds == 15
    next_active = next(client.scan_iter(match="*:active"))
    client.expire(next_active, 0)
    assert not service.consume(reset, codes[1])


def test_failed_resend_keeps_previous_code_and_allows_retry() -> None:
    client = fakeredis.FakeRedis()
    codes = []

    def send(_email: str, _subject: str, text: str) -> None:
        if codes:
            raise MailDeliveryError("synthetic failure")
        codes.append(delivered_code(text))

    service = EmailVerificationService(RedisVerificationStore(client), SECRET, send)
    service.request(TARGET)
    client.expire(next(client.scan_iter(match="*:cooldown")), 0)
    with pytest.raises(MailDeliveryError):
        service.request(TARGET)
    assert not list(client.scan_iter(match="*:cooldown"))
    assert service.consume(TARGET, codes[0])


def test_old_delivery_failure_cannot_cancel_new_reservation() -> None:
    client = fakeredis.FakeRedis()
    store = RedisVerificationStore(client)
    assert store.reserve("test-scope", "old", 60)
    client.expire(next(client.scan_iter(match="*:cooldown")), 0)
    assert store.reserve("test-scope", "new", 60)
    assert store.activate("test-scope", "new", "valid", 600)
    store.cancel("test-scope", "old")
    assert not store.reserve("test-scope", "third", 60)
    assert not store.activate("test-scope", "old", "wrong", 600)
    assert store.consume("test-scope", "valid", 5)


def test_retrying_activation_does_not_restore_consumed_code() -> None:
    client = fakeredis.FakeRedis()
    store = RedisVerificationStore(client)
    assert store.reserve("test-scope", "same-request", 60)
    assert store.reserve("test-scope", "same-request", 60)
    assert store.activate("test-scope", "same-request", "valid", 600)
    assert store.consume("test-scope", "valid", 5)
    assert store.activate("test-scope", "same-request", "valid", 600)
    assert not store.consume("test-scope", "valid", 5)


def test_redis_failure_prevents_delivery_and_consumption() -> None:
    server = fakeredis.FakeServer()
    client = fakeredis.FakeRedis(server=server)
    delivered = []
    service = EmailVerificationService(
        RedisVerificationStore(client), SECRET, lambda *mail: delivered.append(mail)
    )
    server.connected = False
    with pytest.raises(VerificationUnavailable):
        service.request(TARGET)
    with pytest.raises(VerificationUnavailable):
        service.consume(TARGET, "000000")
    assert not delivered
