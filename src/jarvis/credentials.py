"""Windows user-protected provider credentials, scoped to a trusted profile."""

import ctypes
from ctypes import wintypes
from hashlib import sha256
import os
import sys
import tempfile

from .paths import ProfilePaths
from .request import require_text


class CredentialError(Exception):
    """Safe error without secret or raw system diagnostics."""


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data: bytes):
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _crypt(data: bytes, entropy: bytes, *, decrypt: bool) -> bytes:
    if sys.platform != "win32":
        raise CredentialError("windows_protection_unavailable")
    source, source_buffer = _blob(data)
    scope, scope_buffer = _blob(entropy)
    result = _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.POINTER(_Blob)
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [pointer, ctypes.c_void_p, pointer, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, pointer]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        # UI forbidden, no machine-wide protection.
        if not operation(ctypes.byref(source), None, ctypes.byref(scope),
                         None, None, 1, ctypes.byref(result)):
            raise CredentialError("windows_protection_failed")
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        ctypes.memset(source_buffer, 0, len(data))
        ctypes.memset(scope_buffer, 0, len(entropy))
        if result.pbData:
            ctypes.memset(result.pbData, 0, result.cbData)
            kernel.LocalFree(ctypes.cast(result.pbData, ctypes.c_void_p))


class ProfileSecrets:
    """OS-user DPAPI store; the trusted local adapter supplies the profile."""

    def __init__(self, profile: ProfilePaths):
        if not isinstance(profile, ProfilePaths):
            raise ValueError("trusted profile required")
        self._root = profile.root.resolve()

    def _location(self, provider_id: str):
        require_text(provider_id, "provider id")
        name = sha256(provider_id.encode("utf-8")).hexdigest()
        entropy = sha256(b"jarvis-v3/provider/v1" + bytes(1) +
                         os.path.normcase(str(self._root)).encode("utf-8") +
                         bytes(1) + provider_id.encode("utf-8")).digest()
        return self._root / "secrets" / (name + ".dpapi"), entropy

    def read(self, provider_id: str) -> str | None:
        path, entropy = self._location(provider_id)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            raise CredentialError("credential_read_failed") from None
        try:
            value = _crypt(data, entropy, decrypt=True).decode("utf-8")
            require_text(value, "credential")
            return value
        except (UnicodeError, ValueError):
            raise CredentialError("credential_invalid") from None

    def delete(self, provider_id: str) -> None:
        path, _ = self._location(provider_id)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            raise CredentialError("credential_delete_failed") from None

    def write(self, provider_id: str, secret: str) -> None:
        """Explicit local configuration; no automatic enrollment."""
        require_text(secret, "credential")
        path, entropy = self._location(provider_id)
        encrypted = _crypt(secret.encode("utf-8"), entropy, decrypt=False)
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
                temporary = file.name
                file.write(encrypted)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
            temporary = None
        except OSError:
            raise CredentialError("credential_write_failed") from None
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
