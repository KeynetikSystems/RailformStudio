# -*- coding: utf-8 -*-
"""Parametric surface objects (Part::FeaturePython) driven by our own OCCT core.

Each object stores LINKS to its input curves, so moving a rail recomputes the
surface automatically -- the re-editable, parametric model that Curves' fire-and-
forget commands lack. All geometry comes from rfstudio.core (Gui-free, verified
headless); this module is the FreeCAD object/viewprovider wiring on top.

GUI-only (ViewProvider needs the Gui); the geometry it calls is not.
"""

import os
import FreeCAD
import FreeCADGui
import Part

from rfstudio import core
from rfstudio import groups
from rfstudio.mirror import mirror_shape, plane_base_normal


def _icon(name):
    return os.path.join(os.path.dirname(__file__), "resources", name)


# Tree/view-provider icon per object Kind. Without a getIcon() the objects fall
# back to the generic Part::FeaturePython icon (the "Part" box in the tree);
# CurveVP/SurfaceVP.getIcon() map the object's Kind to its toolbar glyph here.
_KIND_ICON = {
    # curves
    "InterpCurve": "rfs_interp.svg", "ControlCurve": "rfs_controlcurve.svg",
    "ApproxCurve": "rfs_approx.svg", "Polyline": "rfs_polyline.svg",
    "BezierCurve": "rfs_bezier.svg", "PolylineFillet": "rfs_polyfillet.svg",
    "JoinCurve": "rfs_join.svg",
    # surfaces
    "Loft": "rfs_loft.svg", "Gordon": "rfs_gordon.svg", "Coons": "rfs_coons.svg",
    "Sweep": "rfs_sweep.svg", "Fill": "rfs_fill.svg", "Match": "rfs_match.svg",
    "Offset": "rfs_offset.svg", "Thicken": "rfs_thicken.svg",
    "Shell": "rfs_shell.svg", "ExtendSurf": "rfs_extend.svg",
    "BlendSurf": "rfs_blend.svg",
    "N_sidedPatch": "rfs_patch44.svg",
    "Mirror": "rfs_mirror.svg", "MirrorGroup": "rfs_mirror.svg",
}


def _drop_obsolete_props(obj, names):
    """Remove properties the class no longer defines. They survive in saved
    documents (FreeCAD restores every property it finds) and would otherwise
    sit in the property editor as controls nothing reads."""
    props = obj.PropertiesList
    for name in names:
        if name not in props:
            continue
        try:
            obj.removeProperty(name)
        except Exception:
            pass


def _kind_icon(kind, fallback):
    """Absolute path to the icon for `kind`, or `fallback` if unknown/missing."""
    path = _icon(_KIND_ICON.get(kind, fallback))
    return path if os.path.exists(path) else _icon(fallback)


def _first_edge(obj):
    shp = getattr(obj, "Shape", None)
    if shp is None or not shp.Edges:
        return None
    return shp.Edges[0]


def _first_face(obj):
    shp = getattr(obj, "Shape", None)
    if shp is None or not shp.Faces:
        return None
    return shp.Faces[0]


def _preview_n(proxy_self, n, cap=8):
    """Coarse-preview sampling cap: while the owning panel is mid-drag
    (it sets `proxy._preview = True` for a preview build, cleared by
    the exact recompute), expensive sampled executes build at
    min(n, cap) stations instead of the full Samples value. The exact
    build on settle uses the real value. SW/NX-style cheap preview."""
    try:
        n = int(n)
    except Exception:
        return n
    if getattr(proxy_self, "_preview", False):
        return max(2, min(n, int(cap)))
    return n


# (The old _two_rail_sweep shim is gone: it existed only to keep the
# blending/parametrization/extend arguments alive after the native skin
# replaced libS2R, and nothing ever called it. The Sweep object calls
# core.two_rail_sweep directly.)


# --------------------------------------------------------------------------- #
class _BaseFP(object):
    Kind = "Surface"

    def dumps(self):
        return None

    def loads(self, state):
        return None

    def onChanged(self, obj, prop):
        pass

    def onDocumentRestored(self, obj):
        """Documents saved before a property existed get it here. FreeCAD
        does NOT re-run __init__ on load, so every property added to a class
        needs this hook or old files silently lack it (see the Schedule /
        Status/Thickness groups below)."""
        try:
            _ensure_status_props(obj)
        except Exception:
            pass

    def compute(self, obj, points):
        """Pure preview hook: build a Part.Shape from a CANDIDATE point
        list (e.g. mid-drag, before the point is committed to obj.Points)
        without touching obj itself. Used by panel_curve.CurvePanel and
        editmode.PointEditor for the live drag-preview line.

        Default: None (no preview) for any kind that doesn't override
        this -- e.g. PolylineFillet, which has no per-point drag preview
        concept. Point-defined curve kinds (InterpCurve/ControlCurve/
        ApproxCurve/Polyline/BezierCurve) override this below.
        """
        return None


# --------------------------------------------------------------------------- #
# Recompute outcome reporting (Status property + shape clearing).
#
# The machinery lives in rfstudio.feature_status, which is Gui-free so
# test_core.py can verify it headlessly. These aliases keep the call sites in
# this module (and any code that imported them from here) unchanged.
from rfstudio.feature_status import (
    built_with_warning as _built_with_warning,
    ensure_status_props as _ensure_status_props,
    reported_feature as _reported_feature,
)


# --------------------------------------------------------------------------- #
# Virtual thickness: every free-form SURFACE feature can carry a Thickness
# (default 0 = pure surface, behaviour unchanged). When > 0 the feature's
# freshly built surface is run through core.thicken_checked and the SOLID
# becomes obj.Shape; the zero-thickness surface is rebuilt on every recompute,
# so the feature stays fully editable and never compounds offsets. If the
# offset fails the surface is kept and ThicknessStatus says why.
def _ensure_thickness_props(obj):
    props = obj.PropertiesList
    if "Thickness" not in props:
        obj.addProperty("App::PropertyFloat", "Thickness", "Thickness",
                        "Virtual wall thickness (0 = plain surface). "
                        "Builds a solid from the surface on recompute.")
        obj.Thickness = 0.0
    if "ThicknessMode" not in props:
        obj.addProperty("App::PropertyEnumeration", "ThicknessMode",
                        "Thickness",
                        "Which side(s) of the surface the wall grows to")
        obj.ThicknessMode = list(core.THICKNESS_MODES)
        obj.ThicknessMode = "Outward"
    if "ThicknessStatus" not in props:
        obj.addProperty("App::PropertyString", "ThicknessStatus", "Thickness",
                        "Result of the last thickening attempt")
        try:
            obj.setEditorMode("ThicknessStatus", 1)     # read-only
        except Exception:
            pass


def _thickness_surface_feature(cls):
    """Class decorator: add the Thickness props in __init__, restore them
    on old documents, and post-process execute()'s freshly built surface."""
    orig_init, orig_exec = cls.__init__, cls.execute

    def __init__(self, obj):
        orig_init(self, obj)
        _ensure_thickness_props(obj)

    def onDocumentRestored(self, obj):
        try:
            _ensure_thickness_props(obj)
            _ensure_status_props(obj)
        except Exception:
            pass
        # Classes may retire properties (see Sweep2RailFP.OBSOLETE_PROPS):
        # drop the leftovers here, since FreeCAD restores every property
        # found in the saved file whether or not the class still declares it.
        try:
            _drop_obsolete_props(obj, getattr(cls, "OBSOLETE_PROPS", ()))
        except Exception:
            pass

    def execute(self, obj):
        try:
            before = obj.Shape
        except Exception:
            before = None
        orig_exec(self, obj)
        if "Thickness" not in obj.PropertiesList:
            return
        shape = obj.Shape
        # Only post-process a surface this execute() actually rebuilt; an
        # early return leaves obj.Shape untouched (possibly already thick).
        if shape is None or shape.isNull() or (
                before is not None and not before.isNull()
                and shape.isSame(before)):
            return
        result, status = core.thicken_checked(
            shape, float(obj.Thickness), str(obj.ThicknessMode))
        if result is not shape:
            obj.Shape = result
        if obj.ThicknessStatus != status:
            obj.ThicknessStatus = status
        if status.startswith("failed"):
            FreeCAD.Console.PrintWarning(
                "Railform %s: thickness %s\n" % (cls.Kind, status))

    cls.__init__ = __init__
    cls.execute = execute
    cls.onDocumentRestored = onDocumentRestored
    return cls


@_thickness_surface_feature
@_reported_feature
class LoftFP(_BaseFP):
    Kind = "Loft"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Profiles", "Loft",
                        "Cross-section profiles to loft through (>= 2), in order")
        obj.addProperty("App::PropertyLinkList", "GuideRails", "Loft",
                        "Optional guide rails that constrain the loft path")
        obj.addProperty("App::PropertyEnumeration", "Continuity", "Loft",
                        "Cross-section smoothness")
        obj.Continuity = ["G0 (ruled)", "G1/G2 (smooth)"]
        obj.Continuity = "G1/G2 (smooth)"
        obj.addProperty("App::PropertyBool", "Closed", "Loft",
                        "Close the loft back to the first profile")
        obj.addProperty("App::PropertyBool", "Solid", "Loft",
                        "Build a solid instead of a shell (caps the ends)")
        obj.addProperty("App::PropertyIntegerConstraint", "MaxDegree", "Loft",
                        "Maximum surface degree along the loft direction")
        obj.MaxDegree = (5, 1, 8, 1)
        obj.addProperty("App::PropertyBool", "ShowInputs", "Loft",
                        "Keep the source Profiles/GuideRails visible "
                        "instead of auto-hiding them once the loft builds")
        obj.ShowInputs = False

    def execute(self, obj):
        # GuideRails: one rail = pipe sweep, two = two-rail sweep, 3+ = the
        # anchored multi-rail sweep. Any of those failing falls back to a
        # plain loft through the profiles (recorded as a warning, not a
        # silent success).
        rails = [e for e in (_first_edge(o) for o in (obj.GuideRails or []))
                 if e]
        profiles = [e for e in (_first_edge(o) for o in (obj.Profiles or []))
                    if e]
        if not profiles:
            return "add at least one profile curve to loft through"
        if rails:
            try:
                if len(rails) == 1:
                    obj.Shape = core.single_rail_sweep(
                        rails[0], profiles, n_rail=_preview_n(self, 40, 16), n_prof=_preview_n(self, 20, 8))
                elif len(rails) == 2:
                    obj.Shape = core.two_rail_sweep(
                        rails[0], rails[1], profiles,
                        n_rail=_preview_n(self, 40, 16), n_prof=_preview_n(self, 20, 8))
                else:
                    obj.Shape = core.multi_rail_sweep(
                        rails, profiles, n_rail=_preview_n(self, 40, 16), n_prof=_preview_n(self, 20, 8))
                groups.apply_input_visibility(obj, ["Profiles", "GuideRails"])
                return None
            except Exception as exc:
                _built_with_warning(
                    obj, "guide-rail sweep failed (%s), so this is a plain "
                         "loft through the profiles" % exc)
                FreeCAD.Console.PrintWarning(
                    "Railform Loft: guide-rail sweep failed (%s), "
                    "falling back to plain loft.\n" % exc)
        shapes = [o.Shape for o in (obj.Profiles or [])
                  if getattr(o, "Shape", None)]
        if len(shapes) < 2:
            return ("a Loft needs at least 2 profiles (have %d) -- add "
                    "another profile curve" % len(shapes))
        obj.Shape = core.loft(
            shapes,
            solid=bool(obj.Solid),
            ruled=str(obj.Continuity).startswith("G0"),
            closed=bool(obj.Closed),
            max_degree=int(obj.MaxDegree))
        groups.apply_input_visibility(obj, ["Profiles", "GuideRails"])


