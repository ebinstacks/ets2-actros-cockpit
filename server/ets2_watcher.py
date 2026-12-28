"""
ETS2 Cockpit Auto-Launcher Watcher (Windows)
Lightweight silent background watcher (Win32 CreateToolhelp32Snapshot, <0.05% CPU):
  1. When eurotrucks2.exe starts: starts server.py on port 18765, sets up
     adb reverse, wakes the phone screen, and launches com.ets2.cockpit/.MainActivity.
  2. When eurotrucks2.exe quits: closes com.ets2.cockpit, stops server.py, and
     optionally opens a companion app configured in server/config.json.
  3. Never closes the dashboard if you opened it manually while ETS2 is off.
"""

import ctypes
from ctypes import wintypes
import json
import logging
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
SERVER_PY = APP_DIR / "server.py"
CONFIG_JSON = APP_DIR / "config.json"
LOG_FILE = APP_DIR / "watcher.log"

_CFG = {}
if CONFIG_JSON.exists():
    try:
        _CFG = json.loads(CONFIG_JSON.read_text(encoding="utf-8"))
    except Exception:
        _CFG = {}

ADB_EXE = shutil.which("adb") or _CFG.get("adbPath") or r"C:\Program Files\platform-tools\adb.exe"
_PYW = shutil.which("pythonw")
PYTHONW_EXE = Path(_PYW) if _PYW else Path(sys.executable)
PORT = int(_CFG.get("port", 18765))
ETS2_PKG = "com.ets2.cockpit"
ETS2_ACTIVITY = "com.ets2.cockpit/.MainActivity"
RETURN_PKG = str(_CFG.get("returnAppPackage", "")).strip()
RETURN_ACTIVITY = str(_CFG.get("returnAppActivity", "")).strip()
TARGET_EXE = "eurotrucks2.exe"
POLL_SECONDS = 2.0
PHONE_CHECK_SECONDS = 6.0

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8")],
    force=True,
)
log = logging.getLogger("ets2-watcher")

# ---------------------------------------------------------------------------
# Fast Win32 Process Enumeration (zero subprocess overhead)
# ---------------------------------------------------------------------------
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
CREATE_NO_WINDOW = 0x08000000


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


def find_ets2_pid() -> int:
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        return 0
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            return 0
        while True:
            if pe.szExeFile.lower() == TARGET_EXE:
                return int(pe.th32ProcessID)
            if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return 0


def is_server_running() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.6):
            return True
    except OSError:
        return False


def ensure_server_running() -> None:
    if is_server_running():
        return
    py = str(PYTHONW_EXE if PYTHONW_EXE.exists() else Path(sys.executable))
    log.info("Starting bridge server: %s %s", py, SERVER_PY)
    subprocess.Popen(
        [py, str(SERVER_PY)],
        cwd=str(APP_DIR),
        creationflags=CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
        close_fds=True,
    )
    for _ in range(15):
        if is_server_running():
            log.info("Bridge server is up on port %d", PORT)
            return
        time.sleep(0.4)


