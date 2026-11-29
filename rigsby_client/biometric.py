"""Approve with your fingerprint on this laptop: used before the phone draws your saved unlock pattern.

The server marks those approvals `biometric` (server/rigsby_server/laptops.py). After you approve (the
panel's button, the portal, the terminal or Slack), this asks for your fingerprint; only a match lets the
phone draw the pattern. A laptop without a usable reader keeps the plain approval.

    macOS     Touch ID (LocalAuthentication)
    Windows   Windows Hello (it may offer the Hello PIN too)
    Linux     fprintd (fprintd-verify), with at least one enrolled finger
"""

from __future__ import annotations

import getpass
import shutil
import subprocess
import sys
import threading

TIMEOUT_S = 60.0


def available() -> bool:
    """Whether this laptop can check a fingerprint right now."""
    try:
        if sys.platform == "darwin":
            return _mac_available()
        if sys.platform == "win32":
            return _windows("check") == "Available"
        if sys.platform.startswith("linux"):
            return _linux_available()
    except Exception:  # noqa: BLE001 - no framework, no reader, no service: plain approval
        return False
    return False


def verify(reason: str) -> bool:
    """Asks for the fingerprint; True only on a match."""
    try:
        if sys.platform == "darwin":
            return _mac_verify(reason)
        if sys.platform == "win32":
            return _windows("verify", reason) == "Verified"
        if sys.platform.startswith("linux"):
            return _linux_verify()
    except Exception:  # noqa: BLE001 - a failed check never counts as a match
        return False
    return False


def approve(approved: bool, reason: str, *, check_available=available, check=verify,
            log=print) -> bool:
    """A biometric approval: the user's yes, then their fingerprint where the laptop has a reader."""
    if not approved:
        return False
    if not check_available():
        log("     (no fingerprint reader here: the approval alone counts)")
        return True
    log("     confirm with your fingerprint…")
    ok = check(reason)
    log("     fingerprint " + ("matched" if ok else "not confirmed: declined"))
    return ok


# --- macOS -----------------------------------------------------------------------------------------

_LA_POLICY_BIOMETRICS = 1  # LAPolicyDeviceOwnerAuthenticationWithBiometrics


def _mac_available() -> bool:
    from LocalAuthentication import LAContext

    ok, _error = LAContext.alloc().init().canEvaluatePolicy_error_(_LA_POLICY_BIOMETRICS, None)
    return bool(ok)


def _mac_verify(reason: str) -> bool:
    from LocalAuthentication import LAContext

    done, result = threading.Event(), [False]

    def reply(success, error) -> None:
        result[0] = bool(success)
        done.set()

    LAContext.alloc().init().evaluatePolicy_localizedReason_reply_(_LA_POLICY_BIOMETRICS, reason, reply)
    done.wait(TIMEOUT_S)
    return result[0]


# --- Windows ---------------------------------------------------------------------------------------

_WINDOWS_SCRIPT = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
$v = [Windows.Security.Credentials.UI.UserConsentVerifier,Windows.Security.Credentials.UI,ContentType=WindowsRuntime]
if ($args[0] -eq 'check') {
  Await ($v::CheckAvailabilityAsync()) ([Windows.Security.Credentials.UI.UserConsentVerifierAvailability])
} else {
  Await ($v::RequestVerificationAsync($args[1])) ([Windows.Security.Credentials.UI.UserConsentVerificationResult])
}
"""


def _windows(mode: str, reason: str = "") -> str:
    # Windows PowerShell 5 (powershell.exe) has the WinRT bridge; PowerShell 7 (pwsh) does not.
    shell = shutil.which("powershell") or "powershell"
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command",
                             f"& {{{_WINDOWS_SCRIPT}}} '{mode}' '{reason.replace(chr(39), chr(39) * 2)}'"],
                            capture_output=True, text=True, timeout=TIMEOUT_S + 30)
    return result.stdout.strip().splitlines()[-1].strip() if result.stdout.strip() else ""


# --- Linux -----------------------------------------------------------------------------------------

def _linux_available() -> bool:
    if not (shutil.which("fprintd-verify") and shutil.which("fprintd-list")):
        return False
    listed = subprocess.run(["fprintd-list", getpass.getuser()], capture_output=True, text=True, timeout=10)
    return listed.returncode == 0 and "finger" in listed.stdout.lower() and "no fingers" not in listed.stdout.lower()


def _linux_verify() -> bool:
    result = subprocess.run(["fprintd-verify"], capture_output=True, text=True, timeout=TIMEOUT_S)
    return result.returncode == 0 and "verify-match" in result.stdout