@_thickness_surface_feature
@_reported_feature
class GordonFP(_BaseFP):
    Kind = "Gordon"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "UCurves", "Gordon",
                        "Curves running in the U direction (at least 2)")
        obj.addProperty("App::PropertyLinkList", "VCurves", "Gordon",
                        "Curves running in the V direction (at least 2)")
        obj.addProperty("App::PropertyIntegerConstraint", "Samples", "Gordon",
                        "Sample count for the curve-curve intersection search "
                        "(higher = more accurate on tightly-curved networks)")
        obj.Samples = (24, 8, 96, 1)
        obj.addProperty("App::PropertyBool", "ShowInputs", "Gordon",
                        "Keep the source U/V curves visible instead of "
                        "auto-hiding them once the surface builds")
        obj.ShowInputs = False

    def execute(self, obj):
        u = [e for e in (_first_edge(o) for o in obj.UCurves) if e]
        v = [e for e in (_first_edge(o) for o in obj.VCurves) if e]
        if len(u) < 2 or len(v) < 2:
            return ("a Gordon surface needs at least 2 U curves and 2 V "
                    "curves (have %d U, %d V)" % (len(u), len(v)))
        obj.Shape = core.gordon_network(u, v,
                                        samples_per_curve=_preview_n(self, obj.Samples, 10))
        groups.apply_input_visibility(obj, ["UCurves", "VCurves"])
        return None


@_thickness_surface_feature
@_reported_feature
class CoonsFP(_BaseFP):
    Kind = "Coons"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Boundaries", "Coons",
                        "Exactly 4 boundary curves (any order)")
        obj.addProperty("App::PropertyIntegerConstraint", "Samples", "Coons",
                        "Surface sampling density")
        obj.Samples = (24, 6, 200, 1)
        obj.addProperty("App::PropertyBool", "ShowInputs", "Coons",
                        "Keep the 4 source boundary curves visible instead "
                        "of auto-hiding them once the patch builds")
        obj.ShowInputs = False

    def execute(self, obj):
        edges = [e for e in (_first_edge(o) for o in obj.Boundaries) if e]
        if len(edges) != 4:
            return ("a Coons patch needs exactly 4 boundary curves (have "
                    "%d)" % len(edges))
        obj.Shape = core.coons_patch(edges, n=_preview_n(self, obj.Samples, 8))
        groups.apply_input_visibility(obj, ["Boundaries"])
        return None


@_thickness_surface_feature
@_reported_feature
class Sweep2RailFP(_BaseFP):
    Kind = "Sweep"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Rail1", "Sweep",
                        "First (spine) rail — use exactly one curve")
        obj.addProperty("App::PropertyLinkList", "Rail2", "Sweep",
                        "Second (guide) rail — use exactly one curve")
        obj.addProperty("App::PropertyLinkList", "Profiles", "Sweep",
                        "Cross-section curves (at least one)")
        # Blending / Parametrization / Extend used to be declared here. The
        # native skin never read them (core.two_rail_sweep builds
        # deterministically between the rails), so they were knobs that did
        # nothing while still triggering a recompute when touched -- a control
        # that lies about having an effect. Old documents drop them via
        # OBSOLETE_PROPS below.
        obj.addProperty("App::PropertyIntegerConstraint", "ProfileSamples", "Sweep",
                        "Cross-section sample count")
        obj.ProfileSamples = (20, 2, 200, 1)
        obj.addProperty("App::PropertyIntegerConstraint", "RailSamples", "Sweep",
                        "Rail sample count")
        obj.RailSamples = (40, 2, 500, 1)

    # Properties this class no longer defines; removed from restored documents
    # (see _drop_obsolete_props and _thickness_surface_feature).
    OBSOLETE_PROPS = ("Blending", "Parametrization", "Extend")

    def execute(self, obj):
        rails = [e for e in (_first_edge(o) for o in obj.Rail1 or []) if e]
        rails += [e for e in (_first_edge(o) for o in obj.Rail2 or []) if e]
        if len(rails) != 2:
            return ("a two-rail sweep needs exactly 2 rails (have %d) -- "
                    "one in Rail 1 and one in Rail 2" % len(rails))
        profiles = [e for e in (_first_edge(o) for o in obj.Profiles or []) if e]
        if not profiles:
            return "add at least one profile curve to sweep along the rails"
        obj.Shape = core.two_rail_sweep(
            rails[0], rails[1], profiles,
            n_rail=_preview_n(self, obj.RailSamples, 16),
            n_prof=_preview_n(self, obj.ProfileSamples, 8))
        groups.apply_input_visibility(obj, ["Rail1", "Rail2", "Profiles"])
        return None


@_thickness_surface_feature
@_reported_feature
class SweepNFP(_BaseFP):
    """Multi-rail sweep: N >= 2 rails, interior rails anchor the surface too.

    Reuses the same Profiles / ProfileSamples / RailSamples knobs as the
    two-rail Sweep; the only structural difference is a single ordered
    Rails link list (rail 0 and rail N-1 bound it, the ones between pin
    intermediate sections exactly).
    """
    Kind = "SweepN"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Rails", "SweepN",
                        "Rail curves in order (>= 2); the first and last "
                        "bound the sweep, intermediate rails anchor it")
        obj.addProperty("App::PropertyLinkList", "Profiles", "SweepN",
                        "Cross-section curves (at least one)")
        obj.addProperty("App::PropertyIntegerConstraint", "ProfileSamples",
                        "SweepN", "Cross-section sample count")
        obj.ProfileSamples = (20, 2, 200, 1)
        obj.addProperty("App::PropertyIntegerConstraint", "RailSamples",
                        "SweepN", "Rail sample count")
        obj.RailSamples = (40, 2, 500, 1)
        obj.addProperty("App::PropertyBool", "ShowInputs", "SweepN",
                        "Keep the source Rails/Profiles visible instead "
                        "of auto-hiding them once the sweep builds")
        obj.ShowInputs = False

    def execute(self, obj):
        rails = [e for e in (_first_edge(o) for o in (obj.Rails or [])) if e]
        if len(rails) < 2:
            return ("a multi-rail sweep needs at least 2 rails (have %d)"
                    % len(rails))
        profiles = [e for e in (_first_edge(o) for o in obj.Profiles or []) if e]
        if not profiles:
            return "add at least one profile curve to sweep along the rails"
        obj.Shape = core.multi_rail_sweep(
            rails, profiles,
            n_rail=_preview_n(self, obj.RailSamples, 16),
            n_prof=_preview_n(self, obj.ProfileSamples, 8))
        groups.apply_input_visibility(obj, ["Rails", "Profiles"])
        return None


@_thickness_surface_feature
@_reported_feature
class PlateFillFP(_BaseFP):
    """N>=3 fill using OCCT GeomPlate (G0 only)."""
    Kind = "Fill"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Boundaries", "Fill",
                        "Boundary curves (≥ 3) forming a closed loop")
        obj.addProperty("App::PropertyFloat", "Tolerance", "Fill",
                        "OCCT plate fill tolerance")
        obj.Tolerance = 0.001
        obj.addProperty("App::PropertyBool", "ShowInputs", "Fill",
                        "Show boundary curves")
        obj.ShowInputs = False

    def execute(self, obj):
        edges = [e for e in (_first_edge(o) for o in obj.Boundaries) if e]
        if len(edges) < 3:
            return ("a Fill needs at least 3 boundary curves forming a "
                    "closed loop (have %d)" % len(edges))
        obj.Shape = core.plate_fill(edges, tol=float(obj.Tolerance))
        groups.apply_input_visibility(obj, ["Boundaries"])
        return None


@_reported_feature
class ExtractSectionsFP(_BaseFP):
    """Live section curves pulled out of a sweep / loft / any surface:
    constant-U ("Cross-sections", one profile per rail station) or
    constant-V ("Rails") iso curves, as one compound. Pair with
    SectionCurveFP (split into individual curve objects) to edit a pipe's
    profiles and rebuild it with Loft / SweepN."""
    Kind = "Sections"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", "Sections",
                        "Surface (sweep, loft, pipe...) to extract from")
        obj.addProperty("App::PropertyEnumeration", "Direction", "Sections",
                        "Cross-sections = one profile per rail station; "
                        "Rails = rail-wise curves (best on 2-/multi-rail sweeps)")
        obj.Direction = list(core.SECTION_DIRECTIONS)
        obj.Direction = "Cross-sections"
        obj.addProperty("App::PropertyIntegerConstraint", "Count", "Sections",
                        "Number of section curves")
        obj.Count = (9, 1, 500, 1)
        obj.addProperty("App::PropertyEnumeration", "Spacing", "Sections",
                        "Even in surface parameter, or even along arc length")
        obj.Spacing = list(core.SECTION_SPACINGS)
        obj.Spacing = "Parameter"
        obj.addProperty("App::PropertyBool", "IncludeEnds", "Sections",
                        "Put a curve exactly on both boundary iso lines")
        obj.IncludeEnds = True
        obj.addProperty("App::PropertyIntegerConstraint", "FaceIndex", "Sections",
                        "Which face of the source to use (0 = first)")
        obj.FaceIndex = (0, 0, 999, 1)
        obj.addProperty("App::PropertyString", "SectionsSync", "Sections",
                        "Result of the last 'Sections to curves' run")
        try:
            obj.setEditorMode("SectionsSync", 1)           # read-only
        except Exception:
            pass

    def execute(self, obj):
        src = obj.Source
        shape = getattr(src, "Shape", None) if src else None
        if shape is None or shape.isNull() or not shape.Faces:
            return "link a surface (sweep, loft, pipe) to extract sections from"
        edges = core.extract_iso_curves(
            shape, count=int(obj.Count), direction=str(obj.Direction),
            spacing=str(obj.Spacing), include_ends=bool(obj.IncludeEnds),
            face_index=int(obj.FaceIndex))
        obj.Shape = Part.Compound(edges)
        groups.apply_input_visibility(obj, ["Source"])
        return None


