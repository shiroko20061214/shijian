"""Remember only a connection explicitly saved by this app's Windows user."""
import ctypes
from ctypes import wintypes as w

TARGET = "Shijian/OneBot/localhost"


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR), ("Comment", w.LPWSTR),
        ("LastWritten", w.FILETIME), ("CredentialBlobSize", w.DWORD), ("CredentialBlob", ctypes.c_void_p),
        ("Persist", w.DWORD), ("AttributeCount", w.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR),
    ]


def _api():
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    api.CredWriteW.argtypes = (ctypes.POINTER(Credential), w.DWORD)
    api.CredReadW.argtypes = (w.LPCWSTR,w.DWORD,w.DWORD,ctypes.POINTER(ctypes.POINTER(Credential)))
    api.CredFree.argtypes = (ctypes.c_void_p,)
    api.CredDeleteW.argtypes = (w.LPCWSTR,w.DWORD,w.DWORD)
    return api


def remember(port, token):
    blob = token.encode("utf-16-le")
    buf = ctypes.create_string_buffer(blob)
    cred = Credential(Type=1,TargetName=TARGET,UserName=str(port),Persist=2,
                      CredentialBlobSize=len(blob),CredentialBlob=ctypes.cast(buf,ctypes.c_void_p))
    if not _api().CredWriteW(ctypes.byref(cred),0):
        raise ctypes.WinError(ctypes.get_last_error())


def saved():
    addr = ctypes.POINTER(Credential)()
    api = _api()
    if not api.CredReadW(TARGET,1,0,ctypes.byref(addr)):
        return None
    try:
        c = addr.contents
        return int(c.UserName), ctypes.string_at(c.CredentialBlob,c.CredentialBlobSize).decode("utf-16-le")
    finally:
        api.CredFree(addr)


def forget():
    if not _api().CredDeleteW(TARGET,1,0) and ctypes.get_last_error()!=1168:
        raise ctypes.WinError(ctypes.get_last_error())

