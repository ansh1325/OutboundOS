"""Headless Windows background launcher for the Autonomous GTM Outreach Agent."""
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VENV_PYTHON = BASE_DIR / ".venv" / "Scripts" / "python.exe"
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "agent_daemon.log"
LOCK_FILE = LOG_DIR / "daemon_start.lock"
STOP_FLAG = LOG_DIR / "agent_stopped.flag"
PID_FILE = LOG_DIR / "daemon.pid"
PROMO_PID_FILE = LOG_DIR / "promo.pid"
TASK_NAME = "GTM_Autonomous_Agent_Watchdog"


def is_server_running(host: str = "127.0.0.1", port: int = 8000) -> bool:
    for endpoint in ("/api/scheduler/status", "/api/pool-stats"):
        try:
            with urllib.request.urlopen(f"http://{host}:{port}{endpoint}", timeout=5.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            continue
    return False


def _rotate_log_if_needed() -> None:
    """Keep daemon log bounded across months of autonomous restarts (cap 5 MB)."""
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 5 * 1024 * 1024:
            tail = LOG_FILE.read_bytes()[-524288:]
            LOG_FILE.write_bytes(b"... [log rotated >5MB] ...\n" + tail)
    except OSError:
        pass


def _write_pid(pid: int, path: Path = PID_FILE) -> None:
    try:
        path.write_text(str(pid), encoding="utf-8")
    except OSError:
        pass


def _kill_pid_file(path: Path) -> None:
    if not path.exists():
        return
    raw_pid = path.read_text(encoding="utf-8", errors="ignore").strip()
    if raw_pid.isdigit():
        pid = int(raw_pid)
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pid)],
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                os.kill(pid, 15)
        except OSError:
            pass
    try:
        path.unlink()
    except OSError:
        pass


