"""Create a self-contained, per-user Windows x64 setup EXE on a Windows build machine.

No Python, Git, pip, package downloads or administrator rights are needed on the
target PC. The build host needs Python 3.13 x64, Git and Inno Setup 6.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SOH = "ab8e8f08b4a6268c0633a474423d556599ee06a4"
BU = "5c892e013a73e6622e6f50336e1eb0aa2c4405f2"


def run(*args, env=None, capture=False):
    return subprocess.run([str(x) for x in args], cwd=ROOT, env=env, check=True,
                          capture_output=capture, text=True)


def runtime(source: Path, dest: Path):
    # Copy the ordinary python.org runtime (not a venv, not the embeddable zip).
    # In particular pythonw, Tcl/Tk, DLLs and the VC runtime travel with the app.
    dest.mkdir(parents=True)
    for name in ("Lib", "DLLs", "tcl"):
        shutil.copytree(source / name, dest / name,
                        ignore=shutil.ignore_patterns("site-packages", "__pycache__", "*.pyc"))
    for name in ("python.exe", "pythonw.exe", "python313.dll", "python3.dll", "LICENSE.txt"):
        shutil.copy2(source / name, dest / name)
    for file in source.glob("vcruntime*.dll"):
        shutil.copy2(file, dest / file)
    (dest / "Lib" / "site-packages").mkdir(exist_ok=True)


def acceptance(stage):
    target = stage / "acceptance"
    (target / "tests").mkdir(parents=True)
    for name in ("test_v06_browser_real.py", "v06_samples.py", "test_v06_session_safety.py",
                 "test_v06_action_approval.py", "test_v06_browser_download.py",
                 "test_v06_harden_ipc.py", "test_v06_harden_chain.py",
                 "test_v06_harden_browser_boundary.py"):
        shutil.copy2(ROOT / "tests" / name, target / "tests" / name)
    (target / "experiments" / "v06" / "site").mkdir(parents=True)
    shutil.copy2(ROOT / "experiments" / "v06" / "site" / "server.py",
                 target / "experiments" / "v06" / "site" / "server.py")
    shutil.copy2(HERE / "run_checks.py", target / "run_checks.py")
    shutil.copy2(HERE / "run_model_demo.py", target / "run_model_demo.py")
    shutil.copy2(HERE / "service_smoke.py", target / "service_smoke.py")
    (target / "experiments" / "v06" / "tasks").mkdir(parents=True)
    for name in ("order-note-verified.json", "order-note.script.json"):
        shutil.copy2(ROOT / "experiments" / "v06" / "tasks" / name, target / "experiments" / "v06" / "tasks" / name)


def env_for_build():
    env = dict(os.environ)
    for key in list(env):
        if key.upper().startswith("PIP_") or key.upper() in ("PYTHONPATH", "PYTHONHOME"):
            del env[key]
    env.update(PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1",
               ANONYMIZED_TELEMETRY="false", BROWSER_USE_CLOUD_SYNC="false")
    return env


def iscc_path(explicit):
    if explicit:
        return Path(explicit)
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if os.environ.get(variable):
            for relative in ("Inno Setup 6/ISCC.exe", "Programs/Inno Setup 6/ISCC.exe"):
                candidate = Path(os.environ[variable]) / relative
                if candidate.is_file():
                    return candidate
    found = shutil.which("ISCC")
    if found:
        return Path(found)
    raise RuntimeError("Install Inno Setup 6 on the BUILD machine first.")


def create_output_directory(parent: Path, explicit: Path | None = None) -> Path:
    """Reserve a new build folder; never overwrite a previous candidate."""
    if explicit is not None:
        output = explicit.resolve()
        output.mkdir(parents=True, exist_ok=False)
        return output
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="windows-", dir=parent))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iscc", help="Path to ISCC.exe on the build machine")
    parser.add_argument("--output-dir", type=Path, help="New (not existing) build output directory")
    parser.add_argument("--without-bundled-browser", action="store_true", help="Smaller package, requires installed Chrome/Edge")
    args = parser.parse_args()
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64") or sys.maxsize < 2**32 or sys.version_info[:2] != (3, 13):
        raise SystemExit("Build requires native Windows x64, full CPython 3.13 x64 with Tcl/Tk.")
    compiler = iscc_path(args.iscc)
    if not compiler.is_file():
        raise SystemExit("ISCC.exe not found.")
    if run("git", "status", "--porcelain", capture=True).stdout.strip():
        raise SystemExit("Build from a clean Git checkout for traceable provenance.")
    commit = run("git", "rev-parse", "HEAD", capture=True).stdout.strip()
    # Independent destination for both the staged runtime and compiled EXE.
    output = create_output_directory(ROOT / "dist", args.output_dir)
    stage = output / "stage"
    stage.mkdir()
    runtime(Path(sys.base_prefix), stage / "python")
    py = stage / "python" / "python.exe"
    env = env_for_build()
    run(py, "-I", "-c", "import sys, tkinter; from pathlib import Path; assert Path(sys.prefix).resolve() == Path(sys.executable).resolve().parent; assert tkinter.TkVersion", env=env)
    run(py, "-I", "-m", "ensurepip", env=env)
    # PEP 610 direct_url.json records the actual upstream commits. Pin both
    # adapters exactly; install their normal declared dependencies, not --no-deps.
    run(py, "-I", "-m", "pip", "install", "--no-user", "--no-compile",
        ROOT, "systemone-harness @ git+https://github.com/HarnessRouter/SystemOneHarness.git@" + SOH,
        "browser-use @ git+https://github.com/browser-use/browser-use.git@" + BU, "playwright", env=env)
    run(py, "-I", "-m", "pip", "check", env=env)
    # Relocation checks happen again after installation in the workflow.
    run(py, "-I", "-c",
        "import importlib.metadata as m, json, browser_use, systemone_harness, tkinter;"
        "assert m.version('browser-use') == '0.13.10';"
        f"assert json.loads(m.distribution('browser-use').read_text('direct_url.json'))['vcs_info']['commit_id'] == '{BU}';"
        f"assert json.loads(m.distribution('systemone-harness').read_text('direct_url.json'))['vcs_info']['commit_id'] == '{SOH}'", env=env)
    run(py, "-I", "-m", "reflexmesh", "--help", env=env)
    if not args.without_bundled_browser:
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(stage / "browsers")
        run(py, "-I", "-m", "playwright", "install", "chromium", "--no-shell", env=env)
        if not list((stage / "browsers").glob("chromium-*/**/chrome.exe")):
            raise RuntimeError("Bundled Chromium executable not found.")
        # Playwright's installer bookkeeping references build-machine paths;
        # direct Chrome launch does not need it.
        links = stage / "browsers" / ".links"
        if links.exists():
            shutil.rmtree(links)
    acceptance(stage)
    packages = json.loads(run(py, "-I", "-m", "pip", "list", "--format=json", env=env, capture=True).stdout)
    manifest = {"source_commit": commit, "platform": "windows-x64", "python": platform.python_version(),
                "systemone_harness_commit": SOH, "browser_use_commit": BU,
                "bundled_browser": not args.without_bundled_browser, "packages": packages}
    (stage / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    shutil.copy2(HERE / "reflexmesh.cmd", stage / "reflexmesh.cmd")
    shutil.copy2(HERE / "NOTICE.txt", stage / "NOTICE.txt")
    # Avoid installed console launchers with absolute build-host paths; app
    # entry uses pythonw -I -m, agents use reflexmesh.cmd.
    scripts = stage / "python" / "Scripts"
    if scripts.exists():
        shutil.rmtree(scripts)
    # Stop on missing upstream license metadata before creating a distributable.
    for name in ("browser-use", "systemone-harness"):
        license_probe = (
            "import importlib.metadata as m; d=m.distribution(" + repr(name) + ");"
            "assert any('license' in str(f).lower() and d.locate_file(f).is_file() for f in d.files or [])"
        )
        run(py, "-I", "-c", license_probe, env=env)
    run(compiler, f"/DStageDir={stage}", f"/DOutputDir={output}", f"/DSourceCommit={commit[:12]}",
        HERE / "setup.iss", env=env)
    installer = output / f"ReflexMesh-Setup-{commit[:12]}-x64.exe"
    if not installer.is_file():
        raise RuntimeError("Installer output missing.")
    with installer.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    installer.with_suffix(".exe.sha256").write_text(f"{digest}  {installer.name}\n", encoding="ascii")
    print(f"Installer candidate (not accepted until installed smoke + browser tests): {installer}")
    print(f"SHA256: {digest}")


if __name__ == "__main__":
    main()