@_reported_feature
class SectionCurveFP(_BaseFP):
    """One live curve = edge `Index` of an ExtractSections object, so it can
    be used directly as a Profile / rail input of Loft, Sweep, SweepN..."""
    Kind = "SectionCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Sections", "SectionCurve",
                        "The Extract Sections object this curve is taken from")
        obj.addProperty("App::PropertyInteger", "Index", "SectionCurve",
                        "Which section (0-based)")
        obj.Index = 0

    def execute(self, obj):
        src = obj.Sections
        shape = getattr(src, "Shape", None) if src else None
        if shape is None or shape.isNull():
            return ("the Extract Sections object has no curves yet -- set "
                    "its Source surface")
        edges = shape.Edges
        i = int(obj.Index)
        if 0 <= i < len(edges):
            obj.Shape = edges[i]
            return None
        # Index fell off the end (Count was lowered): hide the orphan and say
        # so by name, instead of leaving an invisible, unexplained empty curve.
        vo = getattr(obj, "ViewObject", None)
        if vo is not None:
            try:
                vo.Visibility = False
            except Exception:
                pass
        return ("section %d no longer exists (the source has %d) -- run "
                "'Sections to curves' again to resync" % (i, len(edges)))


@_reported_feature
class OffsetFP(_BaseFP):
    Kind = "Offset"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", "Offset",
                        "Surface to offset")
        obj.addProperty("App::PropertyFloat", "Distance", "Offset",
                        "Offset distance (positive or negative)")
        obj.Distance = 1.0
        obj.addProperty("App::PropertyFloat", "Tolerance", "Offset",
                        "OCCT offset tolerance")
        obj.Tolerance = 1e-3

    def execute(self, obj):
        src = obj.Source
        if not src:
            return "link a surface to offset"
        surf = getattr(src, "Shape", None)
        if not surf:
            return "the linked Source object has no shape to offset"
        obj.Shape = core.offset_surface(surf, float(obj.Distance),
                                        tol=float(obj.Tolerance))
        groups.apply_input_visibility(obj, ["Source"])
        return None


@_reported_feature
class ThickenFP(_BaseFP):
    Kind = "Thicken"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", "Thicken",
                        "Surface to thicken")
        obj.addProperty("App::PropertyFloat", "Thickness", "Thicken",
                        "Thickness (positive)")
        obj.Thickness = 2.0
        obj.addProperty("App::PropertyBool", "Symmetric", "Thicken",
                        "Thicken both sides of the surface")
        obj.Symmetric = False
        obj.addProperty("App::PropertyFloat", "Tolerance", "Thicken",
                        "OCCT thick-solid tolerance")
        obj.Tolerance = 1e-3

    def execute(self, obj):
        src = obj.Source
        if not src:
            return "link a surface to thicken"
        surf = getattr(src, "Shape", None)
        if not surf:
            return "the linked Source object has no shape to thicken"
        obj.Shape = core.thicken_surface(
            surf, float(obj.Thickness),
            symmetric=bool(obj.Symmetric),
            tol=float(obj.Tolerance))
        groups.apply_input_visibility(obj, ["Source"])
        return None


@_reported_feature
class ShellFP(_BaseFP):
    """Hollows an existing SOLID to a wall thickness, opened at chosen
    faces -- the classic CAD "Shell" feature (removes material from a
    solid that already exists, as opposed to ThickenFP which BUILDS a
    solid from an open surface). Wraps core.shell_solid (OCCT's
    makeThickness)."""
    Kind = "Shell"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", "Shell",
                        "Solid to hollow out")
        obj.addProperty("App::PropertyLinkSub", "FacesToRemove", "Shell",
                        "Face(s) to open when hollowing (sub-element refs "
                        "on Source)")
        obj.addProperty("App::PropertyFloat", "Thickness", "Shell",
                        "Wall thickness (positive)")
        obj.Thickness = 2.0
        obj.addProperty("App::PropertyFloat", "Tolerance", "Shell",
                        "OCCT thick-solid tolerance")
        obj.Tolerance = 1e-3

    def execute(self, obj):
        src = obj.Source
        if not src:
            return "link the solid to hollow out"
        solid = getattr(src, "Shape", None)
        ref = obj.FacesToRemove
        sub_obj, sub_names = ref if ref else (None, [])
        if solid is None:
            return "the linked Source object has no shape to shell"
        if sub_obj is None or not sub_names:
            return ("pick the face(s) to open in 'Faces to remove' -- a shell "
                    "needs at least one opening")
        faces = []
        for name in sub_names:
            try:
                faces.append(solid.getElement(name))
            except Exception:
                pass
        if not faces:
            return ("none of the selected faces could be resolved on Source "
                    "-- re-pick them (the solid may have been edited)")
        obj.Shape = core.shell_solid(solid, faces, float(obj.Thickness),
                                     tol=float(obj.Tolerance))
        groups.apply_input_visibility(obj, ["Source"])
        return None


@_thickness_surface_feature
@_reported_feature
class ExtendSurfFP(_BaseFP):
    """Extends a surface in U and V parametric directions."""
    Kind = "ExtendSurf"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "BaseSurface", "ExtendSurf",
                        "Surface to extend")
        obj.addProperty("App::PropertyFloat", "UFirst", "ExtendSurf",
                        "Extension at start of U parameter (negative extends backward)")
        obj.UFirst = 0.0
        obj.addProperty("App::PropertyFloat", "ULast", "ExtendSurf",
                        "Extension at end of U parameter (positive extends forward)")
        obj.ULast = 0.0
        obj.addProperty("App::PropertyFloat", "VFirst", "ExtendSurf",
                        "Extension at start of V parameter")
        obj.VFirst = 0.0
        obj.addProperty("App::PropertyFloat", "VLast", "ExtendSurf",
                        "Extension at end of V parameter")
        obj.VLast = 0.0
        obj.addProperty("App::PropertyFloat", "Tolerance", "ExtendSurf",
                        "Surface fitting tolerance")
        obj.Tolerance = 1e-3

    def execute(self, obj):
        src = obj.BaseSurface
        if not src:
            return "link the surface to extend"
        surf = getattr(src, "Shape", None)
        if not surf:
            return "the linked Base Surface object has no shape"
        obj.Shape = core.extend_surface(
            surf,
            float(obj.UFirst),
            float(obj.ULast),
            float(obj.VFirst),
            float(obj.VLast),
            tol=float(obj.Tolerance)
        )
        groups.apply_input_visibility(obj, ["BaseSurface"])
        return None


@_thickness_surface_feature
@_reported_feature
class BlendSurfFP(_BaseFP):
    """Native G1/G2 blend SURFACE strip between two faces -- the surface
    analog of BlendCurveFP above, and the fix for RFS_BlendSurf's
    previous no-native-fallback gap. Wraps core.blend_surface (quintic-
    Hermite cross-section skin, same technique match_surface uses)."""
    Kind = "BlendSurf"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "FaceA", "BlendSurf",
                        "First surface")
        obj.addProperty("App::PropertyLink", "FaceB", "BlendSurf",
                        "Second surface")
        obj.addProperty("App::PropertyEnumeration", "Continuity", "BlendSurf",
                        "Blend continuity")
        obj.Continuity = ["G0", "G1", "G2"]
        obj.Continuity = "G2"
        obj.addProperty("App::PropertyFloat", "Scale", "BlendSurf",
                        "Tangent strength")
        obj.Scale = 1.0
        obj.addProperty("App::PropertyIntegerConstraint", "Samples", "BlendSurf",
                        "Cross-section sample count")
        obj.Samples = (24, 6, 200, 1)

    def execute(self, obj):
        if not obj.FaceA or not obj.FaceB:
            return "link both surfaces to blend between (Face A and Face B)"
        sa = getattr(obj.FaceA, "Shape", None)
        sb = getattr(obj.FaceB, "Shape", None)
        if sa is None or sb is None or not sa.Faces or not sb.Faces:
            return "Face A or Face B has no geometry to blend from"
        obj.Shape = core.blend_surface(
            sa.Faces[0], sb.Faces[0],
            continuity=str(obj.Continuity),
            n=_preview_n(self, obj.Samples, 12), scale=float(obj.Scale))
        groups.apply_input_visibility(obj, ["FaceA", "FaceB"])
        return None


@_thickness_surface_feature
@_reported_feature
class BlendSurfClosedFP(_BaseFP):
    """Native G1/G2/G3 CLOSED-LOOP blend strip around a ring of >= 3
    faces -- the "fill a hole with one continuous fillet ring" tool
    (RFS_BlendSurfClosed). Wraps core.blend_surface_closed: one
    continuous strip wrapping every consecutive face pair in the ring,
    sewn into a Shell."""
    Kind = "BlendSurfClosed"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Faces", "BlendSurfClosed",
                        "Faces around the hole, in ring order (>= 3)")
        obj.addProperty("App::PropertyEnumeration", "Continuity",
                        "BlendSurfClosed", "Blend continuity")
        obj.Continuity = ["G0", "G1", "G2", "G3"]
        obj.Continuity = "G2"
        obj.addProperty("App::PropertyFloat", "Scale", "BlendSurfClosed",
                        "Tangent strength")
        obj.Scale = 1.0
        obj.addProperty("App::PropertyIntegerConstraint", "Samples",
                        "BlendSurfClosed",
                        "Cross-section sample count along the FULL loop")
        obj.Samples = (24, 6, 200, 1)

    def execute(self, obj):
        faces = [f for f in (_first_face(o) for o in obj.Faces) if f]
        if len(faces) < 3:
            return ("a closed blend needs at least 3 faces around the hole, "
                    "in ring order (have %d)" % len(faces))
        obj.Shape = core.blend_surface_closed(
            faces,
            continuity=str(obj.Continuity),
            n=_preview_n(self, obj.Samples, 12), scale=float(obj.Scale))
        groups.apply_input_visibility(obj, ["Faces"])
        return None


@_thickness_surface_feature
@_reported_feature
class N_sidedPatchFP(_BaseFP):
    """N-sided patch with improved continuity (G1/G2) using star-point method."""
    Kind = "N_sidedPatch"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Boundaries", "N_sidedPatch",
                        "Boundary curves (≥ 3) forming a closed loop")
        obj.addProperty("App::PropertyIntegerConstraint", "Samples", "N_sidedPatch",
                        "Sampling density for the patch")
        obj.Samples = (16, 6, 100, 1)
        obj.addProperty("App::PropertyBool", "ShowInputs", "N_sidedPatch",
                        "Show boundary curves")
        obj.ShowInputs = False

    def execute(self, obj):
        edges = [e for e in (_first_edge(o) for o in obj.Boundaries) if e]
        if len(edges) < 3:
            return ("an N-sided patch needs at least 3 boundary curves "
                    "(have %d)" % len(edges))
        obj.Shape = core.n_sided_patch(edges, _preview_n(self, obj.Samples, 8))
        groups.apply_input_visibility(obj, ["Boundaries"])
        return None


