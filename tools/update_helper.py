#!/usr/bin/env python
# -*- coding: utf-8 -*-
# ASCII-only source. Helper for daily update scripts (Windows .bat / Termux .sh).
#
# Purpose: keep shell scripts free of characters that cmd.exe mis-parses
# (< > | & inside quoted one-liners). All logic that used to be inlined
# lives here instead.
#
# v2.20.1: the lock now records the OWNER PID, not just a timestamp.
#   A crash / Ctrl+C / kill used to leave a directory behind, and every
#   later run reported "Cannot acquire lock" forever: the timestamp had
#   expired, but the directory could not be removed because a stray file
#   was left inside it. The exit code was 0, so Task Scheduler happily
#   reported success. Now lock-check detects a dead owner, clears the
#   ghost lock and lets the run proceed.
#
# v2.20.3: the log is now OVERWRITE mode, not append.
#   log-begin truncates the file at the start of every run and keeps ONE
#   previous copy in <logfile>.prev, so data/update.log always means
#   "this run only" instead of growing forever (79KB / 117B / 16KB ...).
#   log-begin also carries the last completed run forward as "prev_ok"
#   so a SKIPPED run does not silently erase the only success record.
#   The monthly all-symbol command is appended at the END of every run
#   (success or skip), which keeps it visible in check_task.bat's Tail 15
#   and survives log-rotate (rotate keeps the tail).

import errno
import io
import json
import os
import shutil
import sys
import time


# Written at the end of EVERY run. Pure ASCII: the .bat console is GBK.
# Kept short enough to fit inside check_task.bat's "-Tail 15".
MONTHLY_LINES = [
    "-" * 60,
    "  MONTHLY MAINTENANCE (once a month, NOT in the daily chain)",
    "      python tq.py update --all --periods 5,15,30,60",
    "  Daily update refreshes ONLY the NI main contract; 54 symbols need this.",
    "  Do NOT add --resume: it skips completed runs and returns 0 new bars.",
    "  ~11 min; incremental merge, older bars are kept. Then:",
    "      python ni.py backup --tier full",
    "-" * 60,
]


def _usage():
    sys.stdout.write(
        "usage: update_helper.py <command> [args]\n"
        "  lock-check  <lockdir> [hours]   exit 0 = free/stale, 1 = active\n"
        "  lock-take   <lockdir>           create lock + owner, 1 on fail\n"
        "  lock-clear  <lockdir>           remove lock dir (forced)\n"
        "  log-begin   <logfile>           OVERWRITE: backup .prev + header\n"
        "  log-head    <logfile>           alias of log-begin (compat)\n"
        "  log-skip    <logfile> <why>     append timestamped SKIPPED + hint\n"
        "  log-hint    <logfile>           append monthly maintenance block\n"
        "  log-verdict <logfile>           judge the LAST run only\n"
        "  log-tail    <logfile> <failed>  append Done + monthly hint\n"
        "  log-rotate  <logfile> [keep]    keep last N lines (default 3000)\n"
        "  status      <file> <failed>     write status file\n"
    )


def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read_lines(path):
    if not os.path.exists(path):
        return []
    try:
        return io.open(path, encoding="utf-8", errors="replace").read().splitlines()
    except Exception:
        return []


def _write_lines(path, lines):
    try:
        io.open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        return 0
    except Exception:
        return 1


# ---------------------------------------------------------------------------
# Process liveness. Pure stdlib: ctypes on Windows, kill(pid,0) elsewhere.
# On any doubt we report "alive" so we SKIP rather than risk two writers.
# ---------------------------------------------------------------------------
def _pid_alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return True
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                      wintypes.DWORD]
            k.OpenProcess.restype = wintypes.HANDLE
            k.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                             ctypes.POINTER(wintypes.DWORD)]
            k.GetExitCodeProcess.restype = wintypes.BOOL
            k.CloseHandle.argtypes = [wintypes.HANDLE]
            # PROCESS_QUERY_LIMITED_INFORMATION works across sessions.
            h = k.OpenProcess(0x1000, False, pid)
            if not h:
                # ERROR_ACCESS_DENIED means the process DOES exist.
                return ctypes.get_last_error() == 5
            try:
                code = wintypes.DWORD()
                ok = k.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                k.CloseHandle(h)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except OSError as e:
        return e.errno == errno.EPERM
    except Exception:
        return True


