"""The invitation email: plain text, and sent with no database transaction open.

The study's name and the inviter's come from people, so each goes in on one line:
nothing they write can add a header, a recipient or lines to the email.
"""

import logging
import smtplib
import ssl
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage

from studies.config import Settings

# The whole send, not each step of it: the proposer is waiting for the answer.
DEADLINE_S = 8
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")
ROLES = {"runs_jobs": "You can run workflows in the study's nodes",
         "receives_results": "You receive the study's results, and do not run workflows"}
BREAKS = {"Cc", "Cf", "Zl", "Zp"}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Invitation:
    to: str
    study: str
    inviter: str | None
    role: str
    link: str
    expires_at: datetime


def one_line(text: str, limit: int = 200) -> str:
    plain = "".join(" " if unicodedata.category(c) in BREAKS else c for c in text)
    plain = " ".join(plain.split())
    return plain if len(plain) <= limit else plain[:limit - 1] + "…"


def message(invitation: Invitation, sender: str) -> EmailMessage:
    study = one_line(invitation.study)
    inviter = one_line(invitation.inviter) if invitation.inviter else None
    day = invitation.expires_at
    until = f"{day.day} {MONTHS[day.month - 1]} {day.year}"
    mail = EmailMessage()
    mail["From"] = sender
    mail["To"] = invitation.to
    mail["Subject"] = (f'{inviter} invites you to the study "{study}"' if inviter
                       else f'An invitation to the study "{study}"')
    mail.set_content(
        f"{inviter or 'Someone'} invites you to take part in a study on BioChef.\n\n"
        f"Study     {study}\n"
        f"Your role {ROLES[invitation.role]}\n\n"
        f"Open the invitation: {invitation.link}\n\n"
        f"It works once, until {until}. You sign in with LS Login, read what the\n"
        "study is for, and then accept or decline.\n\n"
        + (f"If you do not know {inviter}, you can ignore this email.\n" if inviter
           else "If you did not expect it, you can ignore this email.\n"))
    return mail


def _connect(settings: Settings) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if settings.smtp_tls == "tls":
        return smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=DEADLINE_S,
                                context=context)
    server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=DEADLINE_S)
    if settings.smtp_tls == "starttls":
        server.starttls(context=context)
    return server


def send(settings: Settings, invitation: Invitation) -> bool:
    """Whether the mail server took the email, within DEADLINE_S in all."""
    mail = message(invitation, settings.mail_from)
    held: list[smtplib.SMTP] = []
    sent = threading.Event()

    def work() -> None:
        try:
            server = _connect(settings)
            held.append(server)
            with server:
                if settings.smtp_user:
                    password = (settings.smtp_password_file.read_text().strip()
                                if settings.smtp_password_file else "")
                    server.login(settings.smtp_user, password)
                server.send_message(mail)
            sent.set()
        except (OSError, smtplib.SMTPException, ValueError) as failure:
            logger.warning("The mail server did not take an invitation: %s",
                           type(failure).__name__)

    started = time.monotonic()
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(DEADLINE_S)
    if worker.is_alive():
        logger.warning("The mail server took more than %d s; the invitation was not sent",
                       DEADLINE_S)
        for server in held:
            server.close()
        return False
    logger.info("Invitation emailed in %.1f s", time.monotonic() - started)
    return sent.is_set()