# --------------------------------------------------------------------------- #
# Curve classes
# --------------------------------------------------------------------------- #

@_reported_feature
class InterpCurveFP(_BaseFP):
    """Interpolating B-spline curve through points."""
    Kind = "InterpCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyVectorList", "Points", "InterpCurve",
                        "Interpolation points")
        obj.addProperty("App::PropertyEnumeration", "Parameterization", "InterpCurve",
                        "Interpolation knot parameterization")
        obj.Parameterization = ["Centripetal", "Chord", "Uniform"]
        obj.Parameterization = "Centripetal"
        obj.addProperty("App::PropertyBool", "ShowInputs", "InterpCurve",
                        "Show points")
        obj.ShowInputs = False

    def execute(self, obj):
        points = list(obj.Points)
        if len(points) < 2:
            return "a curve needs at least 2 points (have %d)" % len(points)
        pm = getattr(obj, "Parameterization", "Centripetal")
        obj.Shape = core.interpolate_curve(points, parameterization=pm)
        groups.apply_input_visibility(obj, ["Points"])
        return None

    def compute(self, obj, points):
        try:
            pm = getattr(obj, "Parameterization", "Centripetal")
            return core.interpolate_curve(list(points), parameterization=pm) if len(points) >= 2 else None
        except Exception:
            return None


@_reported_feature
class ControlCurveFP(_BaseFP):
    """B-spline curve whose control polygon is the given points
    (pen/Bezier-style), with optional per-point weights (rational NURBS)
    and an editable knot vector.

    Geometry is delegated to core.control_poly_curve -- the same
    buildFromPolesMultsKnots/buildFromPolesMultsWeightsKnots call every
    other B-spline builder in this workbench uses. This previously called
    a nonexistent Part.BSplineCurve.createFromPolesWeightsKnots API (no
    such method exists; the real one is buildFromPolesMults*Knots), which
    always raised and was silently swallowed -- so this curve kind never
    actually built a shape.
    """
    Kind = "ControlCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyVectorList", "Points", "ControlCurve",
                        "Control points")
        obj.addProperty("App::PropertyFloatList", "Weights", "ControlCurve",
                        "Weights for control points (rational NURBS if any != 1.0)")
        obj.addProperty("App::PropertyIntegerConstraint", "Degree", "ControlCurve",
                        "Curve degree (capped by point count)")
        obj.Degree = (3, 1, 8, 1)
        # Knots/Mults: the UNIQUE knot values and their multiplicities --
        # what editmode.KnotEditor actually drags and writes back. Without
        # this property the knot-drag editor had nothing real to read
        # (getattr(obj, "Knots", ...) silently fell back to a default every
        # time), so every knot drag was a no-op.
        obj.addProperty("App::PropertyFloatList", "Knots", "ControlCurve",
                        "Unique knot parameter values (edited via the "
                        "in-viewport knot-drag editor)")
        obj.addProperty("App::PropertyIntegerList", "Mults", "ControlCurve",
                        "Knot multiplicities, parallel to Knots")
        obj.addProperty("App::PropertyBool", "ShowInputs", "ControlCurve",
                        "Show control points")
        obj.ShowInputs = False

    def _valid_stored_knots(self, obj, n, deg):
        knots = list(getattr(obj, "Knots", []) or [])
        mults = list(getattr(obj, "Mults", []) or [])
        if not knots or len(knots) != len(mults):
            return None, None
        if sum(mults) != n + deg + 1:
            return None, None       # stale (from a different point count/degree)
        return knots, mults

    def execute(self, obj):
        points = list(obj.Points)
        n = len(points)
        if n < 2:
            return "a curve needs at least 2 points (have %d)" % n
        deg = max(1, min(int(obj.Degree), n - 1))
        weights = list(obj.Weights) if obj.Weights and len(obj.Weights) == n else None

        knots, mults = self._valid_stored_knots(obj, n, deg)
        if knots is not None:
            try:
                obj.Shape = core.control_poly_curve(
                    points, degree=deg, knots=knots, mults=mults, weights=weights)
                groups.apply_input_visibility(obj, ["Points", "Weights"])
                return None
            except Exception as exc:
                # Deliberate fallback: the stored (stale/hand-edited) knot
                # vector is unusable, so rebuild from defaults and say so.
                _built_with_warning(
                    obj, "the stored knot vector was rejected (%s), so the "
                         "knots were regenerated" % exc)
                FreeCAD.Console.PrintWarning(
                    "Railform ControlCurve: stored knots rejected (%s), "
                    "regenerating defaults.\n" % exc)

        obj.Shape = core.control_poly_curve(points, degree=deg, weights=weights)
        # Seed Knots/Mults from what was actually built, so the knot-drag
        # editor has real values the first time it's opened.
        uk, um = core.knots_from_shape(obj.Shape)
        if uk is not None:
            obj.Knots = uk
            obj.Mults = um
        groups.apply_input_visibility(obj, ["Points", "Weights"])
        return None

    def compute(self, obj, points):
        points = list(points)
        if len(points) < 2:
            return None
        try:
            deg = max(1, min(int(getattr(obj, "Degree", 3) or 3), len(points) - 1))
            weights = list(obj.Weights) if obj.Weights and len(obj.Weights) == len(points) else None
            return core.control_poly_curve(points, degree=deg, weights=weights)
        except Exception:
            return None


@_reported_feature
class ApproxCurveFP(_BaseFP):
    """Approximating B-spline curve."""
    Kind = "ApproxCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyVectorList", "Points", "ApproxCurve",
                        "Points to approximate")
        obj.addProperty("App::PropertyFloat", "Tolerance", "ApproxCurve",
                        "Approximation tolerance")
        obj.Tolerance = 0.001
        obj.addProperty("App::PropertyBool", "ShowInputs", "ApproxCurve",
                        "Show points")
        obj.ShowInputs = False

    def execute(self, obj):
        points = list(obj.Points)
        if len(points) < 2:
            return "a curve needs at least 2 points (have %d)" % len(points)
        obj.Shape = core.approximate_curve(
            points, degree=3, tol=float(obj.Tolerance))
        groups.apply_input_visibility(obj, ["Points"])
        return None

    def compute(self, obj, points):
        try:
            return (core.approximate_curve(list(points), degree=3,
                                           tol=float(getattr(obj, "Tolerance", 1e-3)))
                    if len(points) >= 2 else None)
        except Exception:
            return None


@_reported_feature
class PolylineFP(_BaseFP):
    """Polyline through points.

    Corner FILLETS are a RECORD on this object -- `Fillets`, index-aligned
    with Points (0 = sharp) -- SolidWorks-sketch style rather than a
    second, linked curve object: `Points` keeps the SHARP corners (the
    sketch geometry) and execute() rebuilds the tangent arcs from the
    record on every recompute, so a fillet survives point edits and any
    other recompute. Driven live by editmode.CornerFilletEditor's
    handles. (The older derived-feature form -- a PolylineFillet object
    linking this one -- is parametric.PolylineFilletFP, still supported
    for existing documents.)"""
    Kind = "Polyline"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyVectorList", "Points", "Polyline",
                        "Points")
        obj.addProperty("App::PropertyFloatList", "Fillets", "Polyline",
                        "Per-corner fillet radius, index-aligned with "
                        "Points (0/missing = sharp). The fillet RECORD: "
                        "Points stay sharp and the arcs are rebuilt from "
                        "this list on every recompute. Driven live by "
                        "the in-viewport corner handles; a uniform "
                        "Radius panel writes the same value at every "
                        "index.")
        obj.addProperty("App::PropertyBool", "FilletClosed", "Polyline",
                        "Also round the corner between the last and "
                        "first point")
        obj.FilletClosed = False
        obj.addProperty("App::PropertyBool", "ShowInputs", "Polyline",
                        "Show points")
        obj.ShowInputs = False

    @staticmethod
    def _fillet_map(obj, n):
        """{corner_index: radius} from the `Fillets` record (indices
        beyond the current point count ignored), or None when there is
        nothing to round (no record / all-zero) -- in which case the
        plain single-edge polyline is built, exactly as before fillets
        existed."""
        radii = list(getattr(obj, "Fillets", []) or [])
        fmap = {i: float(r) for i, r in enumerate(radii[:n])
                if r and r > 0}
        return fmap or None

    def _build_fillet_shape(self, obj, pts):
        """Rounded wire from the record, or None if the fillet build
        fails (caller falls back to the plain polyline)."""
        fmap = self._fillet_map(obj, len(pts))
        if fmap is None:
            return None
        return core.polyline_corner_fillet(
            pts, fmap, closed=bool(getattr(obj, "FilletClosed", False)))

    def execute(self, obj):
        points = obj.Points
        if len(points) < 2:
            return "a polyline needs at least 2 points (have %d)" % len(points)
        pts = list(points)
        shape = self._build_fillet_shape(obj, pts)
        if shape is not None:
            # Fillet record active: rebuild the rounded wire from the SHARP
            # points -- the record is the constraint, Points is the sketch
            # geometry, and neither overwrites the other.
            obj.Shape = shape
        else:
            # A polyline as a SINGLE curve edge: a degree-1 (linear) B-spline
            # through the points. Same straight-segment geometry as a polygon
            # wire, but one edge -- uniform with the other Railform curves and
            # cleaner for downstream loft/sweep. (Part has no `Polyline`; that
            # raised "module 'Part' has no attribute 'Polyline'".)
            n = len(pts)
            bs = Part.BSplineCurve()
            knots = [float(i) for i in range(n)]     # one knot per point
            mults = [2] + [1] * (n - 2) + [2]        # clamped ends (degree+1)
            bs.buildFromPolesMultsKnots(pts, mults, knots, False, 1)
            obj.Shape = bs.toShape()
        groups.apply_input_visibility(obj, ["Points"])
        return None

    def compute(self, obj, points):
        pts = list(points)
        n = len(pts)
        if n < 2:
            return None
        # Live point-drag preview must show the filleted result too --
        # otherwise dragging a point of a filleted polyline flashes the
        # sharp shape until the next full recompute (panel_curve.py and
        # editmode.PointEditor both render this return value).
        try:
            shape = self._build_fillet_shape(obj, pts)
            if shape is not None:
                return shape
        except Exception:
            return None
        try:
            bs = Part.BSplineCurve()
            knots = [float(i) for i in range(n)]
            mults = [2] + [1] * (n - 2) + [2]
            bs.buildFromPolesMultsKnots(pts, mults, knots, False, 1)
            return bs.toShape()
        except Exception:
            return None