def _owner_pid():
    """The batch host (cmd.exe), which stays alive for the whole run."""
    try:
        p = os.getppid()
        if p and p != os.getpid():
            return int(p)
    except Exception:
        pass
    return os.getpid()


def _safe_clear(lockdir):
    """Remove a lock dir even when a stray file was left inside it."""
    if os.path.isdir(lockdir):
        try:
            shutil.rmtree(lockdir)
        except Exception:
            try:
                ts = os.path.join(lockdir, "lock.ts")
                if os.path.isfile(ts):
                    os.remove(ts)
                os.rmdir(lockdir)
            except Exception:
                pass
    # Termux keeps a sibling timestamp file next to the lock dir.
    sibling = lockdir + ".ts"
    if os.path.isfile(sibling):
        try:
            os.remove(sibling)
        except Exception:
            pass


def _load_owner(ts_path):
    """Accept both the new JSON owner and the old plain-epoch format."""
    lines = _read_lines(ts_path)
    if not lines:
        return None
    raw = lines[0].strip()
    try:
        d = json.loads(raw)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    try:
        return {"start": int(raw), "pid": 0}
    except Exception:
        return None


def cmd_lock_check(argv):
    if len(argv) < 3:
        return 2
    lockdir = argv[2]
    hours = 3.0
    if len(argv) > 3:
        try:
            hours = float(argv[3])
        except ValueError:
            hours = 3.0
    if not os.path.isdir(lockdir):
        return 0
    ts = os.path.join(lockdir, "lock.ts")
    owner = _load_owner(ts)
    if owner is None:
        _safe_clear(lockdir)
        sys.stdout.write("[*] stale lock cleared (unreadable owner)\n")
        return 0
    try:
        start = float(owner.get("start", 0))
        pid = int(owner.get("pid", 0) or 0)
    except Exception:
        _safe_clear(lockdir)
        sys.stdout.write("[*] stale lock cleared (bad owner fields)\n")
        return 0
    age_h = max(0.0, (time.time() - start) / 3600.0)
    if pid > 0 and not _pid_alive(pid):
        _safe_clear(lockdir)
        sys.stdout.write("[*] stale lock cleared (owner pid %d gone)\n" % pid)
        return 0
    if age_h >= hours:
        _safe_clear(lockdir)
        sys.stdout.write("[*] stale lock cleared (age %.1fh >= %.1fh)\n"
                         % (age_h, hours))
        return 0
    sys.stdout.write("[~] lock held by pid %d, age %.1fh\n" % (pid, age_h))
    return 1


def cmd_lock_take(argv):
    if len(argv) < 3:
        return 2
    lockdir = argv[2]
    _safe_clear(lockdir)
    try:
        os.makedirs(lockdir, exist_ok=True)
    except Exception:
        return 1
    owner = {
        "pid": _owner_pid(),
        "start": int(time.time()),
        "host": os.environ.get("COMPUTERNAME", os.uname().nodename
                               if hasattr(os, "uname") else "?"),
    }
    try:
        io.open(os.path.join(lockdir, "lock.ts"), "w",
                encoding="utf-8").write(json.dumps(owner, sort_keys=True))
    except Exception:
        return 1
    return 0


def cmd_lock_clear(argv):
    if len(argv) < 3:
        return 2
    _safe_clear(argv[2])
    return 0


# ---------------------------------------------------------------------------
# Log: OVERWRITE mode
# ---------------------------------------------------------------------------
def _last_done(lines):
    """Carry the last completed run into the new (truncated) log."""
    found = ""
    for ln in lines:
        s = ln.strip()
        if s.startswith("=== Done"):
            found = s[len("=== Done"):].strip().rstrip("=").strip()
    return found


