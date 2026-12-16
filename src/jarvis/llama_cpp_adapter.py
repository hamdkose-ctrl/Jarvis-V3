"""One explicit, offline Windows llama.cpp route with a shared Scheduler lease."""

import asyncio
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess

from .provider import (ModelAccess, ModelClass, ModelUsage, OutputMode, ProviderError,
                       ProviderProblem, validated_reply)
from .provider_http import local_engine_health

_MIB = 1 << 20
_BUILD = "aa16847d7"
MODEL = "qwen2.5-coder:7b"
_MODEL_SHA = "60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463"
_CONTEXT_TOKENS = 4096
# Reserve room for a structured research answer, not a whole-task limit.
_RESEARCH_MIN_OUTPUT = 1024
_CHAT_PATH = "/v1/chat/completions"
_COUNT_PATH = "/v1/chat/completions/input_tokens"
_FLAGS = ("-fit", "off", "-c", str(_CONTEXT_TOKENS), "-np", "1", "-b", "512", "-ub", "512",
          "-ngl", "99", "-ctk", "f16", "-ctv", "f16", "-fa", "on", "--device", "CUDA0")


def memory_demand(report, model_bytes):
    """Reserve weights mapped by Windows as well as the engine's allocations."""
    if type(model_bytes) is not int or model_bytes <= 0 or len(report) > 1024:
        raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
    rows = {}
    for line in report.splitlines():
        row = re.fullmatch(r"(CUDA0|Host)[ \t]+(\d{1,8})[ \t]+(\d{1,8})[ \t]+(\d{1,8})[ \t]*", line)
        if not row or row[1] in rows:
            raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
        rows[row[1]] = tuple(map(int, row.groups()[1:]))
    if rows.keys() != {"CUDA0", "Host"} or min(rows["CUDA0"]) <= 0 or rows["Host"][2] <= 0:
        raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
    # Three rounding units for the components, plus driver/mapping overhead.
    # These are additional reservations for this pinned build, not machine caps.
    return (model_bytes + (sum(rows["Host"]) + 3 + 1024) * _MIB,
            (sum(rows["CUDA0"]) + 3 + 512) * _MIB)


def _runtime():
    root = Path(os.environ.get("JARVIS_LLAMA_HOME", ""))
    model = Path(os.environ.get("JARVIS_LLAMA_MODEL", ""))
    if os.name != "nt" or not root.is_absolute() or not model.is_absolute():
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    fitter, server = (root / name for name in ("llama-fit-params.exe", "llama-server.exe"))
    if not all(path.is_file() for path in (fitter, server, model)):
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    # Do not inherit engine/placement options from another local runtime.
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("LLAMA_", "GGML_", "CUDA_", "NVIDIA_", "HIP_", "ROCR_"))}
    env["PATH"] = str(root) + os.pathsep + os.path.join(os.environ["SystemRoot"], "System32")
    return fitter, server, model, env


def _fingerprint(model):
    stat = model.stat()
    with model.open("rb") as stream:
        if stream.read(4) != b"GGUF":
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != _MODEL_SHA:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
    return stat.st_size, stat.st_mtime_ns


def _measure(fitter, server, model, env):
    fingerprint = _fingerprint(model)
    def run(exe, *args):
        return subprocess.run([str(exe), *args], env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=15,
                              check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    for exe in (fitter, server):
        ver = run(exe, "--version")
        if not re.search(rf"\bcommit {_BUILD}\b", ver.stdout + ver.stderr):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
    out = run(fitter, "-m", str(model), *_FLAGS, "-fitp", "on")
    return fingerprint, memory_demand(out.stdout.strip(), fingerprint[0])


def _owns_loopback(port, pid, peer_port=None):
    """Verify the Windows listening or exact established server-side TCP row."""
    query = ctypes.windll.iphlpapi.GetExtendedTcpTable
    size = ctypes.c_ulong()
    table_kind = 3 if peer_port is None else 5  # OWNER_PID_LISTENER / OWNER_PID_ALL
    if query(None, ctypes.byref(size), False, socket.AF_INET, table_kind, 0) != 122:
        return False
    table = ctypes.create_string_buffer(size.value)
    if query(table, ctypes.byref(size), False, socket.AF_INET, table_kind, 0) != 0 or size.value < 4:
        return False
    count, = struct.unpack_from("<I", table)
    end = 4 + count * 24
    if end > size.value:
        return False
    loopback = 0x7f000001
    for state, local, local_port, remote, remote_port, owner in struct.iter_unpack("<6I", table.raw[4:end]):
        if (owner != pid or socket.ntohl(local) != loopback
                or socket.ntohs(local_port & 0xffff) != port):
            continue
        if peer_port is None and state == 2:
            return True
        if (peer_port is not None and state == 5 and socket.ntohl(remote) == loopback
                and socket.ntohs(remote_port & 0xffff) == peer_port):
            return True
    return False


def _post_owned(process, port, payload, key, *, endpoint=_CHAT_PATH):
    """No application bytes leave before the connected peer is verified."""
    if endpoint not in (_CHAT_PATH, _COUNT_PATH):
        raise ValueError("unsupported local model endpoint")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        connection.connect()
        address, client_port = connection.sock.getsockname()
        if (address != "127.0.0.1" or connection.sock.getpeername() != ("127.0.0.1", port)
                or process.poll() is not None or not _owns_loopback(port, process.pid, client_port)
                or process.poll() is not None):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        # Fail closed if this socket disappears: never connect a second time.
        connection.auto_open = False
        connection.request("POST", endpoint,
                           body=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                           headers={"Content-Type": "application/json", "Connection": "close",
                                    "Authorization": "Bearer " + key})
        response = connection.getresponse()
        if response.status != 200:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        limit = 4 * 1024 * 1024
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        try:
            result = json.loads(raw)
        except (ValueError, RecursionError):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE) from None
        if type(result) is not dict:
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        return result
    except http.client.HTTPException:
        raise ProviderError(ProviderProblem.UNAVAILABLE) from None
    finally:
        connection.close()