@_reported_feature
class PolylineFilletFP(_BaseFP):
    """Round the corners of a source polyline/curve with tangent arcs.

    Parametric: links to a Source curve (typically a RailformPolyline) and
    rebuilds a rounded wire whenever the source or Radius changes. Wraps
    core.polyline_corner_fillet (verified headless)."""
    Kind = "PolylineFillet"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", "PolylineFillet",
                        "Polyline (or point-defined curve) whose corners to round")
        obj.addProperty("App::PropertyFloat", "Radius", "PolylineFillet",
                        "Uniform fillet radius applied at every corner "
                        "(auto-reduced where a segment is too short). "
                        "Used whenever Radii is empty or mismatched.")
        obj.Radius = 5.0
        obj.addProperty("App::PropertyFloatList", "Radii", "PolylineFillet",
                        "Per-corner radius (index-aligned with the "
                        "source's Points list; 0 = sharp corner). Driven "
                        "live by the in-viewport corner-fillet handles "
                        "(editmode.CornerFilletEditor). Falls back to the "
                        "uniform Radius above when empty or the wrong "
                        "length for the current source point count.")
        obj.Radii = []
        obj.addProperty("App::PropertyBool", "Closed", "PolylineFillet",
                        "Also round the corner between the last and first point")
        obj.Closed = False
        obj.addProperty("App::PropertyBool", "ShowInputs", "PolylineFillet",
                        "Keep the source curve visible")
        obj.ShowInputs = True

    def _source_points(self, obj):
        src = getattr(obj, "Source", None)
        if src is None:
            return []
        pts = getattr(src, "Points", None)
        if pts:                          # RailformPolyline & other point curves
            return list(pts)
        shp = getattr(src, "Shape", None)   # fallback: ordered wire vertices
        if shp is not None and getattr(shp, "Wires", None):
            try:
                return [v.Point for v in shp.Wires[0].OrderedVertexes]
            except Exception:
                pass
        return []

    def execute(self, obj):
        pts = self._source_points(obj)
        if len(pts) < 2:
            return ("link a Source curve with at least 2 points (found %d)"
                    % len(pts))
        # Per-corner Radii (driven live by editmode.CornerFilletEditor's
        # draggable handles) takes precedence when it's actually usable
        # for the current point count; otherwise fall back to the single
        # uniform Radius, exactly as before this property existed.
        radii = list(getattr(obj, "Radii", []) or [])
        if len(radii) == len(pts):
            radius_arg = {i: r for i, r in enumerate(radii) if r and r > 0}
            if not radius_arg:
                # every corner explicitly zeroed -- nothing to round, but
                # still produce the plain (sharp) polyline rather than
                # raising on an empty radius map.
                obj.Shape = core.polyline_corner_fillet(
                    pts, {}, closed=bool(obj.Closed))
                _built_with_warning(obj, "every corner has radius 0, so this "
                                         "is the sharp source polyline")
                return None
        else:
            radius_arg = float(obj.Radius)
        obj.Shape = core.polyline_corner_fillet(
            pts, radius_arg, closed=bool(obj.Closed))
        # single-link source: apply_input_visibility only handles link LISTS,
        # so drive the source's visibility from ShowInputs directly.
        src = getattr(obj, "Source", None)
        if src is not None and getattr(src, "ViewObject", None) is not None:
            src.ViewObject.Visibility = bool(obj.ShowInputs)
        return None


@_reported_feature
class JoinCurveFP(_BaseFP):
    """Join several curves end-to-end into one Wire (corners preserved, no
    refit -- WYSIWYG). Parametric: links to the source curves and rebuilds when
    any of them changes. Wraps core.join_curves (verified headless)."""
    Kind = "JoinCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Sources", "JoinCurve",
                        "Curves to join end-to-end (their endpoints must meet)")
        obj.addProperty("App::PropertyBool", "ShowInputs", "JoinCurve",
                        "Keep the source curves visible")
        obj.ShowInputs = False

    def execute(self, obj):
        srcs = obj.Sources or []
        shapes = [s.Shape for s in srcs if getattr(s, "Shape", None)]
        if not shapes:
            return "select the curves to join (their endpoints must meet)"
        obj.Shape = core.join_curves(shapes)
        groups.apply_input_visibility(obj, ["Sources"])
        return None


@_reported_feature
class BezierCurveFP(_BaseFP):
    """Bezier curve with editable handles."""
    Kind = "BezierCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyVectorList", "Points", "BezierCurve",
                        "Control points")
        obj.addProperty("App::PropertyVectorList", "LeftHandles", "BezierCurve",
                        "Left control handles")
        obj.addProperty("App::PropertyVectorList", "RightHandles", "BezierCurve",
                        "Right control handles")
        # Per-point handle type ("Auto"/"Aligned"/"Vector"/"Free"): one string
        # per control point, so this is a StringList -- NOT an Enumeration.
        # An empty Enumeration returns None, and execute()/editmode.py both call
        # len() on it, which raised "object of type 'NoneType' has no len()" and
        # aborted the recompute so the curve never drew. StringList defaults to
        # [] and matches every consumer (editmode.py, the impl plan).
        obj.addProperty("App::PropertyStringList", "HandleTypes", "BezierCurve",
                        "Handle types for each point")
        obj.addProperty("App::PropertyBool", "ShowInputs", "BezierCurve",
                        "Show control points and handles")
        obj.ShowInputs = False

    def execute(self, obj):
        points = obj.Points
        left_handles = obj.LeftHandles
        right_handles = obj.RightHandles
        handle_types = obj.HandleTypes

        if len(points) < 2:
            return "a Bezier curve needs at least 2 points (have %d)" % len(points)

        # Initialize handle arrays if needed
        if len(left_handles) != len(points):
            left_handles = [points[i] for i in range(len(points))]
            obj.LeftHandles = left_handles
        if len(right_handles) != len(points):
            right_handles = [points[i] for i in range(len(points))]
            obj.RightHandles = right_handles
        if len(handle_types) != len(points):
            handle_types = ["Auto"] * len(points)
            obj.HandleTypes = handle_types

        # Real two-handle Bezier geometry (core.bezier_curve_shape), not a
        # plain interpolation through the anchor points -- the previous
        # version built curve.interpolate(points) here, which meant
        # LeftHandles/RightHandles were maintained and displayed but had NO
        # effect whatsoever on the actual curve shape.
        obj.Shape = core.bezier_curve_shape(points, left_handles, right_handles)
        groups.apply_input_visibility(obj, ["Points", "LeftHandles", "RightHandles"])
        return None

    def compute(self, obj, points):
        points = list(points)
        if len(points) < 2:
            return None
        try:
            lh = list(getattr(obj, "LeftHandles", []) or [])
            rh = list(getattr(obj, "RightHandles", []) or [])
            return core.bezier_curve_shape(points, lh if len(lh) == len(points) else None,
                                           rh if len(rh) == len(points) else None)
        except Exception:
            return None


@_reported_feature
class LawCurveFP(_BaseFP):
    """A variable-radius LAW: (parameter 0..1, value) stations edited
    on the panel_lawcurve graph. Stored as LawPoints (VectorList,
    x=parameter, y=value); execute() builds the stations' polyline so
    the law is visible in the viewport and reusable by
    core.variable_fillet_solid / core.multi_rail_fillet consumers
    (which take the same (t, value) station list). The graph widget
    existed for years but had no panel/FP/command -- dead code."""
    Kind = "LawCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyVectorList", "LawPoints", "LawCurve",
                        "Law stations (x=parameter 0..1, y=value)")
        obj.LawPoints = [FreeCAD.Vector(0.0, 2.0, 0.0),
                         FreeCAD.Vector(0.5, 2.0, 0.0),
                         FreeCAD.Vector(1.0, 2.0, 0.0)]

    def stations(self, obj):
        pts = []
        for p in (getattr(obj, "LawPoints", None) or []):
            try:
                pts.append((float(p.x), float(p.y)))
            except Exception:
                pass
        pts.sort(key=lambda q: q[0])
        return pts

    def execute(self, obj):
        pts = self.stations(obj)
        if len(pts) < 2:
            return "a law curve needs at least 2 stations (have %d)" % len(pts)
        obj.Shape = Part.makePolygon(
            [FreeCAD.Vector(t, v, 0.0) for t, v in pts])
        return None


@_reported_feature
class BlendCurveFP(_BaseFP):
    """Bridge two curves with a G1/G2/G3 blend (panel_curve.BlendPanel ->
    core.blend_curve). Referenced as "above" by BlendSurfFP's docstring
    but never actually defined/registered, so BlendPanel's
    make_curve("BlendCurve") raised KeyError -- the panel could never
    open. Facing ends are auto-detected via core.nearest_ends, exactly
    as the panel's own convert-to-points sampler already did."""
    Kind = "BlendCurve"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Curve1", "BlendCurve",
                        "First curve to blend from")
        obj.addProperty("App::PropertyLink", "Curve2", "BlendCurve",
                        "Second curve to blend to")
        obj.addProperty("App::PropertyEnumeration", "Continuity",
                        "BlendCurve", "Blend continuity")
        obj.Continuity = ["G1", "G2", "G3"]
        obj.Continuity = "G2"
        obj.addProperty("App::PropertyFloat", "Scale", "BlendCurve",
                        "Tangent strength")
        obj.Scale = 1.0

    def execute(self, obj):
        if not obj.Curve1 or not obj.Curve2:
            return "link both curves to blend between (Curve1 and Curve2)"
        e1 = _first_edge(obj.Curve1)
        e2 = _first_edge(obj.Curve2)
        if e1 is None or e2 is None:
            return "Curve1/Curve2 have no edges to blend from"
        a1, a2 = core.nearest_ends(e1, e2)
        obj.Shape = core.blend_curve(
            e1, a1, e2, a2,
            continuity=str(obj.Continuity), scale=float(obj.Scale))
        return None


def _ensure_match_sampling_props(obj):
    """Samples/Scale for Match (documents predating them get defaults).
    The panel has always exposed these spins; execute() used to hardcode
    n=24/scale=1.0 and ignore them (and _set() on the missing properties
    raised AttributeError in the panel)."""
    if "Samples" not in obj.PropertiesList:
        try:
            obj.addProperty("App::PropertyIntegerConstraint", "Samples",
                            "Match", "Cross-section sample count")
            obj.Samples = (24, 4, 200, 1)
        except Exception:
            pass
    if "Scale" not in obj.PropertiesList:
        try:
            obj.addProperty("App::PropertyFloat", "Scale", "Match",
                            "Tangent strength")
            obj.Scale = 1.0
        except Exception:
            pass