def _stop_daemon() -> int:
    """Persists an explicit user stop flag and stops the running daemon until --start/--resume."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    STOP_FLAG.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")

    if sys.platform == "win32":
        subprocess.run(
            ["schtasks", "/End", "/TN", TASK_NAME],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    _kill_pid_file(PID_FILE)
    _kill_pid_file(PROMO_PID_FILE)

    with open(LOG_FILE, "a", encoding="utf-8") as log:
        log.write(f"\n=== [{time.strftime('%Y-%m-%d %H:%M:%S')}] GTM Agent explicitly stopped (--stop). ===\n")
    return 0


def _run_foreground_server() -> int:
    """Runs uvicorn directly inside pythonw.exe with automatic crash recovery until STOP_FLAG is set."""
    import faulthandler

    if STOP_FLAG.exists():
        return 0

    os.chdir(BASE_DIR)
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    os.environ["PYTHONIOENCODING"] = "utf-8"

    _write_pid(os.getpid())
    _rotate_log_if_needed()
    with open(LOG_FILE, "a", encoding="utf-8", buffering=1) as log_handle:
        log_handle.write(f"\n=== [{time.strftime('%Y-%m-%d %H:%M:%S')}] Starting GTM Agent Daemon (Task/Foreground) ===\n")
        log_handle.flush()
        # pythonw.exe sets sys.stdout/sys.stderr/sys.stdin to None; bind them cleanly.
        try:
            sys.stdin = open(os.devnull, "r", encoding="utf-8")
        except Exception:
            pass
        sys.stdout = log_handle
        sys.stderr = log_handle
        try:
            faulthandler.enable(file=log_handle, all_threads=True)
            faulthandler.dump_traceback_later(90, repeat=False, file=log_handle)
        except Exception:
            pass

        promo_proc = None
        try:
            print("[Daemon] Importing app & uvicorn...", flush=True)
            try:
                from core.power_manager import enable_always_on
                enable_always_on()
            except Exception as e:
                print(f"[Daemon] Power manager init notice: {e}", flush=True)
            import uvicorn
            import app as _app_mod
            try:
                faulthandler.cancel_dump_traceback_later()
            except Exception:
                pass

            promo_script = BASE_DIR / "scripts" / "promo_agent.py"
            if promo_script.exists():
                try:
                    _kill_pid_file(PROMO_PID_FILE)
                    promo_env = os.environ.copy()
                    promo_env["PYTHONIOENCODING"] = "utf-8"
                    promo_proc = subprocess.Popen(
                        [str(VENV_PYTHON), "-u", str(promo_script), "--daemon"],
                        cwd=str(BASE_DIR),
                        env=promo_env,
                        stdin=subprocess.DEVNULL,
                        stdout=log_handle,
                        stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        close_fds=True,
                    )
                    _write_pid(promo_proc.pid, PROMO_PID_FILE)
                except Exception as pe:
                    print(f"[Daemon] Promo worker start notice: {pe}", flush=True)

            while not STOP_FLAG.exists():
                if is_server_running():
                    print("[Daemon] Port 8000 already active; yielding supervisor loop.", flush=True)
                    break
                if promo_script.exists() and (promo_proc is None or promo_proc.poll() is not None):
                    try:
                        promo_env = os.environ.copy()
                        promo_env["PYTHONIOENCODING"] = "utf-8"
                        promo_proc = subprocess.Popen(
                            [str(VENV_PYTHON), "-u", str(promo_script), "--daemon"],
                            cwd=str(BASE_DIR),
                            env=promo_env,
                            stdin=subprocess.DEVNULL,
                            stdout=log_handle,
                            stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            close_fds=True,
                        )
                        _write_pid(promo_proc.pid, PROMO_PID_FILE)
                    except Exception:
                        pass
                _rotate_log_if_needed()
                print("[Daemon] Starting persistent uvicorn supervisor on 0.0.0.0:8000...", flush=True)
                try:
                    uvicorn.run(
                        _app_mod.app,
                        host="0.0.0.0",
                        port=8000,
                        use_colors=False,
                        log_level="info",
                    )
                except Exception as exc:
                    import traceback
                    log_handle.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] uvicorn exited with error: {exc!r}\n")
                    traceback.print_exc(file=log_handle)
                    log_handle.flush()

                if STOP_FLAG.exists():
                    break
                print("[Daemon] uvicorn exited unexpectedly; restarting in 5s (keep-alive active)...", flush=True)
                time.sleep(5)
            return 0
        except Exception as exc:
            import traceback
            log_handle.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] FATAL supervisor startup error: {exc!r}\n")
            traceback.print_exc(file=log_handle)
            log_handle.flush()
            return 1
        finally:
            if promo_proc is not None and promo_proc.poll() is None:
                try:
                    promo_proc.terminate()
                except Exception:
                    pass
            try:
                if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    PID_FILE.unlink()
                LOCK_FILE.unlink(missing_ok=True)
            except OSError:
                pass


def main() -> int:
    args = sys.argv[1:]
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if "--stop" in args:
        return _stop_daemon()

    if "--start" in args or "--resume" in args:
        try:
            STOP_FLAG.unlink(missing_ok=True)
        except OSError:
            pass

    if STOP_FLAG.exists():
        # Respect explicit user --stop across reboots and 10-min watchdog ticks until --start/--resume
        return 0

    if not VENV_PYTHON.exists():
        with open(LOG_FILE, "a", encoding="utf-8") as log:
            log.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] ERROR: Missing {VENV_PYTHON}\n")
        return 1

    if is_server_running():
        return 0

    # Prevent race conditions if triggered twice in quick succession at logon
    if LOCK_FILE.exists() and (time.time() - LOCK_FILE.stat().st_mtime) < 20:
        return 0
    try:
        LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass

    if "--foreground" in args:
        try:
            return _run_foreground_server()
        finally:
            try:
                LOCK_FILE.unlink(missing_ok=True)
            except OSError:
                pass

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    _rotate_log_if_needed()

    log_handle = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    log_handle.write(f"\n=== [{time.strftime('%Y-%m-%d %H:%M:%S')}] Starting GTM Agent Daemon ===\n")
    log_handle.flush()

    base_flags = 0
    if sys.platform == "win32":
        base_flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        breakaway_flags = base_flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    else:
        breakaway_flags = 0

    cmd = [str(VENV_PYTHON), "-u", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=breakaway_flags,
            close_fds=True,
        )
    except OSError:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=base_flags,
            close_fds=True,
        )
    _write_pid(proc.pid, PID_FILE)
    promo_script = BASE_DIR / "scripts" / "promo_agent.py"
    if promo_script.exists():
        try:
            _kill_pid_file(PROMO_PID_FILE)
            promo_proc = subprocess.Popen(
                [str(VENV_PYTHON), "-u", str(promo_script), "--daemon"],
                cwd=str(BASE_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                creationflags=base_flags,
                close_fds=True,
            )
            _write_pid(promo_proc.pid, PROMO_PID_FILE)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

