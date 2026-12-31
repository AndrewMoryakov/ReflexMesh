"""Thin, testable Windows workbench wiring. No second browser execution loop."""
from __future__ import annotations

import base64
import hashlib
import ctypes
import http.client
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from reflexmesh.contracts.browser import BrowserTask, MAX_INPUT_BYTES, canonical_origin, PERMISSIONS
from reflexmesh.runtime.browser_attachment import BrowserAttachment, MAX_DISCOVERY_BYTES, SessionGrant
from reflexmesh.runtime.runner import RuntimeStop


class WorkbenchError(RuntimeError):
    """Operator-facing, non-sensitive diagnostic."""


@dataclass(frozen=True)
class Settings:
    provider: str = "jev"
    model: str = ""
    endpoint: str = "http://127.0.0.1:8791"
    chrome: str = ""

    def validated(self):
        if self.provider not in {"jev", "chat", "laya"}:
            raise WorkbenchError("Неизвестный провайдер.")
        if self.provider == "chat" and not self.model.strip():
            raise WorkbenchError("Укажите идентификатор модели OpenRouter.")
        if self.provider == "laya":
            try:
                parts = urlsplit(self.endpoint)
                valid = (parts.scheme == "http" and parts.hostname == "127.0.0.1"
                         and parts.port is not None and 1 <= parts.port <= 65535
                         and not parts.username and not parts.password and parts.path in ("", "/")
                         and not parts.query and not parts.fragment)
            except ValueError:
                valid = False
            if not valid:
                raise WorkbenchError("Laya: нужен локальный адрес http://127.0.0.1:PORT.")
        if not Path(self.chrome).is_file():
            raise WorkbenchError("Выберите установленный Chrome, Edge или комплектный Chromium.")
        return self

    def provider_args(self):
        result = ["--action-provider", self.provider]
        if self.provider == "laya":
            return result + ["--decisions-url", self.endpoint.rstrip("/")]
        if self.model.strip():
            result += ["--model", self.model.strip()]
        return result


def bundle_root():
    # Build uses an app-local full CPython at <app>/python/python[w].exe.
    return Path(sys.executable).resolve().parent.parent


def console_python():
    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe":
        return executable.with_name("python.exe")
    return executable


def data_root():
    return Path(os.environ["LOCALAPPDATA"]) / "ReflexMesh" / "data"


def find_browser(bundle: Path, env=None) -> str:
    env = os.environ if env is None else env
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if env.get(var):
            base = Path(env[var])
            for relative in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                candidate = base / relative
                if candidate.is_file():
                    return str(candidate)
    candidates = sorted((bundle / "browsers").glob("chromium-*/**/chrome.exe"))
    return str(candidates[0]) if candidates else ""


def child_env(api_key="", *, base=None):
    """Never pass inherited provider secrets or unsafe sandbox overrides to a child."""
    env = dict(os.environ if base is None else base)
    for name in list(env):
        if name.upper() in {"OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "JEV_API_KEY", "S1_MODEL",
                           "REFLEXMESH_CHROME_NO_SANDBOX", "REFLEXMESH_CHROME",
                           "BROWSER_USE_API_KEY", "PYTHONPATH", "PYTHONHOME"}:
            del env[name]
    env.update(ANONYMIZED_TELEMETRY="false", BROWSER_USE_CLOUD_SYNC="false", PYTHONIOENCODING="utf-8",
               PYTHONDONTWRITEBYTECODE="1")
    if api_key:
        env["OPENROUTER_API_KEY"] = api_key
    return env


def _dpapi(value: bytes, decrypt=False) -> bytes:
    """Current Windows user only; no plaintext key on disk."""
    if os.name != "nt":
        raise WorkbenchError("Сохранение ключа доступно только через Windows DPAPI.")
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    function.restype = wintypes.BOOL
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    # CRYPTPROTECT_UI_FORBIDDEN: fail rather than prompt outside the app.
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise WorkbenchError("Windows не смог защитить или прочитать сохранённый ключ.")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)


