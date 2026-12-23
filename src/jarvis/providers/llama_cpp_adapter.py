"""Installed GGUF selection and offline Windows llama.cpp, using the same Scheduler lease."""

import asyncio
import ctypes
from dataclasses import dataclass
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
from time import monotonic

from jarvis.providers.provider import ModelAccess, ModelUsage, OutputMode, ProviderError, ProviderProblem, validated_reply
from jarvis.providers.provider_http import local_engine_health

_MIB = 1 << 20
_BUILD = "aa16847d7"
_COMMON_FLAGS = ("-fit", "off", "-c", "4096", "-np", "1", "-b", "512", "-ub", "512",
                 "-ctk", "f16", "-ctv", "f16")
_CUDA_FLAGS = (*_COMMON_FLAGS, "-ngl", "99", "-fa", "on", "--device", "CUDA0")
_CPU_FLAGS = (*_COMMON_FLAGS, "-ngl", "0", "--device", "none")


@dataclass(frozen=True, slots=True)
class LocalModel:
    model_id: str
    path: Path
    size: int
    expected_sha: str | None = None
    mtime_ns: int | None = None


@dataclass(frozen=True, slots=True)
class LocalSelection:
    model: LocalModel
    cpu_only: bool
    cpu_threads: int = 1


def _local_path(path):
    if not path.is_absolute():
        return False
    if os.name == "nt":
        # Never traverse a UNC or mapped network drive as a private model store.
        try:
            drive_type = ctypes.windll.kernel32.GetDriveTypeW
            drive_type.argtypes = [ctypes.c_wchar_p]
            drive_type.restype = ctypes.c_uint
            return drive_type(path.anchor) in (2, 3)  # removable, fixed
        except (OSError, AttributeError):
            return False
    return True