@_thickness_surface_feature
@_reported_feature
class MatchSurfaceFP(_BaseFP):
    Kind = "Match"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Reference", "Match",
                        "Reference surfaces (one or more)")
        obj.addProperty("App::PropertyLink", "Target", "Match",
                        "Target surface to rebuild (exactly 1)")
        obj.addProperty("App::PropertyBool", "ShowInputs", "Match",
                        "Keep the reference and target surfaces visible")
        obj.ShowInputs = True
        # Persistent diagnostics (plain runtime attributes do NOT stick
        # on FeaturePython objects -- AttributeError -- so these are
        # real properties, unlike MirrorFP's _LastWeldOK pattern).
        obj.addProperty("App::PropertyString", "MatchMethod", "Match",
                        "Which algorithm produced the current shape (exact_g2/exact_g1/sampled)")
        obj.addProperty("App::PropertyString", "MatchGrade", "Match",
                        "Achieved continuity grade of the last recompute (G2/G1/G0/FAIL)")
        _ensure_match_sampling_props(obj)

    def execute(self, obj):
        _ensure_match_sampling_props(obj)
        ref_objs = obj.Reference or []
        tgt_obj = obj.Target
        if not tgt_obj:
            return "link the surface to rebuild (Target)"
        ref_surfaces = [o.Shape for o in ref_objs if getattr(o, "Shape", None)]
        tgt_surf = getattr(tgt_obj, "Shape", None)
        if not tgt_surf:
            return "the Target surface has no geometry to rebuild"
        if not ref_surfaces:
            return ("link at least one Reference surface -- Match rebuilds "
                    "Target against it")
        rebuilt, report, _chosen = core.match_surface_to_references(
            tgt_surf, ref_surfaces,
            continuity="G2",
            n=_preview_n(self, getattr(obj, "Samples", 24) or 24, 8),
            scale=float(getattr(obj, "Scale", 1.0) or 1.0))
        obj.Shape = rebuilt
        # Guarded for documents created before these properties
        # existed (no structural change during recompute otherwise).
        try:
            if hasattr(obj, "MatchMethod"):
                obj.MatchMethod = report.get("method", "sampled")
            if hasattr(obj, "MatchGrade"):
                obj.MatchGrade = core.classify_continuity(report)
        except Exception:
            pass
        groups.apply_input_visibility(obj, ["Reference", "Target"])
        return None


@_reported_feature
class BooleanFP(_BaseFP):
    """Union/Subtract/Intersect over solids (panel_solids.BooleanPanel).
    These FP classes did not exist while the panel referenced them, so
    make_surface("Boolean") raised KeyError and the panel could never
    open -- the underlying core.boolean_* functions were always there."""
    Kind = "Boolean"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyEnumeration", "Operation", "Boolean",
                        "Boolean operation")
        obj.Operation = ["Union", "Subtract", "Intersect"]
        obj.Operation = "Union"
        obj.addProperty("App::PropertyLink", "Base", "Boolean",
                        "Base solid")
        obj.addProperty("App::PropertyLinkList", "Tools", "Boolean",
                        "Tool solids")
        obj.addProperty("App::PropertyBool", "Refine", "Boolean",
                        "Remove redundant coincident-face splitters "
                        "after the operation")
        obj.Refine = True

    def execute(self, obj):
        if not obj.Base:
            return "link a Base solid to run the boolean on"
        tools = [o for o in (obj.Tools or []) if o is not None]
        if not tools:
            return "add at least one Tool solid"
        refine = bool(obj.Refine)
        op = str(obj.Operation)
        if op == "Subtract":
            obj.Shape = core.boolean_subtract(obj.Base, tools, refine=refine)
        elif op == "Intersect":
            obj.Shape = core.boolean_intersect(
                [obj.Base] + tools, refine=refine)
        else:
            obj.Shape = core.boolean_union([obj.Base] + tools, refine=refine)
        return None


@_reported_feature
class MeshToSurfaceFP(_BaseFP):
    """Fit one NURBS patch to a mesh/point-cloud source
    (panel_solids.MeshToSurfacePanel -> core.fit_surface_to_scan)."""
    Kind = "MeshToSurface"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", "MeshToSurface",
                        "Mesh or point-bearing object to fit")
        obj.addProperty("App::PropertyIntegerConstraint", "GridU",
                        "MeshToSurface", "Fitting grid resolution (U)")
        obj.GridU = (24, 2, 200, 1)
        obj.addProperty("App::PropertyIntegerConstraint", "GridV",
                        "MeshToSurface", "Fitting grid resolution (V)")
        obj.GridV = (24, 2, 200, 1)
        obj.addProperty("App::PropertyVector", "ProjectionNormal",
                        "MeshToSurface",
                        "Projection direction (0,0,0 = auto flattest axis)")
        obj.ProjectionNormal = FreeCAD.Vector(0, 0, 0)

    def execute(self, obj):
        if not obj.Source:
            return "link a mesh/point Source to fit"
        shp = getattr(obj.Source, "Shape", None)
        if shp is None or shp.isNull():
            return "Source has no geometry yet"
        pts = [v.Point for v in getattr(shp, "Vertexes", [])]
        if len(pts) < 4:
            raw = getattr(shp, "Points", None)
            if raw:
                pts = []
                for p in raw:
                    try:
                        pts.append(FreeCAD.Vector(p.x, p.y, p.z))
                    except Exception:
                        try:
                            pts.append(FreeCAD.Vector(p[0], p[1], p[2]))
                        except Exception:
                            pass
        if len(pts) < 4:
            return "Source has < 4 usable points (have %d)" % len(pts)
        normal = obj.ProjectionNormal
        if normal is None or normal.Length < 1e-9:
            normal = None
        obj.Shape = core.fit_surface_to_scan(
            pts, nu=int(obj.GridU), nv=int(obj.GridV),
            projection_normal=normal)
        return None


@_reported_feature
class HiddenLineDrawingFP(_BaseFP):
    """Project sources to a 2D hidden-line drawing
    (panel_solids.HiddenLineExportPanel -> core.hidden_line_projection).
    obj.Shape holds the VISIBLE edges; the hidden edges live on a
    companion "<Label>_Hidden" Part::Feature (created/updated in place),
    which the panel's SVG export reads back."""
    Kind = "HiddenLineDrawing"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Sources",
                        "HiddenLineDrawing", "Objects to project")
        obj.addProperty("App::PropertyVector", "Direction",
                        "HiddenLineDrawing", "View direction")
        obj.Direction = FreeCAD.Vector(0, 0, 1)

    def execute(self, obj):
        srcs = [o for o in (obj.Sources or []) if o is not None]
        if not srcs:
            return "link at least one Source object to project"
        shapes = [getattr(o, "Shape", None) for o in srcs]
        shapes = [s for s in shapes if s is not None and not s.isNull()]
        if not shapes:
            return "none of the Sources have geometry yet"
        result = core.hidden_line_projection(shapes, obj.Direction)
        obj.Shape = result["visible"]
        try:
            hidden_obj, _created = groups.find_or_create(
                obj.Document, obj.Label + "_Hidden")
            hidden_obj.Shape = result["hidden"]
        except Exception as exc:
            _built_with_warning(
                obj, "hidden-edge companion object unavailable (%s) -- "
                     "SVG export will contain visible edges only" % exc)
        return None


@_reported_feature
class TrimByIntersectionFP(_BaseFP):
    """Trim both faces to their mutual intersection curve
    (panel_surface.TrimByIntersectionPanel ->
    core.trim_faces_by_intersection). obj.Shape is the compound of the
    two trimmed faces."""
    Kind = "TrimByIntersection"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "FaceA", "TrimByIntersection",
                        "First surface")
        obj.addProperty("App::PropertyLink", "FaceB", "TrimByIntersection",
                        "Second surface")
        obj.addProperty("App::PropertyFloat", "Tolerance",
                        "TrimByIntersection", "Intersection tolerance")
        obj.Tolerance = 1e-4

    def execute(self, obj):
        if not obj.FaceA or not obj.FaceB:
            return "link both surfaces to trim (FaceA and FaceB)"
        fa = _first_face(obj.FaceA)
        fb = _first_face(obj.FaceB)
        if fa is None or fb is None:
            return "FaceA/FaceB have no faces to trim"
        trimmed_a, trimmed_b, _wire = core.trim_faces_by_intersection(
            fa, fb, tol=float(obj.Tolerance))
        obj.Shape = Part.makeCompound([trimmed_a, trimmed_b])
        return None


@_reported_feature
class MirrorFP(_BaseFP):
    """One-way parametric mirror: Source -> a derived mirrored copy,
    optionally welded into one continuous shell/solid. Two objects
    (Source + this one), the mirror always re-derived from the source via
    FreeCAD's own dependency graph -- for live bidirectional point-
    dragging on a SINGLE curve instead (no second object), see
    editmode.PointEditor.set_symmetry (CurvePanel's "Symmetric editing"
    checkbox). Wraps rfstudio.mirror.mirror_shape, welding via
    core.stitch_shell. See panel_solids.MirrorPanel (RFS_Mirror) for the
    editing UI."""
    Kind = "Mirror"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", "Mirror",
                        "Object to mirror (curve, surface, or solid)")
        obj.addProperty("App::PropertyEnumeration", "Plane", "Mirror",
                        "Mirror plane. 'Pick from model' is a transient "
                        "UI-only value (see MirrorPanel) that always "
                        "resolves to Custom's Base/Normal by the time "
                        "execute() runs.")
        obj.Plane = ["XY", "YZ", "ZX", "Custom", "Pick from model"]
        obj.Plane = "XY"
        obj.addProperty("App::PropertyVector", "Base", "Mirror",
                        "Plane base point (Custom / Pick from model only)")
        obj.Base = FreeCAD.Vector(0, 0, 0)
        obj.addProperty("App::PropertyVector", "Normal", "Mirror",
                        "Plane normal (Custom / Pick from model only)")
        obj.Normal = FreeCAD.Vector(0, 0, 1)
        obj.addProperty("App::PropertyBool", "WeldSeam", "Mirror",
                        "Stitch Source and its mirror into one continuous "
                        "shell/solid instead of two separate shapes")
        obj.WeldSeam = False
        obj.addProperty("App::PropertyBool", "ShowInputs", "Mirror",
                        "Keep Source visible alongside the mirrored copy")
        obj.ShowInputs = True

    def execute(self, obj):
        src = obj.Source
        if src is None:
            return "link the object to mirror (Source)"
        shape = getattr(src, "Shape", None)
        if shape is None or shape.isNull():
            return "the Source object has no geometry yet"
        base, normal = plane_base_normal(obj.Plane, obj.Base, obj.Normal)
        result, welded = mirror_shape(
            shape, base, normal,
            weld=bool(obj.WeldSeam), stitch_fn=core.stitch_shell)
        obj.Shape = result
        # Plain runtime attribute, not an addProperty -- MirrorPanel.recompute()
        # reads this right after each self.obj.recompute() to report whether a
        # requested weld actually succeeded; it doesn't need to survive a
        # save/reload, only the current session.
        obj._LastWeldOK = welded
        if bool(obj.WeldSeam) and not welded:
            _built_with_warning(
                obj, "the weld failed (Source's boundary may not touch the "
                     "mirror plane) -- this is an unwelded compound")
            FreeCAD.Console.PrintWarning(
                "Railform Mirror: weld requested but stitching failed "
                "(Source's boundary may not touch the mirror plane) -- "
                "showing an unwelded compound instead.\n")
        # Single-link source: apply_input_visibility only handles link
        # LISTS (see groups.py), so drive Source's visibility from
        # ShowInputs directly -- same pattern as PolylineFilletFP.
        if getattr(src, "ViewObject", None) is not None:
            src.ViewObject.Visibility = bool(obj.ShowInputs)


