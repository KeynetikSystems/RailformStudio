# -*- coding: utf-8 -*-
"""Run every test module in this workbench, each under the interpreter it needs.

    python run_tests.py              # everything
    python run_tests.py core logic   # only suites whose path matches a filter

Why this exists
---------------
The suites need DIFFERENT interpreters: the core/geometry tests (`import
FreeCAD`) must run under `freecadcmd`, while the GUI static checkers fake
FreeCAD and Qt and run under plain Python. That meant they were started by hand
-- and in CI by a hand-maintained list of workflow steps. Hand-maintained lists
rot exactly one way: a new test module is added and simply never runs. That has
already happened here once (six `test_core.py` functions, and the two dead
`RFS_SurfaceReview` / `RFS_WorkflowGuide` commands they would have caught).

So: discover every `test_*.py` (plus `rfstudio/test_gui_imports.py`), pick the
interpreter from the file's own imports, run them all, and fail if any suite
fails or exits without producing a verdict line.

Exit status is 0 only if every suite passed.
"""

import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))

#: Suites outside the repo root (they live inside the package).
EXTRA_SUITES = [os.path.join("rfstudio", "test_gui_imports.py")]

#: A suite that needs FreeCAD is one that imports it at module level.
_FREECAD_IMPORT = re.compile(r"^\s*(?:import FreeCAD\b|from FreeCAD import)", re.M)

#: Suites that need a live GUI cannot run here at all. They say so in their
#: module docstring with this marker, and are reported as SKIP (a silent skip
#: would be the very "test that never runs" problem this script exists to
#: prevent, so the summary always prints them).
_MANUAL_MARKER = "RAILFORM_MANUAL_TEST"

#: Lines that prove a suite actually reached a verdict.
_VERDICT = re.compile(
    r"(tests done|tests passed|tests FAILED|all planted-bug checks|"
    r"All checks passed|SOME TESTS FAILED|ALL TESTS PASSED)", re.I)


def discover(filters):
    paths = sorted(glob.glob(os.path.join(ROOT, "test_*.py")))
    paths += [os.path.join(ROOT, p) for p in EXTRA_SUITES
              if os.path.exists(os.path.join(ROOT, p))]
    if filters:
        paths = [p for p in paths
                 if any(f.lower() in os.path.basename(p).lower() for f in filters)]
    return paths


def source_of(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def needs_freecad(source):
    return bool(_FREECAD_IMPORT.search(source))


def find_freecadcmd():
    """$FREECADCMD, then PATH, then a Windows-style install directory."""
    env = os.environ.get("FREECADCMD")
    if env and os.path.exists(env):
        return env
    for name in ("freecadcmd", "freecadcmd.exe", "FreeCADCmd", "FreeCADCmd.exe"):
        for d in os.environ.get("PATH", "").split(os.pathsep):
            cand = os.path.join(d, name)
            if d and os.path.exists(cand):
                return cand
    patterns = [
        "/usr/bin/freecadcmd", "/usr/local/bin/freecadcmd",
        "/usr/lib/freecad*/bin/freecadcmd",
        "C:/Program Files/FreeCAD*/bin/freecadcmd.exe",
        "/Applications/FreeCAD*.app/Contents/MacOS/freecadcmd",
    ]
    for pattern in patterns:
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


def main(argv):
    filters = [a for a in argv if not a.startswith("-")]
    paths = discover(filters)
    if not paths:
        print("no test modules matched %r" % (filters,))
        return 1

    freecadcmd = find_freecadcmd()
    results = []
    for path in paths:
        rel = os.path.relpath(path, ROOT)
        source = source_of(path)
        if _MANUAL_MARKER in source:
            print("SKIP %-34s (marked %s)" % (rel, _MANUAL_MARKER))
            results.append((rel, None, "needs a live GUI"))
            continue
        if needs_freecad(source):
            if not freecadcmd:
                # NOT a skip: silently not running the geometry suites is the
                # failure this script exists to prevent. Set FREECADCMD (or put
                # freecadcmd on PATH) if the autodetect misses your install.
                print("FAIL %-34s (needs freecadcmd, none found -- set "
                      "FREECADCMD or add it to PATH)" % rel)
                results.append((rel, False, "freecadcmd not found"))
                continue
            cmd = [freecadcmd, path]
        else:
            cmd = [sys.executable, path]

        print("=" * 72)
        print("RUN  %s\n     %s" % (rel, " ".join(cmd)))
        print("=" * 72)
        sys.stdout.flush()
        proc = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True,
                              errors="replace")
        out = proc.stdout or ""
        sys.stdout.write(out)
        sys.stdout.flush()
        # freecadcmd can exit 0 after a suite that printed a failure, so the
        # verdict line matters as much as the exit code.
        verdict = _VERDICT.search(out)
        failed = proc.returncode != 0 or not verdict or bool(
            re.search(r"\bFAIL(?:ED|URE)?\b", out))
        results.append((rel, not failed, "" if verdict else "no verdict line"))

    print("\n" + "=" * 72)
    bad = 0
    for rel, ok, note in results:
        if ok is None:
            state = "SKIP"
        else:
            state = "PASS" if ok else "FAIL"
            if not ok:
                bad += 1
        print("%-4s %s%s" % (state, rel, ("  (%s)" % note) if note else ""))
    print("=" * 72)
    if bad:
        print("%d suite(s) FAILED" % bad)
        return 1
    print("all suites passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
