"""Async-safe read-only IMAP4_SSL client for Order Tracker."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import imaplib
import logging
import re
import socket
import ssl
from typing import Any

from homeassistant.core import HomeAssistant

from .parser.models import RawEmailMessage, parse_eml_bytes

_LOGGER = logging.getLogger(__name__)

DEFAULT_SOCKET_TIMEOUT = 25


class ImapError(Exception):
    """Base IMAP error."""


class ImapAuthError(ImapError):
    """Authentication failed."""


class ImapFolderError(ImapError):
    """Requested folder/label does not exist."""


class ImapConnectionError(ImapError):
    """Network or TLS connection failure."""


def _parse_folder_name(list_line: bytes | str) -> str | None:
    """Extract the mailbox name from an IMAP LIST response line."""
    text = list_line.decode("utf-8", errors="replace") if isinstance(list_line, bytes) else list_line
    # Format: (\HasNoChildren) "/" "Orders"  OR  (\HasNoChildren) "/" Orders
    m = re.match(r'^\([^)]*\)\s+"(?:\\.|[^"])*"\s+(?:"((?:\\.|[^"])*)"|(.+))$', text.strip())
    if not m:
        return None
    name = m.group(1) if m.group(1) is not None else m.group(2)
    return name.replace('\\"', '"').strip()


def _resolve_folder_match(available_folders: list[str], target_folder: str) -> str | None:
    """Match a configured folder name case-insensitively against server folders."""
    target = (target_folder or "").strip()
    if not target:
        return None
    for folder in available_folders:
        if folder == target:
            return folder
    target_low = target.lower()
    for folder in available_folders:
        if folder.lower() == target_low:
            return folder
    return None


def _quote_mailbox(folder: str) -> str:
    """Quote an IMAP mailbox name safely."""
    escaped = folder.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _open_imap(host: str, port: int, email_addr: str, password: str) -> imaplib.IMAP4_SSL:
    """Connect and authenticate to IMAP4_SSL (blocking; call in executor)."""
    context = ssl.create_default_context()
    try:
        client = imaplib.IMAP4_SSL(
            host=host,
            port=int(port),
            ssl_context=context,
            timeout=DEFAULT_SOCKET_TIMEOUT,
        )
    except (socket.timeout, TimeoutError, OSError, ssl.SSLError, imaplib.IMAP4.error) as err:
        raise ImapConnectionError(f"Could not connect to {host}:{port}: {err}") from err

    try:
        client.login(email_addr, password)
    except imaplib.IMAP4.error as err:
        try:
            client.logout()
        except Exception:
            pass
        raise ImapAuthError(f"IMAP login failed for {email_addr}: {err}") from err
    return client


def _list_folders(client: imaplib.IMAP4_SSL) -> list[str]:
    status, data = client.list()
    if status != "OK" or not data:
        return []
    folders: list[str] = []
    for item in data:
        if isinstance(item, bytes):
            name = _parse_folder_name(item)
            if name:
                folders.append(name)
    return folders


def _select_readonly(client: imaplib.IMAP4_SSL, folder: str) -> str:
    available = _list_folders(client)
    resolved = _resolve_folder_match(available, folder) if available else folder
    if available and resolved is None:
        raise ImapFolderError(
            f"Folder '{folder}' not found. Available folders include: {', '.join(available[:10])}"
        )
    mailbox = resolved or folder
    status, _ = client.select(_quote_mailbox(mailbox), readonly=True)
    if status != "OK":
        raise ImapFolderError(f"Unable to open folder '{mailbox}' in read-only mode")
    return mailbox


def _extract_message_id_from_headers(header_bytes: bytes) -> str:
    text = header_bytes.decode("utf-8", errors="replace")
    m = re.search(r"^Message-ID:\s*(.+)$", text, flags=re.I | re.M)
    if m:
        return m.group(1).strip()
    return ""


class ImapEmailClient:
    """Read-only IMAP4_SSL email fetcher."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        email_addr: str,
        password: str,
        folder: str,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.email_addr = email_addr
        self.password = password
        self.folder = folder

    def _test_connection_sync(self) -> str:
        client = _open_imap(self.host, self.port, self.email_addr, self.password)
        try:
            return _select_readonly(client, self.folder)
        finally:
            try:
                client.close()
            except Exception:
                pass
            try:
                client.logout()
            except Exception:
                pass

    async def async_test_connection(self, hass: HomeAssistant) -> str:
        """Validate IMAP login and folder existence asynchronously."""
        return await hass.async_add_executor_job(self._test_connection_sync)

    def _fetch_emails_sync(
        self,
        *,
        lookback_days: int,
        processed_ids: set[str],
    ) -> list[RawEmailMessage]:
        client = _open_imap(self.host, self.port, self.email_addr, self.password)
        messages: list[RawEmailMessage] = []
        try:
            _select_readonly(client, self.folder)
            since_dt = datetime.now(timezone.utc) - timedelta(days=max(1, int(lookback_days)))
            # IMAP SINCE date format uses English 3-letter month abbreviation (e.g. 19-Nov-2026)
            since_str = since_dt.strftime("%d-%b-%Y")
            status, data = client.uid("SEARCH", None, f"(SINCE {since_str})")
            if status != "OK" or not data or not data[0]:
                return []

            uids = [u.decode("ascii", errors="ignore") for u in data[0].split() if u]
            for uid in uids:
                if f"uid:{uid}" in processed_ids:
                    continue
                # Peek Message-ID header first so we avoid re-downloading already processed bodies
                try:
                    h_status, h_data = client.uid(
                        "FETCH",
                        uid,
                        "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])",
                    )
                    if h_status == "OK" and h_data:
                        for part in h_data:
                            if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                                msg_id = _extract_message_id_from_headers(part[1])
                                if msg_id and msg_id in processed_ids:
                                    uid = ""
                                    break
                        if not uid:
                            continue
                except (imaplib.IMAP4.error, socket.timeout, OSError):
                    pass

                # Fetch full message with BODY.PEEK[] (never marks as read)
                f_status, f_data = client.uid("FETCH", uid, "(BODY.PEEK[])")
                if f_status != "OK" or not f_data:
                    continue
                raw_bytes = b""
                for part in f_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                        raw_bytes = part[1]
                        break
                if not raw_bytes:
                    continue

                parsed = parse_eml_bytes(raw_bytes, uid=uid)
                if parsed.dedup_key in processed_ids:
                    continue
                messages.append(parsed)
        except ImapError:
            raise
        except (socket.timeout, TimeoutError, OSError, ssl.SSLError, imaplib.IMAP4.error) as err:
            raise ImapConnectionError(f"IMAP fetch failed: {err}") from err
        finally:
            try:
                client.close()
            except Exception:
                pass
            try:
                client.logout()
            except Exception:
                pass

        # Process oldest-to-newest for clean chronological merging
        messages.sort(key=lambda m: m.date)
        return messages

    async def async_fetch_new_emails(
        self,
        hass: HomeAssistant,
        *,
        lookback_days: int,
        processed_ids: set[str],
    ) -> list[RawEmailMessage]:
        """Fetch unread-by-us emails in read-only mode asynchronously."""
        return await hass.async_add_executor_job(
            lambda: self._fetch_emails_sync(
                lookback_days=lookback_days,
                processed_ids=processed_ids,
            )
        )


def build_client_from_config(config: dict[str, Any]) -> ImapEmailClient:
    """Instantiate an ImapEmailClient from a config entry's data dict."""
    from .const import (
        CONF_EMAIL,
        CONF_FOLDER,
        CONF_IMAP_HOST,
        CONF_IMAP_PORT,
        CONF_PASSWORD,
        DEFAULT_FOLDER,
        DEFAULT_IMAP_HOST,
        DEFAULT_IMAP_PORT,
    )

    return ImapEmailClient(
        host=str(config.get(CONF_IMAP_HOST, DEFAULT_IMAP_HOST)),
        port=int(config.get(CONF_IMAP_PORT, DEFAULT_IMAP_PORT)),
        email_addr=str(config.get(CONF_EMAIL, "")),
        password=str(config.get(CONF_PASSWORD, "")),
        folder=str(config.get(CONF_FOLDER, DEFAULT_FOLDER)),
    )
