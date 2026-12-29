"""Per-user encrypted storage for the OpenRouter API key, using Windows DPAPI.

The saved file can be decrypted only by the same Windows user on the same machine, so copying it to another
computer or reading it as another user yields nothing. It is NOT protection against malware running as you:
anything running as you can ask DPAPI to decrypt it. The key is never logged and never returned by the API.

Precedence used by the programs: key typed in the UI for this session > saved key > OPENROUTER_API_KEY.
"""
import ctypes
import os
import re
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent


def default_key_file(environ=None):
    """In the user's profile, never inside the project folder: project folders get zipped, copied and committed."""
    env = environ if environ is not None else os.environ
    local = env.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / "AppData" / "Local"
    return root / "ReflexMesh" / "openrouter.key.dpapi"


KEY_FILE = default_key_file()
ENTROPY = b"ReflexMesh agent key v1"
CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_crypt32.CryptProtectData.argtypes = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB),
                                      ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
_crypt32.CryptProtectData.restype = wintypes.BOOL
_crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB),
                                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
_crypt32.CryptUnprotectData.restype = wintypes.BOOL
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]


def _blob(data):
    buffer = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))), buffer


def _take(out):
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(out.pbData)


def protect(data: bytes) -> bytes:
    source, keep1 = _blob(data)
    entropy, keep2 = _blob(ENTROPY)
    out = DATA_BLOB()
    if not _crypt32.CryptProtectData(ctypes.byref(source), "ReflexMesh API key", ctypes.byref(entropy), None, None,
                                     CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    return _take(out)


def unprotect(blob: bytes) -> bytes:
    source, keep1 = _blob(blob)
    entropy, keep2 = _blob(ENTROPY)
    out = DATA_BLOB()
    if not _crypt32.CryptUnprotectData(ctypes.byref(source), None, ctypes.byref(entropy), None, None,
                                       CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    return _take(out)


def format_problem(key):
    """None when the text can be a key, else a short human reason. Does not judge whether it is valid."""
    if not key or not key.strip():
        return "ключ пустой"
    if key != key.strip() or re.search(r"\s", key):
        return "в ключе есть пробелы или переносы строк (скопировался лишний текст?)"
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        return "ключ должен состоять из обычных ASCII-символов"
    if not 16 <= len(key) <= 400:
        return "ключ слишком короткий или слишком длинный"
    return None


def save(key):
    problem = format_problem(key)
    if problem:
        raise ValueError(problem)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = KEY_FILE.with_suffix(".tmp")
    temporary.write_bytes(protect(key.encode("ascii")))
    os.replace(temporary, KEY_FILE)


def load():
    """The saved key, or None if there is none or it cannot be decrypted here. Never raises."""
    try:
        return unprotect(KEY_FILE.read_bytes()).decode("ascii") or None
    except Exception:
        return None


def delete():
    try:
        KEY_FILE.unlink()
    except FileNotFoundError:
        pass


def resolve(environ=None):
    """(key, source) for programs without a session key: saved file first, then the environment."""
    saved = load()
    if saved:
        return saved, "saved"
    env = ((environ if environ is not None else os.environ).get("OPENROUTER_API_KEY") or "").strip()
    return (env, "env") if env else ("", "none")


def tail(key):
    return "…" + key[-4:] if key and len(key) >= 12 else ""


_available = None


def available():
    """(True, "") when this Windows session can encrypt with DPAPI, else (False, reason).

    A network logon such as an SSH session has no password-derived master key, so DPAPI answers
    "access denied" there; a normal interactive session works. Checked once and cached.
    """
    global _available
    if _available is None:
        try:
            _available = (True, "") if unprotect(protect(b"probe")) == b"probe" else (False, "unexpected result")
        except OSError as exc:
            _available = (False, f"Windows error {exc.args[0]}")
    return _available


def selftest():
    """Run this in your own Windows session:  venv\\Scripts\\python.exe rm_secrets.py --selftest"""
    import tempfile
    global KEY_FILE, ENTROPY
    ok, why = available()
    print(f"DPAPI available in this session: {ok} {why}")
    print(f"a saved key would live in: {KEY_FILE}")
    if not ok:
        print("RESULT: cannot remember keys in this session (run it from your normal desktop session).")
        return 1
    saved, KEY_FILE = KEY_FILE, Path(tempfile.mkdtemp()) / "k.dpapi"
    key = "sk-or-v1-" + "t" * 40
    results = []
    try:
        save(key)
        results.append(("round trip", load() == key))
        raw = KEY_FILE.read_bytes()
        results.append(("file is not plaintext", key.encode() not in raw and b"sk-or-v1" not in raw))
        damaged = bytearray(raw)
        damaged[len(damaged) // 2] ^= 0xFF
        KEY_FILE.write_bytes(bytes(damaged))
        results.append(("damaged file gives no key", load() is None))
        original, ENTROPY = ENTROPY, b"another app"
        blob = protect(key.encode())
        ENTROPY = original
        KEY_FILE.write_bytes(blob)
        results.append(("wrong entropy refused", load() is None))
    finally:
        delete()
        KEY_FILE = saved
    for name, passed in results:
        print(("PASS  " if passed else "FAIL  ") + name)
    good = all(passed for _, passed in results)
    print("ALL OK" if good else "SOMETHING FAILED")
    return 0 if good else 1


if __name__ == "__main__":
    import sys
    sys.exit(selftest() if "--selftest" in sys.argv else 0)