def save_settings(path: Path, settings: Settings, key: str, remember: bool):
    from dataclasses import asdict
    import tempfile

    data = asdict(settings)
    if remember and key:
        data["protected_key"] = base64.b64encode(_dpapi(key.encode("utf-8"))).decode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix="settings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def load_settings(path: Path, default: Settings):
    if not path.exists():
        return default, "", False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        settings = Settings(**{k: raw.get(k, getattr(default, k)) for k in ("provider", "model", "endpoint", "chrome")})
        if any(not isinstance(v, str) for v in vars(settings).values()):
            raise ValueError()
        key = _dpapi(base64.b64decode(raw["protected_key"], validate=True), True).decode("utf-8") if raw.get("protected_key") else ""
        return settings, key, bool(key)
    except (OSError, ValueError, TypeError, AttributeError, WorkbenchError):
        raise WorkbenchError("Не удалось прочитать настройки. Можно ввести их заново.") from None


def check_key(key: str):
    if not key.strip():
        raise WorkbenchError("Введите ключ OpenRouter.")
    import httpx
    try:
        response = httpx.get("https://openrouter.ai/api/v1/key", headers={"Authorization": "Bearer " + key.strip()},
                             timeout=15, follow_redirects=False)
    except httpx.HTTPError:
        raise WorkbenchError("OpenRouter недоступен. Проверьте сеть и системный прокси.") from None
    if response.status_code != 200:
        raise WorkbenchError(f"OpenRouter отклонил проверку ключа (HTTP {response.status_code}).")
    return "Ключ принят OpenRouter. Вызов модели ещё не проверен."


def _discovery(port: int, path: str):
    if not 1 <= port <= 65535:
        raise WorkbenchError("Некорректный локальный порт.")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        data = response.read(MAX_DISCOVERY_BYTES + 1)
        if response.status != 200 or len(data) > MAX_DISCOVERY_BYTES:
            raise ValueError()
        return json.loads(data)
    except (OSError, ValueError, http.client.HTTPException):
        raise WorkbenchError("Выделенный браузер недоступен. Откройте его из ReflexMesh.") from None
    finally:
        connection.close()


def active_port(profile: Path):
    try:
        lines = (profile / "DevToolsActivePort").read_text(encoding="ascii").splitlines()
        port = int(lines[0])
        path = lines[1]
        if not 1 <= port <= 65535 or not re.fullmatch(r"/devtools/browser/[a-fA-F0-9-]+", path):
            raise ValueError()
        expected = f"ws://127.0.0.1:{port}{path}"
        if _discovery(port, "/json/version").get("webSocketDebuggerUrl") != expected:
            raise ValueError()
        return port, expected
    except (OSError, ValueError, TypeError, IndexError, AttributeError):
        raise WorkbenchError("Не найден актуальный endpoint открытого браузера.") from None


def select_tab(profile: Path, consent: bool):
    """Select exactly one HTTP(S) page in this dedicated profile, not an arbitrary Chrome tab."""
    port, expected = active_port(profile)
    targets = _discovery(port, "/json/list")
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise WorkbenchError("Невозможно прочитать список вкладок.")
    pages = [t for t in targets if t.get("type") == "page"]
    if len(pages) != 1:
        raise WorkbenchError("Оставьте ровно одну вкладку в браузере ReflexMesh.")
    origin = canonical_origin(pages[0].get("url"))
    if origin is None:
        raise WorkbenchError("Откройте нужную HTTP(S) страницу в выделенном браузере.")
    try:
        grant = SessionGrant(frozenset({origin}), PERMISSIONS - {"switch_tab"}, expected, time.monotonic() + 3600)
        attachment = BrowserAttachment(f"http://127.0.0.1:{port}", pages[0].get("id"), consent, grant)
        attachment.resolve({origin}, expected_ws=expected)
    except (ValueError, RuntimeStop):
        raise WorkbenchError("Вкладка изменилась или недоступна. Проверьте её снова.") from None
    return attachment, origin


def browser_identity(chrome: str):
    executable = Path(chrome).resolve()
    info = executable.stat()
    return {"browser": str(executable), "browser_size": info.st_size, "browser_mtime": info.st_mtime_ns}


def profile_browser_matches(chrome: str, profile: Path):
    try:
        return json.loads((profile.parent / "operator-browser.json").read_text(encoding="utf-8")) == browser_identity(chrome)
    except (OSError, ValueError):
        return False


