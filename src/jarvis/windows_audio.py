"""Windows Core Audio endpoint access on a worker thread, using the SDK COM ABI."""

import ctypes as ct
from contextlib import ExitStack
from uuid import UUID


def _guid(text):
    return (ct.c_ubyte * 16).from_buffer_copy(UUID(text).bytes_le)


_ENUMERATOR = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_ENUMERATOR = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_VOLUME = _guid("5CDF2C82-841E-4546-9722-0CF74078229A")
_POINTER = ct.c_void_p


def _method(obj, index, *types):
    """Indices include IUnknown's three methods. HRESULT failures raise OSError."""
    if not obj.value:
        raise OSError("missing COM interface")
    table = ct.cast(obj, ct.POINTER(ct.POINTER(_POINTER))).contents
    result = ct.c_ulong if index == 2 else ct.HRESULT
    return ct.WINFUNCTYPE(result, _POINTER, *types)(table[index])


def endpoint(*, expected=None, level=None):
    """Default multimedia render endpoint only. Never toggle mute or change roles."""
    ole = ct.OleDLL("ole32")
    cleanup = ct.WinDLL("ole32")
    with ExitStack() as stack:
        ole.CoInitializeEx(None, 0)
        stack.callback(cleanup.CoUninitialize)
        enum, device, volume = _POINTER(), _POINTER(), _POINTER()
        ole.CoCreateInstance(_ENUMERATOR, None, 1, _IID_ENUMERATOR, ct.byref(enum))
        stack.callback(_method(enum, 2), enum)
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender, eMultimedia)
        _method(enum, 4, ct.c_int, ct.c_int, _POINTER)(enum, 0, 1, ct.byref(device))
        stack.callback(_method(device, 2), device)
        identifier = ct.c_wchar_p()
        _method(device, 5, _POINTER)(device, ct.byref(identifier))  # IMMDevice::GetId
        stack.callback(cleanup.CoTaskMemFree, identifier)
        target = identifier.value
        if not target or (level is not None and expected != target):
            raise OSError("endpoint changed")
        # IMMDevice::Activate(IAudioEndpointVolume, CLSCTX_ALL)
        _method(device, 3, _POINTER, ct.c_ulong, _POINTER, _POINTER)(
            device, _IID_VOLUME, 23, None, ct.byref(volume))
        stack.callback(_method(volume, 2), volume)
        if level is not None:
            _method(volume, 7, ct.c_float, _POINTER)(volume, level / 100, None)
            return
        scalar = ct.c_float(float("nan"))
        _method(volume, 9, _POINTER)(volume, ct.byref(scalar))
        if not 0 <= scalar.value <= 1:
            raise ValueError("invalid volume")
        return target, round(100 * scalar.value)
