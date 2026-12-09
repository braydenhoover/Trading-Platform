"""Structured JSON logging with secret redaction (P0-3).

Every log record, whether emitted via structlog or the stdlib ``logging``
module (uvicorn, SQLAlchemy, ...), passes through the same processor chain,
which ends with :func:`redact`. Redaction covers:

- ``SecretStr`` values anywhere in the event (shown as ``**********``).
- Values under sensitive-looking keys (``password``, ``secret``, ``token``, ...).
- Exact values registered with :func:`register_secret` (e.g. loaded settings).
- Well-known key patterns and credential shapes in any string, including
  rendered exception tracebacks.

Redaction runs *after* exceptions are rendered to text, so secrets inside
exception messages or tracebacks are also removed.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any, TextIO

import structlog
from pydantic import SecretStr
from structlog.typing import EventDict, Processor, WrappedLogger

REDACTED = "**********"

# Minimum length for exact-value redaction; shorter values would mangle logs.
_MIN_REGISTERED_LEN = 8
_registered_secrets: set[str] = set()

_THIRD_PARTY_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi")

_SENSITIVE_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|api[_-]?key|key[_-]?id|authorization|cookie|credential|dsn|database_url)",
    re.IGNORECASE,
)

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Credentials in URLs: scheme://user:password@host
    (
        re.compile(r"(?P<pre>[a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+(?=@)", re.I),
        r"\g<pre>" + REDACTED,
    ),
    # Authorization headers
    (
        re.compile(r"(?P<pre>\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/\-]+=*", re.I),
        r"\g<pre>" + REDACTED,
    ),
    # AWS-style access key ids
    (re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}\b"), REDACTED),
    # GitHub tokens
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), REDACTED),
    # Anthropic / OpenAI style keys
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"), REDACTED),
    # PEM private keys
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        REDACTED,
    ),
    # key=value / key: value / "key": "value" where the key name looks sensitive
    (
        re.compile(
            r"(?P<pre>[\"']?[A-Za-z0-9_\-]*"
            r"(?:pass(?:word|wd)?|secret|token|api[_-]?key|key[_-]?id|authorization)"
            r"[A-Za-z0-9_\-]*[\"']?\s*[:=]\s*[\"']?)[^\s\"',;}]+",
            re.I,
        ),
        r"\g<pre>" + REDACTED,
    ),
)


def register_secret(value: str | SecretStr | None) -> None:
    """Redact this exact value from all future log output."""
    if value is None:
        return
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    if len(raw) >= _MIN_REGISTERED_LEN:
        _registered_secrets.add(raw)


def register_secrets(values: Iterable[str | SecretStr | None]) -> None:
    for value in values:
        register_secret(value)


def clear_registered_secrets() -> None:
    _registered_secrets.clear()


def redact_text(text: str) -> str:
    # Longest first so a secret that contains another is fully removed.
    for secret in sorted(_registered_secrets, key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _redact_value(value: Any) -> Any:
    if isinstance(value, SecretStr):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            k: (REDACTED if isinstance(k, str) and _SENSITIVE_KEY.search(k) else _redact_value(v))
            for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return type(value)(_redact_value(v) for v in value)
    if isinstance(value, int | float | bool) or value is None:
        return value
    # Unknown objects: render now so their repr can be redacted.
    return redact_text(repr(value))


def redact(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """structlog processor: scrub secrets from every field of the event."""
    out: MutableMapping[str, Any] = {}
    for key, value in event_dict.items():
        if key != "event" and _SENSITIVE_KEY.search(key) and value is not None:
            out[key] = REDACTED
        else:
            out[key] = _redact_value(value)
    return dict(out)


def _shared_processors() -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        # Render exc_info to a string *before* redaction so tracebacks are scrubbed.
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        redact,
    ]


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> None:
    """Route structlog and stdlib logging to JSON lines on ``stream`` (stdout)."""
    stream = stream if stream is not None else sys.stdout
    shared = _shared_processors()

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        # Records from plain stdlib loggers get the same chain (incl. redaction).
        foreign_pre_chain=[structlog.stdlib.ExtraAdder(), *shared],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(stream)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # Servers like uvicorn install their own handlers that bypass ours (and
    # redaction). Strip them so every record propagates to the root handler.
    for name in _THIRD_PARTY_LOGGERS:
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name)
    return logger