@_reported_feature
class MirrorGroupFP(_BaseFP):
    """Mirror every object in Sources across one plane in a single step --
    the per-folder counterpart to MirrorFP. Select everything under a
    Railform Curves/Surfaces folder, invoke RFS_MirrorGroup: each source
    is mirrored independently (optionally welded to ITS OWN mirror), and
    all N results are combined into one compound Shape. To weld the
    WHOLE resulting assembly into one continuous shell instead, run
    StitchShellPanel on the result afterward -- not reinvented here."""
    Kind = "MirrorGroup"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkList", "Sources", "MirrorGroup",
                        "Objects to mirror (curves, surfaces, or solids)")
        obj.addProperty("App::PropertyEnumeration", "Plane", "MirrorGroup",
                        "Mirror plane")
        obj.Plane = ["XY", "YZ", "ZX", "Custom"]
        obj.Plane = "XY"
        obj.addProperty("App::PropertyVector", "Base", "MirrorGroup",
                        "Plane base point (Custom only)")
        obj.Base = FreeCAD.Vector(0, 0, 0)
        obj.addProperty("App::PropertyVector", "Normal", "MirrorGroup",
                        "Plane normal (Custom only)")
        obj.Normal = FreeCAD.Vector(0, 0, 1)
        obj.addProperty("App::PropertyBool", "WeldSeam", "MirrorGroup",
                        "Weld each source to its own mirror (independently, "
                        "not the whole group into one shell)")
        obj.WeldSeam = False
        obj.addProperty("App::PropertyBool", "ShowInputs", "MirrorGroup",
                        "Keep all sources visible alongside their mirrors")
        obj.ShowInputs = True

    def execute(self, obj):
        sources = [s for s in (obj.Sources or []) if getattr(s, "Shape", None)]
        if not sources:
            return "add at least one object with geometry to mirror"
        base, normal = plane_base_normal(obj.Plane, obj.Base, obj.Normal)
        results, welds = [], []
        for src in sources:
            result, welded = mirror_shape(
                src.Shape, base, normal,
                weld=bool(obj.WeldSeam), stitch_fn=core.stitch_shell)
            results.append(result)
            welds.append(welded)
        obj.Shape = Part.Compound(results)
        # Plain runtime attribute (not addProperty), index-aligned with
        # Sources as of this execute() call -- session-only, same
        # convention as MirrorFP's own _LastWeldOK.
        obj._LastWeldOK = welds
        if bool(obj.WeldSeam) and not all(welds):
            _built_with_warning(
                obj, "%d of %d source(s) welded; the rest are unwelded "
                     "(boundary may not touch the mirror plane)"
                     % (sum(welds), len(welds)))
            FreeCAD.Console.PrintWarning(
                "Railform MirrorGroup: %d/%d source(s) welded -- the rest "
                "fell back to an unwelded compound (boundary may not touch "
                "the mirror plane).\n" % (sum(welds), len(welds)))
        groups.apply_input_visibility(obj, ["Sources"])
        return None


# --------------------------------------------------------------------------- #
_FP = {"Loft": LoftFP, "Gordon": GordonFP, "Coons": CoonsFP,
       "Sweep": Sweep2RailFP, "SweepN": SweepNFP, "Fill": PlateFillFP,
       "Match": MatchSurfaceFP,
       "Offset": OffsetFP, "Thicken": ThickenFP, "Shell": ShellFP,
       "Sections": ExtractSectionsFP, "SectionCurve": SectionCurveFP,
       "ExtendSurf": ExtendSurfFP, "BlendSurf": BlendSurfFP,
       "BlendSurfClosed": BlendSurfClosedFP,
       "N_sidedPatch": N_sidedPatchFP,
       "InterpCurve": InterpCurveFP, "ControlCurve": ControlCurveFP,
       "ApproxCurve": ApproxCurveFP, "Polyline": PolylineFP,
       "BezierCurve": BezierCurveFP, "PolylineFillet": PolylineFilletFP,
       "JoinCurve": JoinCurveFP, "Mirror": MirrorFP,
       "MirrorGroup": MirrorGroupFP,
       "Boolean": BooleanFP, "MeshToSurface": MeshToSurfaceFP,
       "HiddenLineDrawing": HiddenLineDrawingFP,
       "TrimByIntersection": TrimByIntersectionFP,
       "BlendCurve": BlendCurveFP, "LawCurve": LawCurveFP}
_LABEL = {"Loft": "RailformLoft", "Gordon": "RailformGordon",
          "Coons": "RailformCoons", "Sweep": "RailformSweep",
          "SweepN": "RailformSweepN",
          "ExtendSurf": "RailformExtendSurf",
          "Fill": "RailformFill", "Match": "RailformMatch",
          "Offset": "RailformOffset", "Thicken": "RailformThicken",
          "Shell": "RailformShell", "BlendSurf": "RailformBlendSurf",
          "Sections": "RailformSections", "SectionCurve": "RailformSectionCurve",
          "BlendSurfClosed": "RailformBlendSurfClosed",
          "N_sidedPatch": "RailformN_sidedPatch",
          "InterpCurve": "RailformInterpCurve", "ControlCurve": "RailformControlCurve",
          "ApproxCurve": "RailformApproxCurve", "Polyline": "RailformPolyline",
          "BezierCurve": "RailformBezierCurve",
          "PolylineFillet": "RailformPolylineFillet",
          "JoinCurve": "RailformJoinCurve", "Mirror": "RailformMirror",
          "MirrorGroup": "RailformMirrorGroup",
          "Boolean": "RailformBoolean",
          "MeshToSurface": "RailformMeshToSurface",
          "HiddenLineDrawing": "RailformHiddenLine",
          "TrimByIntersection": "RailformTrimByIntersection",
          "BlendCurve": "RailformBlendCurve",
          "LawCurve": "RailformLawCurve"}

# which link-list properties each kind exposes (panel reads this)
GROUPS = {
    "Loft":   [("Profiles",   "Profiles",    "Cross-sections to loft through (≥ 2)"),
               ("GuideRails", "Guide Rails", "Optional path constraints")],
    "Gordon": [("UCurves", "U curves", "U-direction curves"),
               ("VCurves", "V curves", "V-direction curves")],
    "Coons":  [("Boundaries", "Boundaries", "Exactly 4 edges")],
    "Sweep":  [("Rail1",    "Rail 1",    "Spine rail — one curve"),
               ("Rail2",    "Rail 2",    "Guide rail — one curve"),
               ("Profiles", "Profiles",  "Cross-section curves (≥ 1)")],
    "SweepN": [("Rails",    "Rails",     "Rail curves in order (>= 2; "
                                           "reorder with the arrows -- "
                                           "the first and last bound the "
                                           "sweep)"),
               ("Profiles", "Profiles",  "Cross-section curves (≥ 1)")],
    "ExtendSurf": [("BaseSurface", "Base Surface", "Surface to extend")],
    "BlendSurfClosed": [("Faces", "Faces",
                         "Faces around the hole, in ring order (>= 3)")],
    "Fill":   [("Boundaries", "Boundaries", "Boundary curves (>= 3)")],
    "Match":  [("Reference", "Reference surfaces", "One or more reference surfaces"),
           ("Target",    "Target",             "Surface to rebuild (exactly 1)")],
    "N_sidedPatch": [("Boundaries", "Boundaries", "Boundary curves (≥ 3)")],
    "InterpCurve": [("Points", "Points", "Interpolation points")],
    "ControlCurve": [("Points", "Points", "Control points"),
                     ("Weights", "Weights", "Weights for control points")],
    "ApproxCurve": [("Points", "Points", "Points to approximate")],
    "Polyline": [("Points", "Points", "Points")],
    "BezierCurve": [("Points", "Points", "Control points"),
                    ("LeftHandles", "Left Handles", "Left control handles"),
                    ("RightHandles", "Right Handles", "Right control handles")],
    "MirrorGroup": [("Sources", "Sources",
                     "Curves, surfaces, or solids to mirror (>= 1)")],
}
LIMITS = {"Loft":   {"Profiles": (2, None), "GuideRails": (0, None)},
          "Gordon": {},
          "Coons":  {"Boundaries": (4, 4)},
          "Sweep":  {"Rail1": (1, 1), "Rail2": (1, 1), "Profiles": (1, None)},
          "SweepN": {"Rails": (2, None), "Profiles": (1, None)},
          "ExtendSurf": {"BaseSurface": (1, 1)},
          "BlendSurfClosed": {"Faces": (3, None)},
          "Fill":   {"Boundaries": (3, None)},
          "Match":  {"Reference": (1, None), "Target": (1, 1)},
          "N_sidedPatch": {"Boundaries": (3, None)},
          "InterpCurve": {"Points": (2, None)},
          "ControlCurve": {"Points": (2, None), "Weights": (0, None)},
          "ApproxCurve": {"Points": (2, None)},
          "Polyline": {"Points": (2, None)},
          "BezierCurve": {"Points": (2, None)},
          "MirrorGroup": {"Sources": (1, None)}}


def _style_curve_vobj(vobj):
    """Thicker blue wire on new curve objects -- the SolidWorks sketch
    wire look, so fresh curves don't render as hairlines."""
    try:
        vobj.LineColor = (0.20, 0.45, 1.00)
        vobj.LineWidth = 3.0
    except Exception:
        pass


def set_curve_role(obj, role):
    """Assign curve role ('Profile', 'GuideRail', or 'None') for surface auto-seeding.
    Applies distinct color styling in the 3D viewport.
    """
    if obj is None:
        return "None"
    r = role if role in ("Profile", "GuideRail") else "None"
    if not hasattr(obj, "RailformRole"):
        try:
            obj.addProperty("App::PropertyString", "RailformRole", "Railform",
                            "Role in surfacing: Profile or GuideRail")
        except Exception:
            pass
    try:
        obj.RailformRole = r
    except Exception:
        pass
    vobj = getattr(obj, "ViewObject", None)
    if vobj is not None:
        try:
            if r == "Profile":
                vobj.LineColor = (0.15, 0.65, 1.00)  # Profile cyan
                vobj.LineWidth = 3.5
            elif r == "GuideRail":
                vobj.LineColor = (1.00, 0.65, 0.10)  # Rail amber/gold
                vobj.LineWidth = 3.5
            else:
                _style_curve_vobj(vobj)
        except Exception:
            pass
    return r


