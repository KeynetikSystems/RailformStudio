# -*- coding: utf-8 -*-
"""Recompute-outcome reporting for the parametric FeaturePython objects.

Every Railform feature records what its last recompute did in a read-only
`Status` property, and a feature that could NOT build ends up with an EMPTY
Shape.

Why this exists
---------------
Every `execute()` used to wrap its body in `except Exception as exc:
PrintError(...)` and leave `obj.Shape` untouched on failure. Two consequences,
both bad and both invisible in the UI:

  * a message in the Report view is easy to miss, and
  * keeping the previous shape means the tree looks healthy and the viewport
    shows a surface that no longer corresponds to the inputs -- a FAILED edit
    is indistinguishable from a successful one.

The `Thickness` group already did this correctly for one sub-feature
(`ThicknessStatus` + fall back to the plain surface); this module generalises
the same idea to the whole feature layer, including the "inputs are not
complete yet" case, which used to be a bare `return` with no explanation.

Gui-free on purpose (FreeCAD + Part only) so test_core.py can exercise it
headlessly: `rfstudio.parametric` imports FreeCADGui at module load and cannot
be imported by `freecadcmd`.

execute() contract after @reported_feature
------------------------------------------
  * return None  -> built: Shape replaced, Status = "OK"
  * return str   -> inputs incomplete/unsupported: Shape CLEARED, Status = the
                    message (an honest empty beats a stale, unrelated surface)
  * raise        -> Shape CLEARED, Status = "Failed: <reason>", reason printed

A build that succeeded by a degraded route (a guide-rail sweep falling back to
a plain loft, a weld that failed) reports through `built_with_warning()` and
keeps its shape.
"""

import FreeCAD
import Part

STATUS_PROP = "Status"
STATUS_OK = "OK"
WARN_PREFIX = "Built with warning: "
FAIL_PREFIX = "Failed: "


def ensure_status_props(obj):
    """Add the read-only `Status` property, if the object doesn't have it."""
    if STATUS_PROP in obj.PropertiesList:
        return
    obj.addProperty("App::PropertyString", STATUS_PROP, "Status",
                    "Outcome of the last recompute: OK, or why this feature "
                    "could not build (its Shape is then empty)")
    try:
        obj.setEditorMode(STATUS_PROP, 1)          # read-only in the editor
    except Exception:
        pass


def write_status(obj, text):
    """Set obj.Status, but only when it changed -- a no-op write inside
    execute() still costs a document touch."""
    try:
        ensure_status_props(obj)
        if getattr(obj, STATUS_PROP, "") == text:
            return
        setattr(obj, STATUS_PROP, text)
    except Exception:
        pass


def status_of(obj):
    return str(getattr(obj, STATUS_PROP, "") or "")


def built_with_warning(obj, text):
    """Record a successful build that took a degraded path. Uses a prefix the
    execute() wrapper recognises, so it is not overwritten with a bare "OK"."""
    write_status(obj, WARN_PREFIX + str(text))


def clear_shape(obj):
    """Empty the feature's Shape (used whenever it cannot correspond to the
    current inputs)."""
    try:
        obj.Shape = Part.Shape()
    except Exception:
        pass


def reported_feature(cls):
    """Class decorator: run a feature's execute() with uniform outcome
    reporting (see the module docstring for the contract).

    Apply it INSIDE `_thickness_surface_feature` (i.e. list it below it), so
    the thickness wrapper sees the cleared Shape and skips thickening a
    failure.
    """
    orig_execute = cls.execute

    def execute(self, obj):
        try:
            ensure_status_props(obj)
        except Exception:
            pass
        try:
            note = orig_execute(self, obj)
        except Exception as exc:
            write_status(obj, FAIL_PREFIX + str(exc))
            clear_shape(obj)
            FreeCAD.Console.PrintError(
                "Railform %s (%s): %s\n"
                % (getattr(obj, "Label", cls.Kind), cls.Kind, exc))
            return
        if note:
            write_status(obj, str(note))
            clear_shape(obj)
            return
        if not status_of(obj).startswith(WARN_PREFIX):
            write_status(obj, STATUS_OK)

    execute.__doc__ = orig_execute.__doc__
    cls.execute = execute
    return cls
