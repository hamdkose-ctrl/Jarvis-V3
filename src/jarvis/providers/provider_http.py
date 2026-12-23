"""Single cancellable JSON transport using the Windows system HTTP client."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import json
import os
from pathlib import Path
import re
import socket
import subprocess
from urllib.parse import urlsplit

from jarvis.providers.provider import ProviderError, ProviderProblem
from jarvis.public_network import resolve_public_address


def valid_bearer(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9._~+/\-=]{1,2048}", value) is not None


def valid_cloudflare_account(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def _quoted(value: str) -> str:
    # Curl config syntax: keep one quoted option per line. JSON already
    # escapes control characters; do not allow config option injection.
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def retry_after_seconds(value: bytes, *, now: datetime | None = None) -> int | None:
    """HTTP delay-seconds or HTTP-date. Do not retain arbitrary header content."""
    if len(value) > 128:
        return None
    try:
        value = value.strip()
        if value.isdigit():
            return int(value)
        date = parsedate_to_datetime(value.decode("ascii"))
        if date.tzinfo is None:
            return None
        return max(0, math.ceil((date - (now or datetime.now(timezone.utc))).total_seconds()))
    except (ValueError, UnicodeError, TypeError, OverflowError):
        return None


def split_http_response(raw: bytes, status: bytes) -> tuple[bytes, int | None]:
    """Curl --include emits HTTP headers, including any interim 1xx blocks."""
    while True:
        header, separator, body = raw.partition(b"\r\n\r\n")
        lines = header.split(b"\r\n")
        match = re.fullmatch(rb"HTTP/[0-9.]+ ([0-9]{3})(?: .*)?", lines[0])
        if not separator or not match:
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        code = match.group(1)
        if code.startswith(b"1") and code != b"101":
            raw = body
            continue
        if code != status:
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        delays = []
        for line in lines[1:]:
            name, sep, value = line.partition(b":")
            if sep and name.lower() == b"retry-after":
                seconds = retry_after_seconds(value)
                if seconds is not None:
                    delays.append(seconds)
        return body, max(delays, default=None)


@dataclass(frozen=True, slots=True, init=False)
class CustomChatEndpoint:
    """HTTPS Chat Completions target explicitly enrolled by the local owner."""

    url: str

    def __init__(self, base: str):
        if type(base) is not str or len(base) > 400 or not re.fullmatch(
                r"https://(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}"
                r"(?:/[A-Za-z0-9._~-]+)*/?", base):
            raise ValueError("invalid custom HTTPS address")
        parsed = urlsplit(base)
        if (any(part in (".", "..") for part in parsed.path.split("/"))
                or parsed.hostname.endswith((".localhost", ".local", ".internal"))):
            raise ValueError("invalid custom HTTPS address")
        path = parsed.path.rstrip("/")
        if not path.endswith("/chat/completions"):
            path = (path or "/v1") + "/chat/completions"
        object.__setattr__(self, "url", "https://" + parsed.hostname + path)


async def post_json(url: str | CustomChatEndpoint, payload: dict, *, timeout: float,
                    credential: str | None = None) -> dict:
    if type(payload) is not dict:
        raise ProviderError(ProviderProblem.INVALID_RESPONSE)
    return await _request_json(url, payload, timeout=timeout, credential=credential)


async def local_engine_health(port: int, *, timeout: float) -> dict:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid loopback port")
    return await _request_json(f"http://127.0.0.1:{port}/health", None, timeout=timeout)


async def _request_json(url, payload, *, timeout, credential=None):
    custom = type(url) is CustomChatEndpoint
    if custom:
        url = url.url
    target = urlsplit(url)
    if target.username is not None or target.password is not None or target.fragment:
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    if credential is None:
        if custom or target.scheme != "http" or target.hostname != "127.0.0.1":
            raise ProviderError(ProviderProblem.UNAVAILABLE)
    elif (target.scheme != "https" or not valid_bearer(credential)
            or (not custom and url not in (
                "https://api.groq.com/openai/v1/chat/completions",
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
            ) and re.fullmatch(
                r"https://api\.cloudflare\.com/client/v4/accounts/[0-9a-f]{32}/ai/v1/chat/completions",
                url) is None)):
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    pin = ()
    if custom:
        # Do not let curl perform a second resolution after checking the destination.
        try:
            async with asyncio.timeout(3):
                address = await asyncio.to_thread(resolve_public_address, target.hostname,
                                                  family=socket.AF_UNSPEC)
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        except OSError:
            raise ProviderError(ProviderProblem.UNAVAILABLE) from None
        if ":" in address:
            address = "[" + address + "]"
        pin = ("--resolve", f"{target.hostname}:443:{address}")
    root = os.environ.get("SystemRoot")
    if not root:
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    curl = Path(root) / "System32" / "curl.exe"
    if not curl.is_absolute() or not curl.is_file():
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    config = ['header = "Content-Type: application/json"']
    if credential is not None:
        header = ("x-goog-api-key: " if not custom and target.hostname == "generativelanguage.googleapis.com"
                  else "Authorization: Bearer ")
        config.append("header = " + _quoted(header + credential))
    if payload is not None:
        config.append("data-binary = " + _quoted(json.dumps(payload, ensure_ascii=False, allow_nan=False)))
    data = ("\n".join(config) + "\n").encode("utf-8")

    # No shell, user curlrc, proxy, redirect, TLS override or credential in argv.
    # The body and optional key are sent through the child's stdin only.
    process = await asyncio.create_subprocess_exec(
        str(curl), "--disable", "--silent", "--show-error", "--noproxy", "*",
        "--proto", "=" + target.scheme, "--connect-timeout", "3",
        "--max-time", str(timeout), "--max-filesize", "4194304",
        "--include", "--write-out", "\n%{http_code}", *pin, "--config", "-", url,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        output, _ = await process.communicate(data)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    if process.returncode == 28:
        raise ProviderError(ProviderProblem.TIMEOUT)
    if process.returncode in (6, 7, 18, 52, 55, 56):
        raise ProviderError(ProviderProblem.TRANSIENT)
    if process.returncode != 0:
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    raw, separator, status = output.rpartition(b"\n")
    if not separator or len(status) != 3 or not status.isdigit():
        raise ProviderError(ProviderProblem.INVALID_RESPONSE)
    raw, delay = split_http_response(raw, status)
    if status == b"429":
        raise ProviderError(ProviderProblem.RATE_LIMITED, retry_after=delay)
    if status in (b"408", b"500", b"502", b"503", b"504"):
        raise ProviderError(ProviderProblem.TRANSIENT, retry_after=delay)
    if status in (b"401", b"403"):
        raise ProviderError(ProviderProblem.AUTH_REJECTED)
    if status != b"200":
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    try:
        response = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise ProviderError(ProviderProblem.INVALID_RESPONSE) from None
    if type(response) is not dict:
        raise ProviderError(ProviderProblem.INVALID_RESPONSE)
    return response
