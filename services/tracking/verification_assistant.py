"""Read-only extraction of recent ATS verification candidates.

Mailbox adapters must use provider read-only permissions. This service has no
mail mutation or persistence interface: it requests minimal headers first,
then fetches bounded text bodies only for plausible verification messages.
Returned codes and links are suggestions for a user to review; they are never
used to continue an authentication flow automatically.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from html.parser import HTMLParser
import ipaddress
import re
from typing import Protocol, Sequence
from urllib.parse import urlsplit


MAX_HEADER_COUNT = 100
MAX_BODY_BYTES = 256 * 1024
DEFAULT_LOOKBACK = timedelta(hours=24)
MAX_LOOKBACK = timedelta(days=7)

_ATS_DOMAINS = (
    "greenhouse.io", "lever.co", "myworkdayjobs.com", "workday.com",
    "ashbyhq.com", "smartrecruiters.com", "icims.com", "taleo.net",
    "jobvite.com", "successfactors.com", "oraclecloud.com",
)
_VERIFICATION_SUBJECT = re.compile(
    r"\b(?:verif(?:y|ication)|confirm(?:ation)?|one[ -]?time|security|"
    r"sign[ -]?in|login|authentication|passcode)\b",
    re.IGNORECASE,
)
_VERIFICATION_CONTEXT = re.compile(
    r"\b(?:verif(?:y|ication)|one[ -]?time|security|sign[ -]?in|login|"
    r"authentication|authenticator|passcode|code)\b",
    re.IGNORECASE,
)
_NEGATIVE_CONTEXT = re.compile(
    r"\b(?:phone|telephone|mobile|reference|tracking|order|case|account|"
    r"date|year|expires?|minutes?|hours?|ticket|invoice|amount|salary|"
    r"january|february|march|april|may|june|july|august|september|october|"
    r"november|december|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_CODE_TOKEN = re.compile(r"(?<![A-Z0-9])[A-Z0-9]{4,8}(?![A-Z0-9])", re.IGNORECASE)
_DATE_TOKEN = re.compile(
    r"\b(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\b"
)
_URL_TOKEN = re.compile(r"https://[^\s<>\"']+", re.IGNORECASE)
_LINK_CONTEXT = re.compile(
    r"\b(?:verif(?:y|ying|ication)|confirm(?:ation)?|activate|activation|"
    r"one[ -]?time|security|sign[ -]?in|login|authentication)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MessageHeader:
    """Small header projection returned by a read-only mailbox adapter."""

    message_id: str
    sender: str
    subject: str
    received_at: datetime


@dataclass(frozen=True)
class VerificationCandidate:
    """Transient candidate data for human review; never stored by this module."""

    message_id: str
    sender_domain: str
    source_timestamp: str
    codes: tuple[str, ...]
    links: tuple[str, ...]


class ReadOnlyMailbox(Protocol):
    """Minimal provider boundary; adapters must be authorized read-only clients."""

    is_read_only: bool

    def list_headers(self, *, since: datetime, limit: int) -> Sequence[MessageHeader]:
        """Return sender, subject, message id and timestamp only."""

    def fetch_text_body(self, message_id: str, *, max_bytes: int) -> str:
        """Fetch bounded text for one listed message without changing it."""


class VerificationAssistantError(ValueError):
    """Fixed safe error code that never includes provider or message content."""

    _CODES = {"MAILBOX_NOT_READ_ONLY", "MAILBOX_READ_FAILED", "INPUT_INVALID"}

    def __init__(self, code: str):
        self.code = code if code in self._CODES else "INPUT_INVALID"
        super().__init__(self.code)


class _BodyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._anchor_href: str | None = None
        self._anchor_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            values = dict(attrs)
            href = values.get("href")
            self._anchor_href = href if isinstance(href, str) else None
            self._anchor_text = []

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._anchor_href is not None:
            self.links.append((self._anchor_href, " ".join(self._anchor_text)))
            self._anchor_href = None
            self._anchor_text = []

    def handle_data(self, data):
        self.text.append(data)
        if self._anchor_href is not None:
            self._anchor_text.append(data)


def _utc(value: datetime) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    try:
        return value.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _domain(value: str) -> str | None:
    if not isinstance(value, str) or len(value) > 512:
        return None
    _display_name, address = parseaddr(value)
    if "@" not in address:
        return None
    domain = address.rsplit("@", 1)[1].strip().rstrip(".").lower()
    try:
        ascii_domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if not ascii_domain or any(not part or len(part) > 63 for part in ascii_domain.split(".")):
        return None
    return ascii_domain


def _normalized_company_domains(values: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise VerificationAssistantError("INPUT_INVALID")
    domains = []
    for value in values:
        candidate = value.strip().lower().rstrip(".") if isinstance(value, str) else ""
        try:
            candidate = candidate.encode("idna").decode("ascii")
        except UnicodeError:
            continue
        if (candidate and "@" not in candidate and "/" not in candidate
                and all(part and len(part) <= 63 for part in candidate.split("."))):
            domains.append(candidate)
    return tuple(dict.fromkeys(domains))


def _matches_domain(domain: str, allowed: Sequence[str]) -> bool:
    return any(domain == item or domain.endswith("." + item) for item in allowed)


def _plausible(header: MessageHeader, company_domains: Sequence[str]) -> str | None:
    if (not isinstance(header.message_id, str) or not header.message_id
            or len(header.message_id) > 512
            or any(ord(char) < 32 for char in header.message_id)
            or not isinstance(header.subject, str) or len(header.subject) > 1000
            or not _VERIFICATION_SUBJECT.search(header.subject)):
        return None
    domain = _domain(header.sender)
    if domain is None:
        return None
    if (_matches_domain(domain, _ATS_DOMAINS)
            or _matches_domain(domain, company_domains)):
        return domain
    return None


def _safe_verification_url(value: str, *, allow_context: bool = False) -> str | None:
    if not isinstance(value, str) or len(value) > 4096:
        return None
    try:
        parsed = urlsplit(value.strip().rstrip(".,);]"))
        host = parsed.hostname
        if (parsed.scheme.lower() != "https" or not host or parsed.username is not None
                or parsed.password is not None):
            return None
        host = host.rstrip(".").lower()
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            return None
        try:
            ipaddress.ip_address(host)
            return None
        except ValueError:
            pass
        if (not allow_context and not _LINK_CONTEXT.search(parsed.path)
                and not _LINK_CONTEXT.search(parsed.query)):
            return None
        return parsed.geturl()
    except (ValueError, UnicodeError):
        return None


def _extract_codes(text: str) -> tuple[str, ...]:
    codes: list[str] = []
    for match in _CODE_TOKEN.finditer(text):
        token = match.group(0).upper()
        if not any(char.isdigit() for char in token):
            continue
        date_context = text[max(0, match.start() - 12):match.end() + 12]
        if _DATE_TOKEN.search(date_context):
            continue
        before = text[max(0, match.start() - 56):match.start()]
        after = text[match.end():match.end() + 36]
        if not (_VERIFICATION_CONTEXT.search(before) or _VERIFICATION_CONTEXT.search(after)):
            continue
        context = before[-40:] + " " + after[:24]
        if _NEGATIVE_CONTEXT.search(context):
            continue
        codes.append(token)
    return tuple(dict.fromkeys(codes))


def _parse_body(body: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not isinstance(body, str):
        return (), ()
    try:
        if len(body.encode("utf-8", errors="strict")) > MAX_BODY_BYTES:
            return (), ()
    except UnicodeError:
        return (), ()
    parser = _BodyParser()
    try:
        parser.feed(body)
        parser.close()
    except (AssertionError, ValueError):
        return (), ()
    text = " ".join(parser.text)
    codes = _extract_codes(text)
    links = []
    for href, anchor_text in parser.links:
        safe = _safe_verification_url(href, allow_context=bool(_LINK_CONTEXT.search(anchor_text)))
        if safe is not None:
            links.append(safe)
    for match in _URL_TOKEN.finditer(text):
        context = text[max(0, match.start() - 96):match.start()]
        safe = _safe_verification_url(match.group(0), allow_context=bool(_LINK_CONTEXT.search(context)))
        if safe is not None:
            links.append(safe)
    return codes, tuple(dict.fromkeys(links))


def find_verification_candidates(
    mailbox: ReadOnlyMailbox,
    *,
    now: datetime | None = None,
    company_domains: Sequence[str] = (),
    lookback: timedelta = DEFAULT_LOOKBACK,
) -> list[VerificationCandidate]:
    """Return recent verification material for review without mutating or storing mail."""
    if getattr(mailbox, "is_read_only", False) is not True:
        raise VerificationAssistantError("MAILBOX_NOT_READ_ONLY")
    current = _utc(now or datetime.now(timezone.utc))
    if current is None or not isinstance(lookback, timedelta) or not timedelta(0) < lookback <= MAX_LOOKBACK:
        raise VerificationAssistantError("INPUT_INVALID")
    company_domain_values = _normalized_company_domains(company_domains)
    since = current - lookback
    try:
        headers = mailbox.list_headers(since=since, limit=MAX_HEADER_COUNT)
    except Exception:
        raise VerificationAssistantError("MAILBOX_READ_FAILED") from None
    if not isinstance(headers, Sequence):
        raise VerificationAssistantError("MAILBOX_READ_FAILED")

    result: list[VerificationCandidate] = []
    for header in headers[:MAX_HEADER_COUNT]:
        if not isinstance(header, MessageHeader):
            continue
        received_at = _utc(header.received_at)
        if received_at is None or received_at < since or received_at > current:
            continue
        sender_domain = _plausible(header, company_domain_values)
        if sender_domain is None:
            continue
        try:
            body = mailbox.fetch_text_body(header.message_id, max_bytes=MAX_BODY_BYTES)
        except Exception:
            raise VerificationAssistantError("MAILBOX_READ_FAILED") from None
        codes, links = _parse_body(body)
        if not codes and not links:
            continue
        result.append(VerificationCandidate(
            message_id=header.message_id,
            sender_domain=sender_domain,
            source_timestamp=received_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
            codes=codes,
            links=links,
        ))
    return result


__all__ = [
    "MessageHeader",
    "ReadOnlyMailbox",
    "VerificationAssistantError",
    "VerificationCandidate",
    "find_verification_candidates",
]
