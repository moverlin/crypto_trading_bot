"""Status email through Gmail (needs GMAIL_APP_PASSWORD in .env)."""
import smtplib
import ssl
from email.message import EmailMessage

import config as C


def enabled() -> bool:
    return bool(C.EMAIL_ENABLED and C.GMAIL_APP_PASSWORD)


def send(subject: str, body: str):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, C.EMAIL_FROM, C.EMAIL_TO
    msg.set_content(body)
    with smtplib.SMTP_SSL(C.SMTP_HOST, C.SMTP_PORT, context=ssl.create_default_context(), timeout=30) as s:
        s.login(C.EMAIL_FROM, C.GMAIL_APP_PASSWORD)
        s.send_message(msg)