def launch_browser(chrome: str, profile: Path):
    # This profile is intentionally separate and has no access to the normal browser profile.
    profile.mkdir(parents=True, exist_ok=True)
    try:
        active_port(profile)
    except WorkbenchError:
        # Never delete the profile, or its DevTools file: an existing browser may still own it.
        pass
    else:
        if not profile_browser_matches(chrome, profile):
            raise WorkbenchError("Закройте выделенный браузер и откройте его снова выбранной программой.")
        return False
    subprocess.Popen([chrome, f"--user-data-dir={profile}", "--remote-debugging-address=127.0.0.1",
                      "--remote-debugging-port=0", "--no-first-run", "--no-default-browser-check",
                      "about:blank"], env=child_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (profile.parent / "operator-browser.json").write_text(json.dumps(browser_identity(chrome)), encoding="utf-8")
    return True


def service_args(settings: Settings, directory: Path, *, attachment=None, ledger=None, approval_mode="ask"):
    settings.validated()
    args = [str(console_python()), "-I", "-B", "-m", "reflexmesh", "browser", "serve",
            "--socket", str(directory / "service.addr"), "--state-dir", str(directory)]
    args += settings.provider_args()
    if approval_mode not in ("ask", "basic"):
        raise WorkbenchError("Неизвестный режим разрешений.")
    args += ["--approval-mode", approval_mode]
    if ledger is not None:
        args += ["--request-ledger", str(ledger)]
    if attachment:
        if not attachment.allow_model_observations:
            raise WorkbenchError("Для передачи наблюдений модели нужно явное согласие.")
        if attachment.grant is None:
            raise WorkbenchError("Нужно подтвердить сайт и полномочия сессии.")
        args += ["--attach-cdp", attachment.endpoint, "--attach-target", attachment.target_id,
                 "--allow-attached-model", "--attach-browser-ws", attachment.grant.browser_ws]
        for origin in sorted(attachment.grant.origins):
            args += ["--attach-origin", origin]
        for permission in sorted(attachment.grant.permissions):
            args += ["--attach-permission", permission]
    else:
        args += ["--chrome", settings.chrome, "--headed"]
    return args


def cli_request(directory: Path, operation: str, *, raw=None, chain_id=None, timeout=20):
    args = [str(console_python()), "-I", "-B", "-m", "reflexmesh", "browser", operation,
            "--socket", str(directory / "service.addr")]
    if raw is not None:
        args += ["--input", "-"]
    if chain_id is not None:
        args += ["--chain-id", chain_id]
    try:
        proc = subprocess.run(args, input=raw, stdin=subprocess.DEVNULL if raw is None else None,
                              capture_output=True, timeout=timeout, env=child_env(),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads(proc.stdout)
        if type(result) is not dict:
            raise ValueError()
        return result
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise WorkbenchError("Нет подтверждённого ответа runtime. Не повторяйте действие вслепую.") from None


def operator_request(directory: Path, key: str, operation: str, **fields):
    """No CLI process, files or environment contain the private operator credential."""
    from reflexmesh.runtime.browser_service import call

    if operation not in ("operator_status", "operator_decide", "operator_clear"):
        raise WorkbenchError("Недопустимый запрос оператора.")
    try:
        result = call(directory / "service.addr", {"op": operation, "operator_key": key, **fields}, timeout=3)
        if type(result) is not dict or "error" in result:
            raise ValueError()
        return result
    except (OSError, EOFError, ValueError):
        raise WorkbenchError("Канал подтверждений недоступен. Действия не подтверждайте повторно вслепую.") from None


def session_history(sessions: Path, limit=40):
    """Metadata only; never render stored slot values, outputs or continuation tokens."""
    rows = []
    try:
        # Sort by attempt directory mtime. The preview stores all service runs below this root.
        paths = sorted(sessions.glob("*/chain-*/attempt-*/result.json"),
                       key=lambda p: p.stat().st_mtime_ns, reverse=True)[:limit]
    except OSError:
        return rows
    for path in paths:
        try:
            if path.stat().st_size > 16 * 1024 * 1024:
                continue
            result = json.loads(path.read_text(encoding="utf-8"))
            if result.get("schema_version") != "browser-result/0.1":
                continue
            verification = result.get("verification") or []
            rows.append({"task_id": result["task_id"], "attempt_status": result["attempt_status"],
                         "stop_reason": result["stop_reason"], "directory": path.parent,
                         "checks": sum(row.get("status") == "pass" for row in verification),
                         "total": len(verification)})
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return rows


def task_preview(path: Path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    try:
        task = BrowserTask.from_json(raw)
    except ValueError:
        raise WorkbenchError("Файл не соответствует browser-task/0.1.") from None
    return raw, task


def verify_installation(bundle: Path, *, expected_manifest_sha256=None):
    """Check all immutable package files before launching a managed runtime.

    This is a local consistency check; the verifier itself is installed code.
    The independent installer acceptance anchors it to the build-side digest.
    """
    from .bundle_integrity import verify_bundle
    try:
        return verify_bundle(bundle, expected_manifest_sha256=expected_manifest_sha256, installed=True)
    except (OSError, ValueError):
        raise WorkbenchError("Нарушена целостность комплекта ReflexMesh. "
                             "Установите проверенную сборку заново; данные не удаляйте.") from None


def run_checks(bundle: Path, chrome: str, *, repeat=3, expected_manifest_sha256=None):
    identity = verify_installation(bundle, expected_manifest_sha256=expected_manifest_sha256)
    runner = bundle / "acceptance" / "run_checks.py"
    if not runner.is_file():
        raise WorkbenchError("В комплекте нет acceptance runner.")
    env = child_env()
    env["REFLEXMESH_CHROME"] = chrome
    proc = subprocess.run([str(console_python()), "-I", "-B", str(runner), "--repeat", str(repeat)],
                          env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        # Tests use synthetic data only. Keep the full diagnostics local.
        log = data_root() / "acceptance.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(proc.stdout + b"\n" + proc.stderr)
        raise WorkbenchError("Проверка не прошла (пропуски тоже считаются ошибкой). См. acceptance.log.")
    verify_installation(bundle, expected_manifest_sha256=identity["manifest_sha256"])
    return "Пройдено: целостность, локальные сценарии, подтверждения, сервис и 9 проверок подключения/выгрузки." if repeat == 3 else "Локальные проверки пройдены."


def wait_service(process, directory: Path):
    until = time.monotonic() + 15
    while time.monotonic() < until:
        if process.poll() is not None:
            raise WorkbenchError("Сервис не запустился. Проверьте настройки и зависимости.")
        if (directory / "service.addr").exists():
            try:
                result = cli_request(directory, "status", timeout=2)
                if result.get("schema_version") == "browser-service/0.1":
                    return
            except WorkbenchError:
                pass
        time.sleep(0.2)
    raise WorkbenchError("Запуск не подтверждён. Не запускайте второй сервис поверх него.")


def acceptance_identity(bundle: Path, chrome: str):
    manifest = bundle / "manifest.json"
    if not manifest.is_file():
        return None
    return {"build": hashlib.sha256(manifest.read_bytes()).hexdigest(), **browser_identity(chrome)}


def checks_passed(marker: Path, bundle: Path, chrome: str):
    try:
        identity = acceptance_identity(bundle, chrome)
        return bool(identity and json.loads(marker.read_text(encoding="utf-8")) == identity)
    except (OSError, ValueError):
        return False


def record_checks(marker: Path, bundle: Path, chrome: str, identity):
    # A browser update in the middle of acceptance cannot certify the new executable.
    if identity is None or acceptance_identity(bundle, chrome) != identity:
        raise WorkbenchError("Сборка или браузер изменились во время проверки.")
    marker.parent.mkdir(parents=True, exist_ok=True)
    import tempfile
    fd, temp = tempfile.mkstemp(dir=marker.parent, prefix="acceptance-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(identity, stream)
        os.replace(temp, marker)
    finally:
        Path(temp).unlink(missing_ok=True)


def run_model_demo(bundle: Path, directory: Path, settings: Settings, key: str):
    verify_installation(bundle)
    runner = bundle / "acceptance" / "run_model_demo.py"
    if not runner.is_file():
        raise WorkbenchError("Демонстрационный сценарий не входит в эту сборку.")
    result = subprocess.run([str(console_python()), "-I", "-B", str(runner), "--output-dir", str(directory),
                             "--chrome", settings.chrome, *settings.provider_args()], env=child_env(key),
                            stdin=subprocess.DEVNULL, capture_output=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        data = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise WorkbenchError("Модельный сценарий не вернул результат. Проверьте конфигурацию.") from None
    return f"Демо: {data.get('attempt_status', 'unknown')} / {data.get('stop_reason', 'unknown')}. Вызовы модели: {data.get('budget', {}).get('model_calls', '—')}. Результаты: {directory}"