def run_adb(*args: str, timeout: float = 6.0) -> str:
    adb = ADB_EXE if Path(ADB_EXE).exists() else "adb"
    try:
        res = subprocess.run(
            [adb, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return (res.stdout or "").strip()
    except Exception as exc:
        log.debug("adb %s error: %s", args, exc)
        return ""


def phone_connected() -> bool:
    out = run_adb("devices")
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            return True
    return False


def is_in_foreground(pkg: str) -> bool:
    out = run_adb("shell", "dumpsys", "activity", "activities", timeout=8.0)
    for line in out.splitlines():
        if "topResumedActivity" in line or "mResumedActivity" in line:
            return pkg in line
    return False


def launch_ets2_app() -> bool:
    if not phone_connected():
        log.warning("ETS2 started, but no USB Android device is attached for auto-launch.")
        return False
    run_adb("reverse", f"tcp:{PORT}", f"tcp:{PORT}")
    # Wake screen if asleep (KEYCODE_WAKEUP = 224)
    run_adb("shell", "input", "keyevent", "224")
    # Launch ETS2 Cockpit app
    out = run_adb("shell", "am", "start", "-n", ETS2_ACTIVITY)
    log.info("Auto-launched ETS2 Cockpit: %s", out.replace("\n", " "))
    return "Error" not in out


def stop_server() -> None:
    """Stop server.py cleanly when ETS2 closes (restarted automatically on next launch)."""
    try:
        res = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | "
                "Where-Object { $_.CommandLine -like '*ets2-dashboard*server.py*' } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }",
            ],
            capture_output=True,
            timeout=8.0,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            log.info("Stopped bridge server (server.py) after ETS2 quit.")
    except Exception as exc:
        log.warning("Failed to stop server.py: %s", exc)


def close_ets2_app() -> None:
    """Force-stop the ETS2 Cockpit dashboard app on the phone."""
    if not phone_connected():
        return
    run_adb("shell", "am", "force-stop", ETS2_PKG)
    log.info("Closed ETS2 Cockpit app (%s).", ETS2_PKG)


def launch_return_app(skip_if_foreground: bool = True) -> bool:
    if not RETURN_PKG or not RETURN_ACTIVITY:
        return False
    if not phone_connected():
        log.warning("Return app launch skipped: no USB Android device is attached.")
        return False
    if skip_if_foreground and is_in_foreground(RETURN_PKG):
        log.info("Return app (%s) is already open on the phone.", RETURN_PKG)
        return True
    run_adb("shell", "input", "keyevent", "224")
    out = run_adb("shell", "am", "start", "-n", RETURN_ACTIVITY)
    log.info("Switched phone to %s: %s", RETURN_ACTIVITY, out.replace("\n", " "))
    return "Error" not in out


def acquire_single_instance_mutex():
    """Prevent duplicate watcher instances across logins/restarts."""
    mutex = kernel32.CreateMutexW(None, False, "Local\\ETS2CockpitWatcherMutex")
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return mutex


def main() -> None:
    if "--test-launch" in sys.argv:
        ensure_server_running()
        ok = launch_ets2_app()
        print("TEST ETS2 LAUNCH:", "OK" if ok else "FAILED")
        return

    if "--test-return" in sys.argv:
        ok = launch_return_app(skip_if_foreground=False)
        print("TEST RETURN APP LAUNCH:", "OK" if ok else "SKIPPED/FAILED")
        return

    mutex = acquire_single_instance_mutex()
    if mutex is None:
        return

    log.info(
        "ETS2 Cockpit Watcher started (ETS2 poll %.1fs, phone poll %.1fs, returnApp=%s)",
        POLL_SECONDS,
        PHONE_CHECK_SECONDS,
        RETURN_ACTIVITY or "none",
    )
    last_pid = 0
    was_phone_connected = False
    last_phone_check = 0.0

    if find_ets2_pid() == 0:
        time.sleep(3.0)

    while True:
        try:
            pid = find_ets2_pid()
            now = time.monotonic()

            if pid and pid != last_pid:
                log.info("Detected %s launched (PID %d)!", TARGET_EXE, pid)
                ensure_server_running()
                launch_ets2_app()
                last_pid = pid
            elif not pid and last_pid:
                log.info("%s closed (was PID %d). Closing dashboard.", TARGET_EXE, last_pid)
                close_ets2_app()
                stop_server()
                launch_return_app(skip_if_foreground=False)
                last_pid = 0

            if not pid and RETURN_PKG and (now - last_phone_check >= PHONE_CHECK_SECONDS):
                last_phone_check = now
                connected = phone_connected()
                if connected and not was_phone_connected:
                    if is_in_foreground(ETS2_PKG):
                        log.info("Phone connected, but ETS2 Cockpit is open manually -> leaving it alone.")
                    else:
                        log.info("Phone connected over USB while ETS2 is closed -> launching return app.")
                        launch_return_app(skip_if_foreground=True)
                was_phone_connected = connected
        except Exception as exc:
            log.warning("Watcher loop error: %s", exc)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