def _begin(path):
    """Truncate for this run, keep ONE previous copy, preserve prev_ok."""
    lines = _read_lines(path)
    prev_ok = _last_done(lines)
    if lines:
        try:
            shutil.copyfile(path, path + ".prev")
        except Exception:
            pass
    out = [
        "=" * 60,
        "=== Start " + _stamp() + " ===",
        "  log mode: OVERWRITE (previous copy: update.log.prev)",
        "  prev_ok: " + (prev_ok if prev_ok else "none (no earlier completed run)"),
        "=" * 60,
    ]
    return _write_lines(path, out)


def cmd_log_begin(argv):
    if len(argv) < 3:
        return 2
    return _begin(argv[2])


def cmd_log_head(argv):
    """Compatibility alias used by update_daily.bat :runsteps."""
    return cmd_log_begin(argv)


def cmd_log_hint(argv):
    if len(argv) < 3:
        return 2
    lines = _read_lines(argv[2])
    lines.extend(MONTHLY_LINES)
    return _write_lines(argv[2], lines)


def cmd_log_skip(argv):
    """Timestamped marker + monthly hint. Caller must run log-begin first."""
    if len(argv) < 4:
        return 2
    path = argv[2]
    why = " ".join(argv[3:])
    lines = _read_lines(path)
    lines.append("--- SKIPPED " + _stamp() + ": " + why + " ---")
    lines.extend(MONTHLY_LINES)
    return _write_lines(path, lines)


def cmd_log_verdict(argv):
    """Judge ONLY the last run. Scanning the whole file for 'SKIPPED'
    used to report a stale warning forever after a single forced run."""
    if len(argv) < 3:
        return 2
    last = ""
    for ln in _read_lines(argv[2]):
        s = ln.strip()
        if s.startswith("=== Done") or s.startswith("--- SKIPPED"):
            last = s
    if not last:
        sys.stdout.write("   [~] no run marker found yet\n")
        return 0
    if last.startswith("--- SKIPPED"):
        sys.stdout.write("   [!] LAST RUN WAS SKIPPED - data may be stale\n")
        sys.stdout.write("       " + last + "\n")
        sys.stdout.write("       force: set FORCE=1 and rerun update_daily.bat\n")
        return 0
    sys.stdout.write("   [OK] last run completed: " + last + "\n")
    return 0


def cmd_log_tail(argv):
    if len(argv) < 4:
        return 2
    path = argv[2]
    failed = argv[3]
    lines = _read_lines(path)
    lines.append("=== Done " + _stamp() + "  failed=" + str(failed) + " ===")
    lines.extend(MONTHLY_LINES)
    return _write_lines(path, lines)


def cmd_log_rotate(argv):
    if len(argv) < 3:
        return 2
    path = argv[2]
    keep = 3000
    if len(argv) > 3:
        try:
            keep = int(argv[3])
        except ValueError:
            keep = 3000
    lines = _read_lines(path)
    if len(lines) <= keep:
        return 0
    return _write_lines(path, lines[-keep:])


def cmd_status(argv):
    if len(argv) < 4:
        return 2
    path = argv[2]
    failed = argv[3]
    lines = []
    lines.append("LAST_RUN=" + _stamp())
    lines.append("RESULT=" + str(failed))
    lines.append("DIR=" + os.getcwd())
    lines.append("LOCK=released")
    return _write_lines(path, lines)


def main(argv):
    if len(argv) < 2:
        _usage()
        return 2
    cmd = argv[1]
    table = {
        "lock-check": cmd_lock_check,
        "lock-take": cmd_lock_take,
        "lock-clear": cmd_lock_clear,
        "log-begin": cmd_log_begin,
        "log-head": cmd_log_head,
        "log-skip": cmd_log_skip,
        "log-hint": cmd_log_hint,
        "log-verdict": cmd_log_verdict,
        "log-tail": cmd_log_tail,
        "log-rotate": cmd_log_rotate,
        "status": cmd_status,
    }
    fn = table.get(cmd)
    if fn is None:
        _usage()
        return 2
    return fn(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
