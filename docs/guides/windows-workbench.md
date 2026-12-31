# ReflexMesh Workbench — Windows preview

**Experimental M3 product entry point.** One installer for Windows x64. No
Python, Git, pip, WSL, administrator privileges or dependency downloads at
install time. The default complete bundle includes a private CPython 3.13
runtime with Tk, ReflexMesh, pinned SystemOneHarness and Browser Use, resolved
Python dependencies, Playwright and a fallback Chromium. No decision-model
weights or API keys are bundled. Cloud decision inference still needs network
access; experimental Laya requires its already running local server.

## Operator path (after a verified installer is available)

1. Download the Windows build artifact and compare its SHA-256 with the
   accompanying digest. Run `ReflexMesh-Setup-<commit>-x64.exe`. The preview
   is unsigned; verify its source rather than blindly dismissing Windows
   security warnings. Launch ReflexMesh from the Start menu.
2. In **Настройка**, choose Jev (suggested initial choice, not a new V0.6
   acceptance decision) and enter your OpenRouter key. **Проверить ключ**
   checks the key endpoint, not the model. **Проверить модель на демо**
   uses the existing verified demo task on a local fixture; cloud requests
   may be charged. Optional Chat asks for a model ID; Laya is experimental
   and accepts only a local loopback endpoint. Save settings. If requested,
   the key is encrypted with current-user Windows DPAPI; otherwise it is
   held in memory only. Browser Use telemetry and cloud sync are disabled
   in workbench children. No automatic inference, login or browser startup
   is performed by the installer.
3. **Проверить установку** runs the existing verified demo, installed session service smoke and the two
   real-browser attachment tests three times, plus admission and native Windows Job Object gates. Any skipped or failed test
   fails the gate. A pass is bound to the build manifest and selected browser
   executable identity; changing either requires a new pass. The bundled
   Chromium is a fallback; prefer a current installed Chrome/Edge.
4. In **Браузер и сервис**, launch a fresh headed service, or use
   **Открытая сессия** after the local gate: open a dedicated browser, log
   in manually, leave one intended HTTP(S) tab, check it, explicitly consent
   to model observations, then attach. The workbench rechecks target and
   origin and the browser identity. The attached service grant lasts at most one hour, with the displayed origin and permitted operations; task scope can only narrow it. No copying cookies or reusing an arbitrary normal browser.
   Do not interact with the tab while the service controls it.
