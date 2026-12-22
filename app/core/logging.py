"""Structured logging for the API and the worker.

* One JSON object per line on stdout (``LOG_FORMAT=json``, used in containers), or a readable
  single line for local ``uvicorn`` runs (``LOG_FORMAT=text``). Docker captures stdout, rotates
  it (see docker-compose.yml) and, with the monitoring profile, Alloy ships it to Loki.
* Every record carries the service, the environment and, when available, the request id of the
  HTTP request or the correlation id of the background job it belongs to, so one request can be
  followed from the API into the jobs it created.
* A redaction filter masks secrets (passwords, tokens, keys, credentials in URLs) in messages
  and extra fields. Request bodies are never logged.
"""

import json
import logging
import re
import sys
import time
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
job_id_var: ContextVar[str | None] = ContextVar("job_id", default=None)
user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)

access_logger = logging.getLogger("app.access")

# Incoming X-Request-ID values are echoed into logs, so only accept a safe shape.
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")

_SENSITIVE_KEY_RE = re.compile(
    r"pass(word)?|secret|token|authorization|cookie|api[_-]?key|credential|otp|code_hash",
    re.IGNORECASE,
)
_TEXT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # scheme://user:password@host -> scheme://user:***@host
    (re.compile(r"(\b[a-z][a-z0-9+.-]*://[^:/\s@]+:)[^@\s]+@", re.IGNORECASE), r"\1***@"),
    # Authorization: Bearer xxx
    (re.compile(r"(bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE), r"\1***"),
    # key=value / "key": "value" for sensitive keys
    (
        re.compile(
            r"((?:password|passwd|secret|token|api[_-]?key|refresh_token|access_token)"
            r"[\"']?\s*[:=]\s*[\"']?)[^\"'\s,&}]+",
            re.IGNORECASE,
        ),
        r"\1***",
    ),
    # JWTs anywhere
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "***jwt***"),
]

# Attributes every LogRecord has; anything else was passed via ``extra=`` and is emitted.
_RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


def redact_text(value: str) -> str:
    for pattern, repl in _TEXT_PATTERNS:
        value = pattern.sub(repl, value)
    return value


def redact_value(key: str, value: Any) -> Any:
    if _SENSITIVE_KEY_RE.search(key):
        return "***"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_value(key, v) for v in value]
    return value


class _ContextFilter(logging.Filter):
    """Adds service, environment and correlation ids to every record."""

    def __init__(self, service: str, environment: str) -> None:
        super().__init__()
        self.service = service
        self.environment = environment

    def filter(self, record: logging.LogRecord) -> bool:
        record.service = self.service
        record.environment = self.environment
        record.request_id = getattr(record, "request_id", None) or request_id_var.get()
        record.job_id = getattr(record, "job_id", None) or job_id_var.get()
        record.user_id = getattr(record, "user_id", None) or user_id_var.get()
        return True


def _extras(record: logging.LogRecord) -> dict[str, Any]:
    skip = _RESERVED | {"service", "environment", "request_id", "job_id", "user_id"}
    return {k: redact_value(k, v) for k, v in vars(record).items() if k not in skip}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "service": getattr(record, "service", None),
            "environment": getattr(record, "environment", None),
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        for key in ("request_id", "job_id", "user_id"):
            if getattr(record, key, None):
                entry[key] = getattr(record, key)
        entry.update(_extras(record))
        if record.exc_info:
            exc_type, exc, _tb = record.exc_info
            entry["error"] = {
                "type": exc_type.__name__ if exc_type else None,
                "message": redact_text(str(exc)),
                "stack": redact_text("".join(traceback.format_exception(*record.exc_info))),
            }
        return json.dumps(entry, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
        ids = " ".join(
            f"{k}={getattr(record, k)}"
            for k in ("request_id", "job_id")
            if getattr(record, k, None)
        )
        extras = " ".join(f"{k}={v}" for k, v in _extras(record).items())
        line = f"{ts} {record.levelname:<7} {record.name}: {redact_text(record.getMessage())}"
        line = " | ".join(p for p in (line, ids, extras) if p)
        if record.exc_info:
            line += "\n" + redact_text("".join(traceback.format_exception(*record.exc_info)))
        return line


def configure_logging(
    *, service: str, environment: str, level: str = "INFO", fmt: str = "json"
) -> None:
    """Configure the root logger once per process. Safe to call again (replaces handlers)."""
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_ContextFilter(service, environment))
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())

    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())

    # uvicorn's own loggers go through our handler; its access log is replaced by ours.
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    # SQL echo is noisy and may include parameters; keep it off unless explicitly debugging.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


class RequestContextMiddleware:
    """Pure ASGI middleware: request id, access log and HTTP metrics for every request.

    * Accepts a well-formed incoming ``X-Request-ID`` or generates one, exposes it as
      ``request.state.request_id`` and returns it in the response header.
    * Logs one access line per request with the *route template* (``/customers/{customer_id}``),
      so record ids and query strings (which may carry tokens) never reach the logs.
    """

    def __init__(self, app: ASGIApp, *, slow_request_ms: int = 1000) -> None:
        self.app = app
        self.slow_request_ms = slow_request_ms

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        from app.core import metrics  # local import: metrics imports settings

        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _REQUEST_ID_RE.match(incoming) else f"req_{uuid4().hex[:16]}"
        token = request_id_var.set(request_id)
        user_token = user_id_var.set(None)
        scope.setdefault("state", {})["request_id"] = request_id

        status_code = 500
        start = time.perf_counter()
        metrics.HTTP_IN_FLIGHT.inc()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            status_code = 500
            raise
        finally:
            duration = time.perf_counter() - start
            metrics.HTTP_IN_FLIGHT.dec()
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            method = scope.get("method", "")
            metrics.observe_request(method, template, status_code, duration)

            if not template.endswith(("/health", "/health/live", "/health/ready")):
                level = logging.INFO
                if status_code >= 500:
                    level = logging.ERROR
                elif duration * 1000 >= self.slow_request_ms:
                    level = logging.WARNING
                access_logger.log(
                    level,
                    "%s %s -> %s",
                    method,
                    template,
                    status_code,
                    extra={
                        "http_method": method,
                        "route": template,
                        "status": status_code,
                        "duration_ms": round(duration * 1000, 1),
                        "slow": duration * 1000 >= self.slow_request_ms,
                    },
                )
            request_id_var.reset(token)
            user_id_var.reset(user_token)