async def _request_owned(process, port, payload, key, *, endpoint=_CHAT_PATH):
    return await asyncio.to_thread(_post_owned, process, port, payload, key, endpoint=endpoint)


async def _research_output_budget(process, port, payload, key):
    """Count the actual chat template in the same pinned, loaded local engine.

    No character-to-token guess, extra model load or silent source truncation.
    The pinned server's input_tokens endpoint uses the same chat parser and
    tokenizer as generation. Leave one context position as a safety margin.
    """
    counted = await _request_owned(process, port, payload, key, endpoint=_COUNT_PATH)
    tokens = counted.get("input_tokens")
    if (counted.get("object") != "response.input_tokens"
            or type(tokens) is not int or tokens <= 0):
        raise ProviderError(ProviderProblem.INVALID_RESPONSE)
    remaining = _CONTEXT_TOKENS - tokens - 1
    if remaining < _RESEARCH_MIN_OUTPUT:
        raise ProviderError(ProviderProblem.CONTEXT_LIMIT)
    return tokens, remaining


def _stop(process):
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            if process.poll() is None:
                raise
    process.wait(timeout=10)


class LlamaCppAdapter:
    def __init__(self, admission=None):
        self._admission = admission

    def with_admission(self, admission):
        return LlamaCppAdapter(admission)

    async def generate(self, route, call, *, credential):
        if (route.provider_id != "llama.cpp" or route.model_id != MODEL
                or route.access is not ModelAccess.LOCAL or credential is not None
                or self._admission is None):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        process = release = None
        key = secrets.token_hex(32)
        try:
            async with asyncio.timeout(90):
                fitter, server, model, env = _runtime()
                fingerprint, budget = await asyncio.to_thread(_measure, fitter, server, model, env)
                release = await self._admission(call.request, 90, working_bytes=budget)
                if not callable(release):
                    raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
                stat = model.stat()
                if (stat.st_size, stat.st_mtime_ns) != fingerprint:
                    raise ProviderError(ProviderProblem.UNAVAILABLE)
                with socket.socket() as reserved:
                    reserved.bind(("127.0.0.1", 0))
                    port = reserved.getsockname()[1]
                process = subprocess.Popen([str(server), "-m", str(model), *_FLAGS, "--offline",
                    "--host", "127.0.0.1", "--port", str(port), "--no-webui", "--no-context-shift",
                    "--alias", MODEL, "--api-key", key], env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                await self._ready(process, port)
                payload = {"model": MODEL, "messages": [{"role": m.role.value, "content": m.text}
                           for m in call.messages], "stream": False}
                if call.output is OutputMode.JSON:
                    payload["response_format"] = {"type": "json_object"}
                budget = None
                if call.task_class is ModelClass.RESEARCH:
                    budget = await _research_output_budget(process, port, payload, key)
                    payload = dict(payload, max_tokens=budget[1])
                result = await _request_owned(process, port, payload, key)
                return self._result(route, call, result, research_budget=budget)
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        except (OSError, subprocess.SubprocessError, KeyError):
            raise ProviderError(ProviderProblem.UNAVAILABLE) from None
        finally:
            if callable(release):
                if process is None:
                    release()
                else:
                    async def reap():
                        try:
                            await asyncio.to_thread(_stop, process)
                        except (OSError, subprocess.SubprocessError):
                            raise ProviderError(ProviderProblem.UNAVAILABLE) from None
                        release()
                    cleanup = asyncio.create_task(reap())
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        await cleanup
                        raise

    async def _ready(self, process, port):
        async with asyncio.timeout(35):
            while process.poll() is None:
                if _owns_loopback(port, process.pid):
                    try:
                        if (await local_engine_health(port, timeout=2)).get("status") == "ok":
                            return
                    except ProviderError:
                        pass  # Health only: no user prompt or second load on startup.
                await asyncio.sleep(.1)
        raise ProviderError(ProviderProblem.UNAVAILABLE)

    @staticmethod
    def _result(route, call, result, *, research_budget=None):
        choices, usage = result.get("choices"), result.get("usage")
        if (type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict
                or choices[0].get("finish_reason") != "stop" or type(usage) is not dict):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        if call.task_class is ModelClass.RESEARCH:
            # This pinned engine reports the actual task input and decoded token
            # counts. Never accept a draft whose generation disagrees with the
            # same-process preflight, or exceeded its admitted output budget.
            if research_budget is None:
                raise ProviderError(ProviderProblem.INVALID_RESPONSE)
            expected_input, max_output = research_budget
            actual_input = usage.get("prompt_tokens")
            actual_output = usage.get("completion_tokens")
            if (type(actual_input) is not int or actual_input != expected_input
                    or type(actual_output) is not int or not 0 < actual_output <= max_output
                    or type(usage.get("total_tokens")) is not int
                    or usage["total_tokens"] != actual_input + actual_output):
                raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        message = choices[0].get("message")
        if type(message) is not dict or message.get("role") != "assistant" or message.get("tool_calls"):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        return validated_reply(route, call, result.get("model"), message.get("content"),
                               usage=ModelUsage.reported(input_tokens=usage.get("prompt_tokens"),
                                                         output_tokens=usage.get("completion_tokens")))
