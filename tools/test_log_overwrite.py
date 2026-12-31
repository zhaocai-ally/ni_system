#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Standalone checks for v2.20.3 (overwrite-mode daily log).

Run from the project root:
    python tools/test_log_overwrite.py

No network, no writes outside a temporary directory. ASCII-only source.
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
HELPER = os.path.join(ROOT, "tools", "update_helper.py")
BAT = os.path.join(ROOT, "update_daily.bat")
SH = os.path.join(ROOT, "update_daily.sh")
CHECK = os.path.join(ROOT, "check_task.bat")

MONTHLY_CMD = "python tq.py update --all --periods 5,15,30,60"
PASS = []
FAIL = []


def ck(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK   " if cond else "  FAIL ") + name + (("  " + str(extra)) if extra else ""))


def helper(*args):
    p = subprocess.run([sys.executable, HELPER] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def rd(path):
    return io.open(path, encoding="utf-8", errors="replace").read()


def main():
    print("=" * 60)
    print("  v2.20.3  overwrite-mode log checks")
    print("=" * 60)

    # ---------- static: helper ----------
    hb = open(HELPER, "rb").read()
    ck("helper source is pure ASCII", all(x < 128 for x in hb))
    ck("helper compiles", subprocess.run(
        [sys.executable, "-m", "py_compile", HELPER],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0)

    # ---------- static: .bat ----------
    bb = open(BAT, "rb").read()
    ck("bat CRLF only", bb.count(b"\r\n") > 0 and
       bb.count(b"\n") == bb.count(b"\r\n"),
       "%d CRLF" % bb.count(b"\r\n"))
    ck("bat pure ASCII", all(x < 128 for x in bb))
    bs = bb.decode("ascii")
    ck("bat: locked branch calls log-begin before log-skip",
       "log-begin \"%LOG%\"\n%PY% \"%HELPER%\" log-skip \"%LOG%\" \"lock held" in bs.replace("\r\n", "\n"))
    ck("bat: takelock-fail branch calls log-begin",
       bs.count('%PY% "%HELPER%" log-begin "%LOG%"') == 2)
    ck("bat: runsteps still calls log-head", 'log-head "%LOG%"' in bs)
    # goto / label sanity
    labels = set(re.findall(r"(?m)^:([A-Za-z0-9_]+)", bs))
    gotos = set(re.findall(r"goto\s+([A-Za-z0-9_]+)", bs, re.I)) - {"EOF"}
    dangling = gotos - labels - {"havehelper"}  # havehelper is a label too
    ck("bat: no dangling goto", not dangling, str(sorted(dangling)))
    ck("bat: hint text is NOT duplicated in the bat", MONTHLY_CMD not in bs)

    # ---------- static: check_task.bat ----------
    cb = open(CHECK, "rb").read()
    ck("check_task CRLF only", cb.count(b"\n") == cb.count(b"\r\n"))
    ck("check_task pure ASCII", all(x < 128 for x in cb))
    ck("check_task shows previous copy", ".prev" in cb.decode("ascii"))

    # ---------- static: .sh ----------
    shb = open(SH, "rb").read()
    ck("sh has no CRLF", b"\r\n" not in shb)
    ck("sh bash -n syntax", subprocess.run(
        ["bash", "-n", SH], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE).returncode == 0)
    ss = shb.decode("utf-8")
    ck("sh: log_begin defined", "log_begin() {" in ss)
    ck("sh: log_hint defined", "log_hint() {" in ss)
    ck("sh: log_begin called before exec redirect",
       ss.index("log_begin\n") < ss.index("exec >>\"$LOG\""))
    ck("sh: exec still appends", 'exec >>"$LOG" 2>&1' in ss and "tee -a" in ss)
    ck("sh: dry-run uses a separate log", "update.dryrun.log" in ss)
    ck("sh: crontab no longer writes the log", ">/dev/null 2>&1" in ss and
       "每日更新.sh >>$LOG" not in ss)
    ck("sh: monthly command in hint", MONTHLY_CMD in ss)
    ck("sh: skip branches emit hint", ss.count("log_hint") >= 3)
    ck("sh: standard Done marker", '=== Done $(date' in ss)

    # ---------- functional: helper ----------
    tmp = tempfile.mkdtemp(prefix="logov_")
    try:
        log = os.path.join(tmp, "update.log")
        old = ["=" * 60, "=== Start 2026-11-09 21:29:38 ===",
               "--- Daily bars ---", "[OK] ni.py history --do update"]
        old += ["  filler line %d" % i for i in range(400)]
        old += ["=== Done 2026-11-09 21:34:02  failed=0 ===",
                "-" * 60, "  MONTHLY MAINTENANCE ..."]
        io.open(log, "w", encoding="utf-8").write("\n".join(old) + "\n")

        rc, _ = helper("log-begin", log)
        ck("log-begin returns 0", rc == 0)
        cur = rd(log)
        ck("log-begin truncates (no old filler)", "filler line" not in cur)
        ck("log-begin writes <= 5 header lines", len(cur.splitlines()) <= 5,
           len(cur.splitlines()))
        ck("log-begin carries prev_ok", "2026-11-09 21:34:02" in cur and
           "prev_ok:" in cur)
        ck("prev_ok line cannot fool log-verdict",
           not any(x.strip().startswith("=== Done") for x in cur.splitlines()))
        prev = log + ".prev"
        ck("one previous copy is kept", os.path.isfile(prev) and
           "filler line 399" in rd(prev))

        # simulate bat steps appending
        with io.open(log, "a", encoding="utf-8") as f:
            f.write("--- Daily bars ---\n")
            f.write("    [OK] ni.py history --do update\n")
            f.write("--- Auto backup ---\n")
            f.write("    [OK] ni.py autobackup\n")

        rc, _ = helper("log-tail", log, "0")
        ck("log-tail returns 0", rc == 0)
        cur = rd(log)
        ck("Done marker present", "=== Done " in cur and "failed=0" in cur)
        ck("monthly command present", MONTHLY_CMD in cur)
        tail15 = cur.splitlines()[-15:]
        ck("monthly command visible in Tail 15",
           any(MONTHLY_CMD in x for x in tail15))
        ck("monthly block ends at EOF", cur.rstrip().endswith("-" * 60))
        ck("--resume warning present", "--resume" in cur and "0 new bars" in cur)
        ck("backup follow-up present", "backup --tier full" in cur)

        rc, out = helper("log-verdict", log)
        ck("verdict says last run completed", "[OK] last run completed" in out,
           out.strip())

        # rotate keeps the tail, so the hint survives
        rc, _ = helper("log-rotate", log, "12")
        ck("log-rotate returns 0", rc == 0)
        ck("monthly command survives rotate", MONTHLY_CMD in rd(log))

        # ---- second run: SKIPPED ----
        rc, _ = helper("log-begin", log)
        ck("second log-begin returns 0", rc == 0)
        cur = rd(log)
        ck("second run truncates previous steps", "Auto backup" not in cur)
        ck("second run still carries prev_ok", "prev_ok:" in cur and
           "2026-11-09" in cur)
        rc, _ = helper("log-skip", log, "cannot acquire lock")
        ck("log-skip returns 0", rc == 0)
        cur = rd(log)
        ck("SKIPPED carries a timestamp",
           bool(re.search(r"--- SKIPPED \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", cur)))
        ck("monthly command present on skip too", MONTHLY_CMD in cur)
        ck("monthly command in Tail 15 on skip",
           any(MONTHLY_CMD in x for x in cur.splitlines()[-15:]))
        rc, out = helper("log-verdict", log)
        ck("verdict says SKIPPED", "LAST RUN WAS SKIPPED" in out, out.strip())
        ck("SKIPPED prev copy kept", os.path.isfile(prev) and
           "=== Done" in rd(prev))

        # ---- hint block cannot be mistaken for a run marker ----
        import importlib.util
        spec = importlib.util.spec_from_file_location("uh", HELPER)
        uh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(uh)
        ck("no hint line starts with a run marker",
           not any(x.strip().startswith("=== Done") or
                   x.strip().startswith("--- SKIPPED")
                   for x in uh.MONTHLY_LINES))
        ck("hint block fits in Tail 15", len(uh.MONTHLY_LINES) + 1 <= 15)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("-" * 60)
    print("  PASS %d   FAIL %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("   - " + f)
    print("=" * 60)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
