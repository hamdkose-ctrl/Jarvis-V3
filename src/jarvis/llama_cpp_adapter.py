"""One explicit, offline Windows llama.cpp route with a shared Scheduler lease."""

import asyncio
import ctypes
import hashlib
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess

from .provider import ModelAccess, ModelUsage, OutputMode, ProviderError, ProviderProblem, validated_reply
from .provider_http import local_engine_health, post_json

_MIB = 1 << 20
_BUILD = "aa16847d7"
MODEL = "qwen2.5-coder:7b"
_MODEL_SHA = "60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463"
_FLAGS = ("-fit", "off", "-c", "4096", "-np", "1", "-b", "512", "-ub", "512",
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


def _owns_loopback(port, pid):
    """Verify Windows' owning PID before sending any prompt over loopback."""
    query = ctypes.windll.iphlpapi.GetExtendedTcpTable
    size = ctypes.c_ulong()
    if query(None, ctypes.byref(size), False, socket.AF_INET, 3, 0) != 122:
        return False
    table = ctypes.create_string_buffer(size.value)
    if query(table, ctypes.byref(size), False, socket.AF_INET, 3, 0) != 0:
        return False
    if size.value < 4:
        return False
    count, = struct.unpack_from("<I", table)
    end = 4 + count * 24
    if end > size.value:
        return False
    data = table.raw[4:end]
    return any(state == 2 and socket.ntohl(address) == 0x7f000001
               and socket.ntohs(local_port & 0xffff) == port and owner == pid
               for state, address, local_port, _, _, owner in struct.iter_unpack("<6I", data))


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
                if not _owns_loopback(port, process.pid):
                    raise ProviderError(ProviderProblem.UNAVAILABLE)
                result = await post_json(f"http://127.0.0.1:{port}/v1/chat/completions",
                                         payload, timeout=60, local_credential=key)
                return self._result(route, call, result)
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
    def _result(route, call, result):
        choices, usage = result.get("choices"), result.get("usage")
        if (type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict
                or choices[0].get("finish_reason") != "stop" or type(usage) is not dict):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        message = choices[0].get("message")
        if type(message) is not dict or message.get("role") != "assistant" or message.get("tool_calls"):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        return validated_reply(route, call, result.get("model"), message.get("content"),
                               usage=ModelUsage.reported(input_tokens=usage.get("prompt_tokens"),
                                                         output_tokens=usage.get("completion_tokens")))