5. Copy local agent commands. The agent runs as the same Windows account
   and submits existing `browser-task/0.1` JSON through the authenticated
   local named pipe. Alternatively, load an agent-prepared JSON task in
   **Задания**, inspect its scope/limits, confirm, run, cancel or continue
   a handoff with the remaining budget. The UI is not a natural-language
   planner, and does not invent verification criteria. The local agent can
   also use the existing LLM assistance protocol for owned sessions only; the attached service refuses external LLM assistance. It is not an embedded chat agent. See [browser guide](V0.6-browser-run.md#continuing-after-a-handoff).
6. Choose **Спрашивать** (default) or **Основные автоматически** at start.
   The first mode asks about actions except observation/scroll/wait. The
   second also allows structurally ordinary same-site links and non-secret
   search fields. These classes are bounded but not a proof of harmlessness:
   links can invoke scripts and GET can change server state.
   In **Разрешения**, inspect task/goal, actual operation, page, element,
   destination and value (secrets masked). Choose **Разрешить один раз**,
   **Всегда в этой сессии** when available, or **Отклонить**. Remembered
   permission is exact to the browser or chain, page, document, element,
   operation and data; for input/select also the visible context. It expires
   with the service/grant, and reloaded/changed elements may require another
   decision. **Забыть правила** revokes pending permits and remembered rules,
   not the selected startup mode. Form submissions, unknown buttons,
   secrets, history/other-tab and initial/verifier navigation require an
   individual decision; no universal trust-all.
   Prompts expire in at most 120 seconds within the task's existing wall
   budget; ask the caller to reserve realistic review time. Denial prevents
   this dispatch, not previous external effects. Stop the service before
   handling native JS confirm manually; the runtime no longer auto-accepts.
   The agent sees only the pending count and cannot use its IPC credential
   to approve; this is not protection against arbitrary same-user code.
7. **История** shows active chains and local final result metadata; results
   of externally submitted tasks can be refreshed without re-running them.
   Inspect results in the local data folder. Attached sessions never claim
   `completed` merely because a file was downloaded. Check document identity,
   contents and signature separately. Do not retry an uncertain operation.

Cloud providers can receive private visible text or already-filled fields
from a page. Authorization is explicit per attached service start; this
is not automatic PII redaction. Successful fixture checks are necessary,
not sufficient for a real government-portal pilot. Runtime ownership,
foreign-origin prevention at the network level, the live approval/driver
and real Windows/portal gates remain open. The approval broker is a Workbench
feature; direct legacy CLI/embedding without it uses task-grant semantics only.
Attached downloads are redirected to a private per-chain directory (one-shot
runs retain their attempt directory). Detach restores Chromium default
download behavior, not an arbitrary previous CDP override.
`inspect-download` checks the attempt's own chain/download folder after a
verified detach. If its result says `retained`, the chain must first close
and produce a matching `chain-finalization.json` receipt; cancellation or
lease expiry of an idle retained session can produce it without changing
the original result. No receipt is accepted for an uncertain detach.
File evidence never proves document identity or which external operation created
a file. Duplicate logical tasks are refused by a durable admission ledger
before execution; it does not prove external effects.

Data: `%LOCALAPPDATA%\ReflexMesh\data`. The shared `requests.sqlite3` stores
operation IDs and chain IDs, not page content or API keys. Use a unique stable
task_id per logical operation, including across restart. A repeat is refused
even if the earlier response was lost; inspect the original session folder
and reconcile uncertain effects. Do not delete the ledger to retry. New IDs
must not be used to circumvent reconciliation. Workbench starts its service
inside a Windows Job Object before releasing bootstrap; attached operator
browser is not part of this job. Clean shutdown and Windows containment
remain subject to native acceptance. Session address files are protected
by the existing service (same-user ACL; do not share them). Settings,
operator browser profile, traces and documents remain after uninstall;
they may be private. Stop the service and close the operator browser
before updating/uninstalling the preview. No automatic upgrade or migration
is promised. Do not mix the files of different preview builds in one folder.

## Building on a developer machine

The end user never runs these commands. On native Windows x64, use a clean
checkout of the preview branch, ordinary python.org-compatible CPython
3.13 x64 with Tcl/Tk, Git and Inno Setup 6:

```powershell
py -3.13 packaging/windows/build.py
```

Alternatively, the developer (or local coding agent) can build and accept
the installer with one PowerShell invocation, using winget for missing
build-host tools if explicitly allowed:

```powershell
powershell -ExecutionPolicy Bypass -File packaging/windows/build-local.ps1 -InstallBuildTools
```

The helper builds, installs into a disposable location, runs the same
installed acceptance as CI, then uninstalls the test instance. It refuses
to overwrite an existing ReflexMesh installation. If one already exists,
use a clean Windows test account/machine. `-SkipInstalledAcceptance` is only
for generating an unaccepted candidate. The end user runs only the resulting
EXE; developer prerequisites are not installed on the end user's behalf.

The build pulls dependencies on the **build host**, copies the full runtime
(excluding its original site-packages), installs pinned upstream Git
commits, verifies dependency consistency and installed VCS metadata, bundles
Chromium, stages the existing synthetic tests, writes a version manifest and
compiles the offline installer. The dependency resolver chooses transitive
versions at build time; they are recorded in the manifest, not yet in a
rebuild lock. Upstream distribution license files travel with the packages.
The build script refuses a dirty checkout or non-Windows/non-x64 runtime.
Each build gets a new `dist/windows-*/` directory (or an explicit, not-yet-existing
`--output-dir`). It contains `ReflexMesh-Setup-<commit>-x64.exe`, `.exe.sha256`
and the staged runtime; distribute only the installer and its metadata. A
repeat build cannot overwrite a previous candidate. After successful installed
acceptance, including uninstall, `verify-installed.ps1` writes
`.exe.acceptance.json` beside the exact EXE: full source commit, installer
SHA256 and size, check names, attachment repetition count and completion time.
It checks the SHA256 sidecar, installed manifest and the EXE hash again before
recording success. This is a local evidence receipt, not a signed attestation.
A build without a receipt is unaccepted; the receipt does not prove a real
model call, general site safety or a clean machine install. Keep the three
files together. To run acceptance separately against a candidate, set `$setup`
to its absolute EXE path in the matching source checkout and use:

```powershell
& packaging/windows/verify-installed.ps1 -Installer $setup -ExpectedCommit (git rev-parse HEAD)
```

The smaller developer option `--without-bundled-browser` needs installed Chrome/Edge.

The Windows preview workflow builds the full bundle, installs the resulting
EXE into a fresh path, checks the installed CLI, GUI, DPAPI, runs the
browser fixture/attachment gate with the **bundled Chromium**, and checks
uninstall before uploading the installer. No secret is required for these
checks. A skipped browser check does not qualify as a pass. Manual GUI UX,
real cloud use, and real portal use are separate evidence.

## Acceptance and boundaries

| Criterion | Evidence required |
| --- | --- |
| Install on Windows with no separately installed Python/Git/dependencies | Clean-machine install + launch of the actual EXE; workflow smoke alone is not a clean machine |
| GUI setup | Real Windows GUI launch, key protection, settings restart; explicit provider check |
| Existing runtime reuse | Workbench argv/client tests; installed CLI/named-pipe service integration |
| Attach and export | Verified demo + installed service deny/once smoke + dialog no-auto-OK probe + 3 attach tests × 3 with no skips (export explicitly approved; retained export after cancel) |
| Runtime hardening | Mandatory installed regression modules for strict IPC, narrowed budgets/chain finalization, known-secret boundary and guarded pinned Browser Use; no skips |
| Actual Jev | Separate model demo result with model request evidence |
| Real gov account | Separate limited pilot after local gate and operator privacy review |

Current source-level verification and remaining platform gates: [STATUS](../STATUS.md).
