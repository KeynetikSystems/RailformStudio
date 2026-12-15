# -*- coding: utf-8 -*-
"""Real-GUI regression test for command-set availability gating.

RAILFORM_MANUAL_TEST: needs a live GUI (FreeCADGui), so run_tests.py skips it.

Run OUTSIDE freecadcmd (FreeCADGui only exists in the GUI binary):

    & "C:\\Program Files\\FreeCAD 1.1\\bin\\freecad.exe" test_gui_commands.py

It recreates every curated command object and calls IsActive() in three
states -- no document, document with no selection, document with rail/
profile curves selected. Guards against the IsActive()-raises ->
button-greys-out class of bug (e.g. PanelCommand losing its `_id`, which
used to grey out every panel command in _PANEL_NEEDS_SELECTION). Prints
PASS/FAIL lines; a traceback on any IsActive is a failure.
"""

import os
import sys
import traceback

import FreeCAD
import FreeCADGui

RESULTS = []


def check(name, ok):
    RESULTS.append((name, ok))
    # flush=True: stdout is block-buffered when redirected to a file,
    # which made a hung run indistinguishable from a passing one.
    print(("%sPASS: %s" if ok else "%sFAIL: %s") % ("" if ok else "--> ", name),
          flush=True)


def build_instances():
    from rfstudio import commands

    out = []
    for cmd_id, (panel, menu, tip, icon) in commands._PANEL_COMMANDS.items():
        out.append((cmd_id, commands.PanelCommand(cmd_id, panel, menu, tip, icon)))
    for cmd_id, (menu, tip, icon) in commands._DELEGATE_META.items():
        if cmd_id == "RFS_ResetHealth":
            out.append((cmd_id, commands.HealthResetCommand()))
            continue
        try:
            out.append((cmd_id, commands.ProviderCommand(cmd_id, menu, tip, icon)))
        except Exception:
            out.append((cmd_id, None))  # missing provider chain -> caught below
    return out


def sweep(instances, label):
    """Every command's IsActive() must ANSWER (False is fine), never raise."""
    for cmd_id, inst in instances:
        if inst is None:
            check("%s IsActive: %s instance constructible" % (label, cmd_id), False)
            continue
        try:
            inst.IsActive()
            check("%s IsActive callable: %s" % (label, cmd_id), True)
        except Exception:
            print(traceback.format_exc())
            check("%s IsActive callable: %s" % (label, cmd_id), False)


def run():
    try:
        instances = build_instances()
        check("all %d curated commands instantiate" % len(instances), True)
        sweep(instances, "no-doc")
        by_id = dict(instances)
        check("SweepN disabled with no doc",
              not by_id["RFS_SweepN"].IsActive())

        import Part
        doc = FreeCAD.newDocument("gui_commands_probe")
        rails = []
        for y in (0.0, 2.5, 5.0):
            sp = Part.BSplineCurve()
            sp.interpolate([FreeCAD.Vector(0, y, 0), FreeCAD.Vector(5, y, 0),
                            FreeCAD.Vector(10, y, 0)])
            o = doc.addObject("Part::Feature", "Rail")
            o.Shape = sp.toShape()
            rails.append(o)
        prof = Part.BSplineCurve()
        prof.interpolate([FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(5, 2.5, 1),
                          FreeCAD.Vector(10, 5, 0)])
        passes = [FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(5, 2.5, 1),
                  FreeCAD.Vector(10, 5, 0)]
        ps = Part.BSplineCurve()
        ps.interpolate(passes)
        profile = doc.addObject("Part::Feature", "Profile")
        profile.Shape = ps.toShape()
        doc.recompute()
        FreeCADGui.activateWorkbench("RailformStudioWorkbench")

        sweep(instances, "no-selection")
        for o in rails + [profile]:
            FreeCADGui.Selection.addSelection(o)
        sweep(instances, "curves-selected")
        check("SweepN enabled with rails+profile selected",
              bool(by_id["RFS_SweepN"].IsActive()))

        # Extract sections / Sections to curves through the REAL commands,
        # and the objects must actually DRAW (a bare Part::FeaturePython has
        # no display mode -> the section curves were invisible).
        from rfstudio import parametric
        FreeCADGui.Selection.clearSelection()
        swn = parametric.make_surface("SweepN", doc)
        swn.Rails = rails
        swn.Profiles = [profile]
        doc.recompute()
        FreeCADGui.Selection.addSelection(swn)
        FreeCADGui.runCommand("RFS_ExtractSections")
        doc.recompute()
        secs = [o for o in doc.Objects
                if type(getattr(o, "Proxy", None)).__name__ == "ExtractSectionsFP"]
        check("RFS_ExtractSections created a Sections object", len(secs) == 1)
        if secs:
            sec = secs[0]
            check("Sections object has a display mode (draws in 3D)",
                  sec.ViewObject.DisplayMode not in (None, ""))
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(sec)
            FreeCADGui.runCommand("RFS_SectionCurves")
            kids = parametric.section_curve_children(sec)
            check("RFS_SectionCurves created one curve per section",
                  len(kids) == len(sec.Shape.Edges) > 0)
            check("Section curves have a display mode",
                  all(k.ViewObject.DisplayMode not in (None, "") for k in kids))
            sec.Count = 3
            doc.recompute()
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(sec)
            FreeCADGui.runCommand("RFS_SectionCurves")
            check("re-running Sections to curves removes extras",
                  len(parametric.section_curve_children(sec)) == 3)
    except Exception:
        print(traceback.format_exc())
        check("probe ran to completion", False)

    print("\nResults: %d/%d checks passed" % (
        sum(1 for _, ok in RESULTS if ok), len(RESULTS)), flush=True)
    if all(ok for _, ok in RESULTS):
        print("All tests passed!", flush=True)
    else:
        print("SOME CHECKS FAILED", flush=True)

    def close_all():
        try:
            FreeCADGui.Control.closeDialog()
        except Exception:
            pass
        try:
            doc = FreeCAD.getDocument("gui_commands_probe")
            FreeCAD.closeDocument("gui_commands_probe")
        except Exception:
            pass
        FreeCADGui.getMainWindow().close()

    from PySide import QtCore
    QtCore.QTimer.singleShot(500, close_all)


if os.name == "nt" and "freecadcmd" not in sys.executable.lower():
    from PySide import QtCore
    QtCore.QTimer.singleShot(1500, run)
else:
    print("This test needs the GUI binary: freecad.exe test_gui_commands.py")
