import sys
import time
import ctypes
import threading
import subprocess

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_AWAYMODE_REQUIRED = 0x00000040

_is_active = False
_thread = None


def _is_on_ac_power() -> bool:
    """Returns True if Windows laptop is plugged into AC charger (or unknown), False when running on battery."""
    if sys.platform != "win32":
        return True
    try:
        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_byte),
                ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", ctypes.c_ulong),
                ("BatteryFullLifeTime", ctypes.c_ulong),
            ]
        sps = SYSTEM_POWER_STATUS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            return sps.ACLineStatus != 0
    except Exception:
        pass
    return True


def _keep_awake_worker():
    global _is_active
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
    print("[PowerManager] 🛡️ Win32 24/7 Keep-Awake started (CPU & Network stay active continuously; display can dim).")
    while _is_active:
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass
        time.sleep(25)

def enable_always_on():
    """
    Prevents Windows 10/11 Modern Standby (S0) from suspending CPU or disconnecting Wi-Fi
    when the laptop lid is closed on charger. Enables Win32 Away Mode.
    """
    global _is_active, _thread
    if sys.platform != "win32":
        return

    if _is_active:
        return

    _is_active = True
    _thread = threading.Thread(target=_keep_awake_worker, daemon=True, name="PowerManagerKeepAwake")
    _thread.start()

    # Enforce AC & DC (battery) powercfg policies so Wi-Fi & CPU never disconnect in Standby
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        for idx_cmd in ("/setacvalueindex", "/setdcvalueindex"):
            # Networking connectivity in Standby: 1 = Enabled
            subprocess.run(["powercfg", idx_cmd, "SCHEME_CURRENT", "SUB_NONE", "f15576e8-98b7-4186-b944-eafa664402d9", "1"], capture_output=True, creationflags=flags)
            # Disconnected Standby Mode: 0 = Normal (not aggressive)
            subprocess.run(["powercfg", idx_cmd, "SCHEME_CURRENT", "SUB_NONE", "68afb2d9-ee95-47a8-8f50-4115088073b1", "0"], capture_output=True, creationflags=flags)
        subprocess.run(["powercfg", "/setactive", "SCHEME_CURRENT"], capture_output=True, creationflags=flags)
    except Exception:
        pass

def disable_always_on():
    global _is_active
    _is_active = False
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        except Exception:
            pass
