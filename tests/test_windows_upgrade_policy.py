"""Portable contract checks for the Inno Setup update policy.

These tests inspect the actual installer source. They are NOT an Inno compiler,
Windows filesystem simulation or proof of native install/uninstall behavior.
The installed acceptance script separately exercises the real EXE.
"""
import re
import unittest
from pathlib import Path


INSTALLER = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "setup.iss"
SOURCE = INSTALLER.read_text(encoding="utf-8-sig")


def section(name):
    match = re.search(
        rf"(?ms)^\[{re.escape(name)}\]\n(.*?)(?=^\[|\Z)", SOURCE
    )
    return match.group(1) if match else ""


def routine(name):
    code = section("Code")
    match = re.search(
        rf"(?ms)^(?:function|procedure) {name}\b.*?(?=^(?:function|procedure) |\Z)", code
    )
    if not match:
        raise AssertionError(f"Missing routine {name}")
    return match.group()


class WindowsUpgradePolicy(unittest.TestCase):
    def test_existing_install_checked_for_both_user_scopes_and_registry_views(self):
        self.assertIn("AppId=ReflexMesh.Workbench", section("Setup"))
        self.assertIn(r"Uninstall\ReflexMesh.Workbench_is1", section("Code"))
        for hive in ("HKCU32", "HKCU64", "HKLM32", "HKLM64"):
            self.assertIn(f"RegKeyExists({hive}, UninstallRegistration)", routine("ExistingRegistration"))
        initial = routine("InitializeSetup")
        self.assertIn("Result := not ExistingRegistration()", initial)
        self.assertIn("ReportInstallRefusal", initial)
        self.assertIn("if ExistingRegistration()", routine("InstallationError"))

    def test_real_destination_has_guard_even_for_silent_or_skipped_wizard(self):
        self.assertIn("CurPageID = wpSelectDir", routine("NextButtonClick"))
        self.assertIn("InstallationError(WizardDirValue)", routine("NextButtonClick"))
        for event in ("PrepareToInstall", "CurStepChanged"):
            self.assertIn("InstallationError(ExpandConstant('{app}'))", routine(event))
        self.assertIn("Abort;", routine("CurStepChanged"))
        self.assertIn("CurStep = ssInstall", routine("CurStepChanged"))
        self.assertIn("if not WizardSilent", routine("ReportInstallRefusal"))
        self.assertIn("not SafeProgramDirectory(Path)", routine("InstallationError"))
        self.assertIn("not FreshDestination(Path)", routine("InstallationError"))
        self.assertIn("FindFirst(AddBackslash(Path) + '*'", routine("FreshDestination"))
        self.assertIn("FindRec.Name <> '..'", routine("FreshDestination"))

    def test_aliases_and_protected_locations_are_refused(self):
        physical = routine("SafePhysicalPath")
        for guard in ("WinDriveType", "DriveFixed", "WinDosDevice", r"\Device\HarddiskVolume",
                      "ExpandFileName", "FILE_ATTRIBUTE_REPARSE_POINT", "WinLongPath",
                      "NormalComponent", "DLLGetLastError"):
            self.assertIn(guard, physical)
        for folder in (r"{localappdata}\ReflexMesh", r"{localappdata}\ReflexMesh\data",
                       "{win}", "{commonpf64}", "{commonpf32}", "{commonappdata}"):
            self.assertIn(folder, routine("SafeProgramDirectory"))
        self.assertIn("GetEnv('LOCALAPPDATA')", routine("SafeProgramDirectory"))
        self.assertIn("not SafePhysicalPath(Root)", routine("OverlapsProtected"))
        self.assertIn("IsWithin(Path, Other) or IsWithin(Other, Path)", routine("Overlaps"))
        for setting in ("AllowRootDirectory=no", "AllowUNCPath=no", "AllowNetworkDrive=no",
                        "UsePreviousAppDir=no"):
            self.assertIn(setting, section("Setup"))

    def test_no_automatic_uninstall_or_data_cleanup(self):
        code = section("Code")
        self.assertNotRegex(code, r"(?i)\b(?:Exec|ShellExec|DelTree|DeleteFile|RegDeleteKeyIncludingSubkeys)\s*\(")
        for name in ("InstallDelete", "UninstallDelete", "UninstallRun", "Registry"):
            self.assertFalse(section(name), f"unexpected destructive section {name}")
        self.assertIn('DestDir: "{app}"', section("Files"))
        self.assertNotIn("ignoreversion", section("Files"))
        self.assertIn("SafeProgramDirectory(Path)", routine("UninstallPathIsSafe"))
        self.assertIn("SafeUninstallTree(Path)", routine("UninstallPathIsSafe"))
        self.assertIn("FILE_ATTRIBUTE_REPARSE_POINT", routine("SafeUninstallTree"))
        self.assertIn("Result := UninstallPathIsSafe()", routine("InitializeUninstall"))
        self.assertIn("if not UninstallPathIsSafe() then Abort", routine("CurUninstallStepChanged"))

    def test_preview_has_explicit_close_backup_and_rollback_guidance(self):
        for setting in ("AppMutex=Local\\ReflexMesh.Workbench", "SetupMutex=Local\\ReflexMesh.Setup",
                        "CloseApplications=no", "RestartApplications=no", "PrivilegesRequired=lowest"):
            self.assertIn(setting, section("Setup"))
        messages = section("CustomMessages")
        self.assertIn("english.ExistingInstallation=", messages)
        self.assertIn("russian.ExistingInstallation=", messages)
        self.assertIn("rollback", messages)
        self.assertIn("резервную копию", messages)
        self.assertIn("Do not delete the data folder", messages)
        self.assertIn("UninstallDisplayName=ReflexMesh (preview {#SourceCommit})", section("Setup"))
        self.assertEqual(SOURCE.count('Parameters: "-I -B -m reflexmesh.workbench"'), 3)


if __name__ == "__main__":
    unittest.main()