def discover_local_models(*, home=None, environ=None, deadline=None):
    """Inspect installed files, never contact a daemon, registry or download endpoint."""
    home = Path.home() if home is None else home
    env = os.environ if environ is None else environ
    found = {}
    preferred = None
    def check_deadline():
        if deadline is not None and monotonic() >= deadline:
            raise ProviderError(ProviderProblem.TIMEOUT)

    def add(path, *, root=None, model_id=None, expected_sha=None, expected_size=None):
        try:
            if not _local_path(path) or not path.is_file():
                return
            path = path.resolve(strict=True)
            if not _local_path(path):
                return
            if "mmproj" in path.name.casefold() or re.search(r"-\d{5}-of-\d{5}\.gguf$", path.name, re.I):
                return
            if root is not None and not path.is_relative_to(root):
                return
            stat = path.stat()
            size = stat.st_size
            if size <= 4 or (expected_size is not None and size != expected_size):
                return
            with path.open("rb") as stream:
                if stream.read(4) != b"GGUF":
                    return
            if model_id is None:
                stem = re.sub(r"[^a-zA-Z0-9._-]", "_", path.stem)[:80]
                suffix = hashlib.sha256(os.fsencode(path)).hexdigest()[:12]
                model_id = f"gguf:{stem}:{suffix}"
            # Preserve distinct installed manifest tags even if they share weights.
            if expected_sha:
                for key, previous in tuple(found.items()):
                    if previous.path == path and previous.expected_sha is None:
                        del found[key]
            elif any(item.path == path and item.expected_sha for item in found.values()):
                return path
            found[(path, model_id)] = LocalModel(model_id, path, size, expected_sha, stat.st_mtime_ns)
            return path
        except (OSError, RuntimeError, ValueError):
            return

    explicit = env.get("JARVIS_LLAMA_MODEL")
    if explicit:
        preferred = add(Path(explicit))
    roots = [home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models"]
    roots.extend(Path(path) for path in env.get("JARVIS_LLAMA_MODELS", "").split(os.pathsep) if path)
    for directory in roots:
        try:
            if not _local_path(directory) or not directory.is_dir():
                continue
            directory = directory.resolve(strict=True)
            if not _local_path(directory):
                continue
            for path in directory.rglob("*"):
                check_deadline()
                if path.suffix.casefold() == ".gguf":
                    add(path, root=directory)
        except (OSError, RuntimeError, ValueError):
            continue

    ollama = Path(env.get("OLLAMA_MODELS") or home / ".ollama" / "models")
    try:
        if _local_path(ollama) and ollama.is_dir():
            manifests = (ollama / "manifests").resolve(strict=True)
            blobs = (ollama / "blobs").resolve(strict=True)
            if not _local_path(manifests) or not _local_path(blobs):
                raise ValueError("non-local model store")
            for manifest in manifests.rglob("*"):
                check_deadline()
                try:
                    if (not manifest.is_file() or not manifest.resolve().is_relative_to(manifests)
                            or manifest.stat().st_size > 1024 * 1024):
                        continue
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    layers = data["layers"]
                    weights = [layer for layer in layers if layer.get("mediaType") ==
                               "application/vnd.ollama.image.model"]
                    if len(weights) != 1 or any(layer.get("mediaType") in (
                            "application/vnd.ollama.image.adapter", "application/vnd.ollama.image.projector")
                            for layer in layers):
                        continue
                    layer = weights[0]
                    digest = layer.get("digest")
                    size = layer.get("size")
                    if (type(digest) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
                            or type(size) is not int or size <= 4):
                        continue
                    parts = manifest.relative_to(manifests).parts
                    if len(parts) < 4 or any(not re.fullmatch(r"[a-zA-Z0-9._-]+", piece) for piece in parts):
                        continue
                    name = "/".join(parts[2:-1]) if parts[:2] == ("registry.ollama.ai", "library") else "/".join(parts[:-1])
                    model_id = f"{name}:{parts[-1]}"
                    add(blobs / digest.replace(":", "-"), root=blobs, model_id=model_id,
                        expected_sha=digest[7:], expected_size=size)
                except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                    continue
    except (OSError, RuntimeError, ValueError):
        pass
    # Explicitly nominated path first; otherwise largest fitting file first. Size
    # is only a deterministic preference, not a claim about intelligence/quality.
    return tuple(sorted(found.values(), key=lambda item: (
        item.path != preferred, -item.size, item.model_id, str(item.path))))


def _same_candidate(candidate, fingerprint):
    return (fingerprint[0] == candidate.size
            and (candidate.mtime_ns is None or fingerprint[1] == candidate.mtime_ns))


def measure_candidate(candidate, *, cpu_only, cpu_threads=1, deadline=None):
    fitter, server, model, env = _runtime(candidate.path)
    fingerprint, budget = _measure(fitter, server, model, env, cpu_only=cpu_only,
                                   cpu_threads=cpu_threads, deadline=deadline)
    if not _same_candidate(candidate, fingerprint):
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    # Expensive Ollama digest is checked only once a candidate fits, before selection.
    return budget


def select_local_model(snapshot, *, model_id=None):
    deadline = monotonic() + 45
    candidates = discover_local_models(deadline=deadline)
    if model_id is not None:
        candidates = tuple(model for model in candidates if model.model_id == model_id)
        if len(candidates) != 1:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
    if not candidates:
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    if snapshot.ram_available_bytes is None or (snapshot.cpu_available_millicores or 0) < 1000:
        raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
    cpu_threads = max(1, min(os.cpu_count() or 1, snapshot.cpu_available_millicores // 1000))
    modes = (False, True) if ((snapshot.vram_available_bytes or 0) > 0 and
                             (snapshot.gpu_available_millicores or 0) >= 10) else (True,)
    for cpu_only in modes:
        seen_paths = set()
        for candidate in candidates:
            if candidate.path in seen_paths:
                continue
            seen_paths.add(candidate.path)
            if monotonic() >= deadline:
                raise ProviderError(ProviderProblem.TIMEOUT)
            if candidate.size >= snapshot.ram_available_bytes:
                continue
            threads = cpu_threads
            try:
                ram, vram = measure_candidate(candidate, cpu_only=cpu_only,
                                              cpu_threads=threads, deadline=deadline)
                if not (ram <= snapshot.ram_available_bytes and (cpu_only and vram == 0
                        or not cpu_only and 0 < vram <= snapshot.vram_available_bytes)):
                    continue
                if candidate.expected_sha and not _same_candidate(candidate, _fingerprint(
                        candidate.path, candidate.expected_sha, deadline=deadline)):
                    continue
                return LocalSelection(candidate, cpu_only, threads)
            except (ProviderError, OSError, subprocess.SubprocessError, KeyError):
                continue
    raise ProviderError(ProviderProblem.LOCAL_CAPACITY)


def memory_demand(report, model_bytes, *, cpu_only=False):
    """Reserve weights mapped by Windows as well as the engine's allocations."""
    if type(model_bytes) is not int or model_bytes <= 0 or len(report) > 1024:
        raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
    rows = {}
    for line in report.splitlines():
        row = re.fullmatch(r"(CUDA0|Host)[ \t]+(\d{1,8})[ \t]+(\d{1,8})[ \t]+(\d{1,8})[ \t]*", line)
        if not row or row[1] in rows:
            raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
        rows[row[1]] = tuple(map(int, row.groups()[1:]))
    if cpu_only:
        if rows.keys() != {"Host"} or min(rows["Host"]) <= 0:
            raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
        return model_bytes + (sum(rows["Host"]) + 3 + 1024) * _MIB, 0
    if rows.keys() != {"CUDA0", "Host"} or min(rows["CUDA0"]) <= 0 or rows["Host"][2] <= 0:
        raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
    # Three rounding units for the components, plus driver/mapping overhead.
    # These are additional reservations for this pinned build, not machine caps.
    return (model_bytes + (sum(rows["Host"]) + 3 + 1024) * _MIB,
            (sum(rows["CUDA0"]) + 3 + 512) * _MIB)


def _runtime(model):
    root = Path(os.environ.get("JARVIS_LLAMA_HOME", ""))
    if os.name != "nt" or not _local_path(root) or not _local_path(model):
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    fitter, server = (root / name for name in ("llama-fit-params.exe", "llama-server.exe"))
    if not all(path.is_file() and _local_path(path.resolve(strict=True)) for path in (fitter, server, model)):
        raise ProviderError(ProviderProblem.UNAVAILABLE)
    # Do not inherit engine/placement options from another local runtime.
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("LLAMA_", "GGML_", "CUDA_", "NVIDIA_", "HIP_", "ROCR_"))}
    env["PATH"] = str(root) + os.pathsep + os.path.join(os.environ["SystemRoot"], "System32")
    return fitter, server, model, env


def _fingerprint(model, expected_sha=None, *, deadline=None):
    stat = model.stat()
    with model.open("rb") as stream:
        if stream.read(4) != b"GGUF":
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        if expected_sha is not None:
            stream.seek(0)
            digest = hashlib.sha256()
            while chunk := stream.read(1024 * 1024):
                if deadline is not None and monotonic() >= deadline:
                    raise ProviderError(ProviderProblem.TIMEOUT)
                digest.update(chunk)
            if digest.hexdigest() != expected_sha:
                raise ProviderError(ProviderProblem.UNAVAILABLE)
    return stat.st_size, stat.st_mtime_ns


def _flags(cpu_only, cpu_threads):
    base = _CPU_FLAGS if cpu_only else _CUDA_FLAGS
    return (*base, "--threads", str(cpu_threads), "--threads-batch", str(cpu_threads))


def _measure(fitter, server, model, env, *, cpu_only=False, expected_sha=None, cpu_threads=1, deadline=None):
    fingerprint = _fingerprint(model, expected_sha, deadline=deadline)
    def run(exe, *args):
        timeout = 15 if deadline is None else min(15, deadline - monotonic())
        if timeout <= 0:
            raise ProviderError(ProviderProblem.TIMEOUT)
        return subprocess.run([str(exe), *args], env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    for exe in (fitter, server):
        ver = run(exe, "--version")
        if not re.search(rf"\bcommit {_BUILD}\b", ver.stdout + ver.stderr):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
    flags = _flags(cpu_only, cpu_threads)
    out = run(fitter, "-m", str(model), *flags, "-fitp", "on")
    return fingerprint, memory_demand(out.stdout.strip(), fingerprint[0], cpu_only=cpu_only)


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


def _post_owned(process, port, payload, key):
    """No application bytes leave before the connected peer is verified."""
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
        connection.request("POST", "/v1/chat/completions",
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


async def _request_owned(process, port, payload, key):
    return await asyncio.to_thread(_post_owned, process, port, payload, key)


def _stop(process):
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            if process.poll() is None:
                raise
    process.wait(timeout=10)


class LlamaCppAdapter:
    def __init__(self, selection, admission=None):
        self._selection = selection
        self._admission = admission

    def with_admission(self, admission):
        return LlamaCppAdapter(self._selection, admission)

    async def generate(self, route, call, *, credential):
        selected = self._selection
        if (route.provider_id != "llama.cpp" or route.model_id != selected.model.model_id
                or route.access is not ModelAccess.LOCAL or credential is not None
                or self._admission is None):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        process = release = None
        key = secrets.token_hex(32)
        try:
            async with asyncio.timeout(90):
                fitter, server, model, env = _runtime(selected.model.path)
                fingerprint, budget = await asyncio.to_thread(_measure, fitter, server, model, env,
                    cpu_only=selected.cpu_only, expected_sha=selected.model.expected_sha,
                    cpu_threads=selected.cpu_threads, deadline=monotonic() + 45)
                if not _same_candidate(selected.model, fingerprint):
                    raise ProviderError(ProviderProblem.UNAVAILABLE)
                admission = await self._admission(call.request, 90, working_bytes=budget,
                                                  cpu_threads=selected.cpu_threads)
                if admission is None:
                    raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
                release = admission.release
                if admission.cpu_threads != selected.cpu_threads:
                    measured, actual_budget = await asyncio.to_thread(
                        _measure, fitter, server, model, env, cpu_only=selected.cpu_only,
                        cpu_threads=admission.cpu_threads, deadline=monotonic() + 15)
                    if measured != fingerprint:
                        raise ProviderError(ProviderProblem.UNAVAILABLE)
                    if any(actual > reserved for actual, reserved in zip(actual_budget, budget)):
                        raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
                stat = model.stat()
                if (stat.st_size, stat.st_mtime_ns) != fingerprint:
                    raise ProviderError(ProviderProblem.UNAVAILABLE)
                with socket.socket() as reserved:
                    reserved.bind(("127.0.0.1", 0))
                    port = reserved.getsockname()[1]
                flags = _flags(selected.cpu_only, admission.cpu_threads)
                process = subprocess.Popen([str(server), "-m", str(model), *flags, "--offline",
                    "--host", "127.0.0.1", "--port", str(port), "--no-webui", "--no-context-shift",
                    "--alias", route.model_id, "--api-key", key], env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                await self._ready(process, port)
                payload = {"model": route.model_id, "messages": [{"role": m.role.value, "content": m.text}
                           for m in call.messages], "stream": False}
                if call.output is OutputMode.JSON:
                    payload["response_format"] = {"type": "json_object"}
                result = await _request_owned(process, port, payload, key)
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