def get_curve_role(obj):
    """Read the assigned role of a curve ('Profile', 'GuideRail', or 'None')."""
    if obj is None:
        return "None"
    return getattr(obj, "RailformRole", "None") or "None"


def make_surface(kind, doc=None):
    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument()
    obj = doc.addObject("Part::FeaturePython", _LABEL[kind])
    _FP[kind](obj)
    if obj.ViewObject is not None:
        SurfaceVP(obj.ViewObject)
    groups.add_to_group(obj, "Surfaces")
    return obj


def make_curve(kind, doc=None):
    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument()
    obj = doc.addObject("Part::FeaturePython", _LABEL[kind])
    _FP[kind](obj)
    if obj.ViewObject is not None:
        _style_curve_vobj(obj.ViewObject)
        # Attach the ViewProvider proxy (CurveVP) so double-clicking the
        # curve enters point-edit mode via setEdit(). Do NOT instantiate a
        # PointEditor here: PointEditor is the interactive editor, not a
        # ViewProvider (it never sets vobj.Proxy), and building one at
        # creation-time left a second editor -- with its own duplicate
        # mouse-event callbacks and Coin overlay -- leaked onto the view on
        # top of the one the curve panel builds. The Part::FeaturePython's
        # own view provider still renders obj.Shape either way.
        CurveVP(obj.ViewObject)
    groups.add_to_group(obj, "Curves")
    return obj


def make_sections(source, doc=None):
    """Create a live ExtractSections object for `source` (any surface
    object); filed under Curves and styled like a curve."""
    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument()
    obj = doc.addObject("Part::FeaturePython", _LABEL["Sections"])
    ExtractSectionsFP(obj)
    if source is not None:
        obj.Source = source
    _attach_sections_vp(obj)
    groups.add_to_group(obj, "Curves")
    return obj


def section_curve_children(sections_obj):
    """The SectionCurve objects currently attached to `sections_obj`."""
    return [o for o in sections_obj.Document.Objects
            if type(getattr(o, "Proxy", None)).__name__ == "SectionCurveFP"
            and getattr(o, "Sections", None) == sections_obj]


def make_section_curves(sections_obj):
    """Split an ExtractSections object into one live SectionCurve object per
    section, tagged Profile (Cross-sections) or GuideRail (Rails) so Loft /
    Sweep / SweepN auto-seed from them.

    RE-RUNNABLE: existing children are reused (never duplicated), missing
    ones are created, and children whose index fell off the end after Count
    was lowered are deleted -- so running it again after changing Count or
    Direction brings the curve set back in sync. Returns the current
    children, ordered by Index. Sets `sections_obj.SectionsSync` to a short
    created/reused/removed summary."""
    doc = sections_obj.Document
    shp = getattr(sections_obj, "Shape", None)
    n = len(shp.Edges) if shp is not None and not shp.isNull() \
        else int(sections_obj.Count)
    role = "GuideRail" if str(sections_obj.Direction) == "Rails" else "Profile"
    by_index = {}
    removed = 0
    for o in section_curve_children(sections_obj):
        i = int(o.Index)
        if i in by_index or not 0 <= i < n:         # duplicate or orphan
            doc.removeObject(o.Name)
            removed += 1
        else:
            by_index[i] = o
    created = 0
    out = []
    for i in range(n):
        o = by_index.get(i)
        if o is None:
            o = doc.addObject("Part::FeaturePython", _LABEL["SectionCurve"])
            SectionCurveFP(o)
            o.Sections = sections_obj
            o.Index = i
            _attach_sections_vp(o)
            groups.add_to_group(o, "Curves")
            created += 1
        set_curve_role(o, role)                      # Direction may have changed
        out.append(o)
    doc.recompute()
    try:
        sections_obj.SectionsSync = "%d curve(s): %d created, %d reused, %d removed" % (
            n, created, n - created, removed)
    except Exception:
        pass
    return out


def make_polyline_fillet(source, doc=None):
    """Create a PolylineFillet that rounds `source`'s corners (see
    PolylineFilletFP). `source` may be None and assigned later by the panel."""
    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument()
    obj = doc.addObject("Part::FeaturePython", _LABEL["PolylineFillet"])
    PolylineFilletFP(obj)
    if source is not None:
        obj.Source = source
    if obj.ViewObject is not None:
        _style_curve_vobj(obj.ViewObject)
        CurveVP(obj.ViewObject)
    groups.add_to_group(obj, "Curves")
    return obj


def make_join_curve(sources, doc=None):
    """Create a JoinCurve that welds `sources` (a list of curves) into one Wire
    (see JoinCurveFP). `sources` may be None/empty and set later by the panel."""
    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument()
    obj = doc.addObject("Part::FeaturePython", _LABEL["JoinCurve"])
    JoinCurveFP(obj)
    if sources:
        obj.Sources = list(sources)
    if obj.ViewObject is not None:
        _style_curve_vobj(obj.ViewObject)
        CurveVP(obj.ViewObject)
    groups.add_to_group(obj, "Curves")
    return obj


class CurveVP(object):
    """Shared ViewProvider for curve objects."""

    def __init__(self, vobj):
        vobj.Proxy = self
        try:
            self.kind = vobj.Object.Proxy.Kind
        except Exception:
            self.kind = None

    def getIcon(self):
        return _kind_icon(getattr(self, "kind", None), "rfs_interp.svg")

    def __getstate__(self):
        return {"kind": getattr(self, "kind", None)}

    def __setstate__(self, state):
        self.kind = state.get("kind") if isinstance(state, dict) else None
        return None

    def onChanged(self, vobj, prop):
        pass

    def execute(self, vobj):
        return

    def doubleClicked(self, vobj):
        # Open the full curve panel (coordinate table, Edit-knots toggle,
        # insert-on-click) in edit mode instead of the bare Coin PointEditor
        # that setEdit builds -- this is what restores the parameter panel on
        # double-click. Returning True marks the double-click handled so
        # FreeCAD does not also call setEdit. Lazy import avoids a
        # parametric <-> taskpanels import cycle at module load.
        try:
            from rfstudio import taskpanels
            if FreeCADGui.Control.activeDialog():
                return True
            kind = getattr(self, "kind", None) or getattr(
                getattr(vobj.Object, "Proxy", None), "Kind", None)
            if kind == "PolylineFillet":
                panel = taskpanels.PolylineFilletPanel(edit_obj=vobj.Object)
            elif kind == "JoinCurve":
                panel = taskpanels.JoinCurvePanel(edit_obj=vobj.Object)
            else:
                panel = taskpanels.CurvePanel(edit_obj=vobj.Object)
            FreeCADGui.Control.showDialog(panel)
            return True
        except Exception as exc:
            FreeCAD.Console.PrintError(
                "Railform: open edit panel failed (%s)\n" % exc)
            return False

    def setEdit(self, vobj, mode=0):
        # Editing is only allowed via double-click in the tree browser
        # (CurveVP.doubleClicked).  Returning False here blocks all other
        # entry points (Edit menu, toolbar edit buttons, etc.) so curves
        # are not editable except through the browser double-click.
        return False

    def unsetEdit(self, vobj, mode=0):
        if hasattr(self, 'edit_mode'):
            self.edit_mode.finish()
            del self.edit_mode
        return


class SectionsVP(CurveVP):
    """ViewProvider for ExtractSections / SectionCurve objects.

    Without a Python view provider a bare Part::FeaturePython built from
    code gets NO display mode, so the section curves were never drawn in the
    3D view. Reuses CurveVP's attach/state handling but has its own icon and
    does NOT open the curve point-edit panel on double-click (these curves
    are derived from a surface; edit Count / Direction instead)."""

    def getIcon(self):
        name = "rfs_sectioncurves.svg" if getattr(self, "kind", None) == \
            "SectionCurve" else "rfs_sections.svg"
        return _icon(name)

    def doubleClicked(self, vobj):
        return False


def _attach_sections_vp(obj):
    vo = getattr(obj, "ViewObject", None)
    if vo is not None:
        _style_curve_vobj(vo)
        SectionsVP(vo)


# --------------------------------------------------------------------------- #
class SurfaceVP(object):
    """Shared ViewProvider for surface objects."""

    def __init__(self, vobj):
        vobj.Proxy = self
        try:
            self.kind = vobj.Object.Proxy.Kind
        except Exception:
            self.kind = None
        vobj.addProperty("App::PropertyBool", "ShowEdges", "View",
                        "Show edges")
        vobj.ShowEdges = False
        vobj.addProperty("App::PropertyBool", "ShowAxis", "View",
                        "Show axis")
        vobj.ShowAxis = False
        vobj.addProperty("App::PropertyBool", "ShowSamples", "View",
                        "Show surface sample points")
        vobj.ShowSamples = False

    def getIcon(self):
        return _kind_icon(getattr(self, "kind", None), "rfs_loft.svg")

    def __getstate__(self):
        return {"kind": getattr(self, "kind", None)}

    def __setstate__(self, state):
        self.kind = state.get("kind") if isinstance(state, dict) else None
        return None
    
    def onChanged(self, vobj, prop):
        if prop == "ShowEdges":
            # Edge overlay = the "Flat Lines" display mode; off = plain "Shaded".
            try:
                vobj.DisplayMode = "Flat Lines" if vobj.ShowEdges else "Shaded"
            except Exception:
                pass
        # "ShowSamples" has no implementation yet. The old code only called a
        # method that doesn't exist, so it is deliberately a no-op for now.

    def execute(self, vobj):
        return

    def setEdit(self, vobj, mode=0):
        # Editing is only allowed via double-click in the tree browser
        # (SurfaceVP.doubleClicked).  Returning False here blocks all other
        # entry points so surfaces are not editable except through the
        # browser double-click.
        return False

    def unsetEdit(self, vobj, mode=0):
        if hasattr(self, 'edit_mode'):
            self.edit_mode.finish()
            del self.edit_mode
        return

    def doubleClicked(self, vobj):
        """Open NURBS Push/Pull panel for direct surface control-point
        editing.  This is the only entry point for NURBS Push/Pull -- it
        was removed from the curated toolbar so it cannot be launched
        accidentally from a button."""
        try:
            from rfstudio import panel_nurbspull
            if FreeCADGui.Control.activeDialog():
                return True
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(vobj.Object)
            panel = panel_nurbspull.createPanel()
            FreeCADGui.Control.showDialog(panel)
            return True
        except Exception as exc:
            FreeCAD.Console.PrintError(
                "Railform: NURBS Push/Pull open failed (%s)\n" % exc)
            return False