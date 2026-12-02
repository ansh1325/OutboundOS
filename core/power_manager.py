import sys
import time
import threading
import subprocess

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_AWAYMODE_REQUIRED = 0x00000040

_is_active = False
_thread = None

class _SYSTEM_POWER_STATUS(ctypes.Structure if False else object):
    pass


def _is_on_ac_power() -> bool:
    """Returns True if Windows laptop is plugged into AC charger (or unknown), False when running on battery."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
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
            # ACLineStatus: 0 = Offline (Battery), 1 = Online (AC), 255 = Unknown
            return sps.ACLineStatus != 0
    except Exception:
        pass
    return True


def _keep_awake_worker():
    global _is_active
    import ctypes
    ac_flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
    print("[PowerManager] 🛡️ Win32 AC-Aware Keep-Awake started (allows display sleep & respects battery).")
    on_battery_released = False
    while _is_active:
        try:
            if _is_on_ac_power():
                ctypes.windll.kernel32.SetThreadExecutionState(ac_flags)
                on_battery_released = False
            elif not on_battery_released:
                # Never force laptop awake on battery! Release execution state immediately.
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
                on_battery_released = True
        except Exception:
            pass
        time.sleep(30)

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

    # Also enforce AC powercfg policies for S0 network connectivity
    try:
        # Networking connectivity in Standby: 1 = Enabled
        subprocess.run(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", "SUB_NONE", "f15576e8-98b7-4186-b944-eafa664402d9", "1"], capture_output=True)
        # Disconnected Standby Mode: 0 = Normal (not aggressive)
        subprocess.run(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", "SUB_NONE", "68afb2d9-ee95-47a8-8f50-4115088073b1", "0"], capture_output=True)
        # Commit scheme
        subprocess.run(["powercfg", "/setactive", "SCHEME_CURRENT"], capture_output=True)
    except Exception:
        pass

def disable_always_on():
    global _is_active
    _is_active = False
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        except Exception:
            pass
