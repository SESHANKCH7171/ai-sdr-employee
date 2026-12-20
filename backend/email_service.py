"""Hostinger SMTP sending and IMAP unread reply syncing using Python stdlib."""

from __future__ import annotations

import imaplib
import os
import re
import smtplib
import time
from datetime import datetime, timezone
from email import message_from_bytes
from email.header import decode_header
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _extract_text_body(msg: Any) -> str:
    if msg.is_multipart():
        html_fallback = ""
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if content_type == "text/plain":
                return decoded.strip()
            if content_type == "text/html" and not html_fallback:
                html_fallback = re.sub(r"<[^>]+>", " ", decoded)
        return re.sub(r"\s+", " ", html_fallback).strip()

    payload = msg.get_payload(decode=True)
    if payload is None:
        return str(msg.get_payload() or "").strip()
    charset = msg.get_content_charset() or "utf-8"
    text = payload.decode(charset, errors="replace")
    if msg.get_content_type() == "text/html":
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text)
    return text.strip()


def _append_to_sent_folder(
    imap_host: str,
    imap_port: int,
    user: str,
    password: str,
    raw_bytes: bytes,
) -> None:
    """Best-effort save of outbound message to Hostinger IMAP Sent folder."""
    try:
        with imaplib.IMAP4_SSL(imap_host, imap_port, timeout=15) as imap:
            imap.login(user, password)
            now = imaplib.Time2Internaldate(time.time())
            for folder in ("Sent", "INBOX.Sent", '"Sent Messages"'):
                status, _ = imap.append(folder, "\\Seen", now, raw_bytes)
                if status == "OK":
                    break
    except Exception:
        # Do not fail SMTP delivery if IMAP Sent copy fails
        pass


def send_hostinger_email(
    to_email: str,
    subject: str,
    body: str,
    reply_to_message_id: str | None = None,
) -> dict[str, str]:
    """Send a plain-text email via Hostinger SMTP_SSL (465) with STARTTLS (587) fallback."""
    smtp_host = os.getenv("SMTP_HOST", "smtp.hostinger.com")
    smtp_port = int(os.getenv("SMTP_PORT", "465"))
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    from_name = os.getenv("SMTP_FROM_NAME", "Seshank AI Labs")
    imap_host = os.getenv("IMAP_HOST", "imap.hostinger.com")
    imap_port = int(os.getenv("IMAP_PORT", "993"))

    if not smtp_user or not smtp_password:
        raise RuntimeError("SMTP_USER and SMTP_PASSWORD must be configured in .env")

    domain = smtp_user.split("@")[-1] if "@" in smtp_user else "seshankailabs.com"
    message_id = make_msgid(domain=domain)

    msg = EmailMessage()
    msg["From"] = f"{from_name} <{smtp_user}>" if from_name else smtp_user
    msg["To"] = to_email
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id
    if reply_to_message_id:
        msg["In-Reply-To"] = reply_to_message_id
        msg["References"] = reply_to_message_id
    msg.set_content(body)

    sent_ok = False
    last_exc: Exception | None = None

    if smtp_port == 465:
        try:
            with smtplib.SMTP_SSL(smtp_host, 465, timeout=20) as server:
                server.login(smtp_user, smtp_password)
                server.send_message(msg)
            sent_ok = True
        except Exception as exc:
            last_exc = exc

    if not sent_ok:
        fallback_port = 587 if smtp_port == 465 else smtp_port
        try:
            with smtplib.SMTP(smtp_host, fallback_port, timeout=20) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(smtp_user, smtp_password)
                server.send_message(msg)
            sent_ok = True
        except Exception as exc:
            last_exc = exc

    if not sent_ok:
        raise RuntimeError(f"SMTP send failed: {last_exc}")

    _append_to_sent_folder(imap_host, imap_port, smtp_user, smtp_password, bytes(msg))
    sent_at = datetime.now(timezone.utc).isoformat()
    return {
        "status": "sent",
        "message_id": message_id,
        "sent_at": sent_at,
    }


def fetch_unread_replies(limit: int = 15) -> list[dict[str, str]]:
    """Connect via IMAP4_SSL (993) and fetch unread messages from INBOX."""
    imap_host = os.getenv("IMAP_HOST", "imap.hostinger.com")
    imap_port = int(os.getenv("IMAP_PORT", "993"))
    imap_user = os.getenv("SMTP_USER", "")
    imap_password = os.getenv("SMTP_PASSWORD", "")

    if not imap_user or not imap_password:
        raise RuntimeError("SMTP_USER and SMTP_PASSWORD must be configured in .env")

    replies: list[dict[str, str]] = []
    with imaplib.IMAP4_SSL(imap_host, imap_port, timeout=20) as imap:
        imap.login(imap_user, imap_password)
        status, _ = imap.select("INBOX", readonly=True)
        if status != "OK":
            return replies

        status, data = imap.search(None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return replies

        msg_nums = data[0].split()
        recent_nums = msg_nums[-limit:][::-1]

        for num in recent_nums:
            fetch_status, msg_data = imap.fetch(num, "(BODY.PEEK[])")
            if fetch_status != "OK" or not msg_data:
                continue
            raw_email = None
            for item in msg_data:
                if isinstance(item, tuple) and len(item) >= 2:
                    raw_email = item[1]
                    break
            if not raw_email:
                continue

            parsed = message_from_bytes(raw_email)
            raw_from = _decode_mime_header(parsed.get("From"))
            from_name, from_email = parseaddr(raw_from)
            subject = _decode_mime_header(parsed.get("Subject"))
            body = _extract_text_body(parsed)
            message_id = (parsed.get("Message-ID") or "").strip()

            replies.append(
                {
                    "from_name": from_name or from_email,
                    "from_email": from_email,
                    "subject": subject,
                    "body": body,
                    "message_id": message_id,
                }
            )

    return replies
