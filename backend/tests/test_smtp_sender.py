import smtplib
from unittest.mock import Mock

import pytest

from wanwan.infrastructure.providers.smtp import (
    MailDeliveryError,
    SmtpSender,
    SmtpSettings,
)


def test_starttls_precedes_login_and_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Mock()
    connect = Mock(return_value=client)
    monkeypatch.setattr(smtplib, "SMTP", connect)
    settings = SmtpSettings(
        "mail.example.test",
        587,
        "sender@example.test",
        "starttls",
        "test-user",
        "test-pass",
        timeout_seconds=3,
    )
    SmtpSender(settings).send_text("member@example.test", "万万 注册验证码", "测试邮件")
    connect.assert_called_once_with(settings.host, 587, timeout=3)
    names = [call[0] for call in client.method_calls]
    assert names == ["starttls", "login", "send_message", "quit", "close"]
    tls_context = client.starttls.call_args.kwargs["context"]
    assert tls_context.check_hostname
    message = client.send_message.call_args.args[0]
    assert message["To"] == "member@example.test"


def test_tls_failure_never_submits_mail_or_exposes_smtp_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Mock()
    client.starttls.side_effect = smtplib.SMTPException("sensitive-adapter-detail")
    monkeypatch.setattr(smtplib, "SMTP", Mock(return_value=client))
    sender = SmtpSender(
        SmtpSettings("mail.example.test", 587, "sender@example.test", "starttls")
    )
    with pytest.raises(MailDeliveryError, match="^SMTP delivery failed$"):
        sender.send_text("member@example.test", "测试", "测试邮件")
    client.send_message.assert_not_called()
    client.close.assert_called_once()
