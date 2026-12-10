"""Single cancellable JSON transport using the Windows system HTTP client."""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from .provider import ProviderError, ProviderProblem


def valid_bearer(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9._~+/\-=]{1,2048}", value) is not None


def _quoted(value: str) -> str:
    # Curl config syntax: keep one quoted option per line. JSON already
    # escapes control characters; do not allow config option injection.
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


async def post_json(url: str, payload: dict, *, timeout: float,
                    credential: str | None = None) -> dict:
    target = urlsplit(url)
    if target.username is not None or target.password is not None or target.fragment:
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    if credential is None:
        if target.scheme != "http" or target.hostname != "127.0.0.1":
            raise ProviderError(ProviderProblem.UNAVAILABLE)
    elif target.scheme != "https" or not target.hostname or not valid_bearer(credential):
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    root = os.environ.get("SystemRoot")
    if not root:
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    curl = Path(root) / "System32" / "curl.exe"
    if not curl.is_absolute() or not curl.is_file():
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    config = ['header = "Content-Type: application/json"']
    if credential is not None:
        config.append("header = " + _quoted("Authorization: Bearer " + credential))
    config.append("data-binary = " + _quoted(body))
    data = ("\n".join(config) + "\n").encode("utf-8")

    # No shell, user curlrc, proxy, redirect, TLS override or credential in argv.
    # The body and optional key are sent through the child's stdin only.
    process = await asyncio.create_subprocess_exec(
        str(curl), "--disable", "--silent", "--show-error", "--noproxy", "*",
        "--proto", "=" + target.scheme, "--connect-timeout", "3",
        "--max-time", str(timeout), "--max-filesize", "4194304",
        "--write-out", "\n%{http_code}", "--config", "-", url,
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
    if process.returncode != 0:
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    raw, separator, status = output.rpartition(b"\n")
    if not separator or len(status) != 3 or not status.isdigit():
        raise ProviderError(ProviderProblem.INVALID_RESPONSE)
    if status == b"429":
        raise ProviderError(ProviderProblem.RATE_LIMITED)
    if status != b"200":
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    try:
        response = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise ProviderError(ProviderProblem.INVALID_RESPONSE) from None
    if type(response) is not dict:
        raise ProviderError(ProviderProblem.INVALID_RESPONSE)
    return response
