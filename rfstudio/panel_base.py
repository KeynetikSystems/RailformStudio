# -*- coding: utf-8 -*-
"""Shared scaffolding for GUI task panels: base classes, selection helpers,
and the reusable _CurveGroup link-list widget.

Split out so panel_curve/panel_surface/panel_qa/panel_import share ONE
implementation of:
  * _EditPanelBase   -- commit/abort-transaction + resetEdit/closeDialog
                        teardown for panels that edit a parametric doc
                        object (CurvePanel, SurfacePanel, LoftPanel, ...).
  * _ReportPanelBase -- Close-only scaffolding for run-and-report QA
                        panels with no doc object to keep re-editable.
  * _CurveGroup      -- a labelled link-list group box (Add selected /
                        Remove / optional Up-Down reorder) used by every
                        SurfacePanel kind and LoftPanel.
  * selection helpers used across panels.

GUI-only.
"""

import FreeCAD
# Delay GUI imports until actually needed to improve headless compatibility
FreeCADGui = None

def _get_qt_widgets():
    """Get QtWidgets module with compatibility handling."""
    global QtWidgets
    if 'QtWidgets' not in globals():
        from rfstudio.compat import get_qt_widgets
        QtWidgets = get_qt_widgets()
    return QtWidgets

def _ensure_freecadgui():
    """Ensure FreeCADGui is imported and available."""
    global FreeCADGui
    if FreeCADGui is None:
        import FreeCADGui
    return FreeCADGui


# ---------------------------------------------------------------------- #
# Selection helpers
# ---------------------------------------------------------------------- #
def _std_buttons():
    """Standard Ok/Cancel button set for FreeCAD task dialogs.

    Returns a plain int bitmask. On PySide6/Qt6 the ``Ok | Cancel`` result
    is a ``QDialogButtonBox.StandardButton`` flag enum that ``int()`` no
    longer accepts directly (it raises TypeError), so read its ``.value``
    when present; on PySide2/Qt5 there is no ``.value`` and ``int()`` on
    the flag works. This keeps the helper working on both bindings."""
    QtWidgets = _get_qt_widgets()
    btns = QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
    return int(getattr(btns, "value", btns))


def _selected_objects():
    """Currently selected document objects (whole-object selection)."""
    try:
        _ensure_freecadgui()
        return list(FreeCADGui.Selection.getSelection())
    except Exception:
        return []


def _selected_faces():
    """[(face, owning_object), ...] for every face in the current
    selection -- sub-face picks first, else every face of a whole-object
    pick."""
    try:
        _ensure_freecadgui()
        out = []
        for so in FreeCADGui.Selection.getSelectionEx():
            obj = so.Object
            subs = so.SubObjects or []
            got_face = False
            for sub in subs:
                if getattr(sub, "ShapeType", "") == "Face":
                    out.append((sub, obj))
                    got_face = True
            if not got_face:
                shp = getattr(obj, "Shape", None)
                if shp is not None:
                    for f in shp.Faces:
                        out.append((f, obj))
        return out
    except Exception:
        return []


def _selected_points():
    """Vector points from the current selection: sub-vertex picks first,
    else every vertex of a whole-object pick."""
    try:
        _ensure_freecadgui()
        pts = []
        for so in FreeCADGui.Selection.getSelectionEx():
            obj = so.Object
            subs = so.SubObjects or []
            got = False
            for sub in subs:
                if getattr(sub, "ShapeType", "") == "Vertex":
                    pts.append(sub.Point)
                    got = True
            if not got:
                shp = getattr(obj, "Shape", None)
                if shp is not None:
                    pts.extend(v.Point for v in shp.Vertexes)
        return pts
    except Exception:
        return []


def _notify_overlay_unavailable(panel, feature_name, exc):
    """Best-effort user-visible notice that an optional Coin3D overlay
    (highlight ring, drag gizmo, ...) could not be built on this system --
    the panel keeps working, just without that visual aid. Never raises."""
    try:
        _ensure_freecadgui()
        FreeCAD.Console.PrintWarning(
            "Railform: %s unavailable (%s) -- continuing without it.\n"
            % (feature_name, exc))
    except Exception:
        pass


# ---------------------------------------------------------------------- #
# Signal-safe recompute / gui-update helpers.
# ---------------------------------------------------------------------- #
class _BusyCursor(object):
    """Context manager: wait cursor for the duration of a synchronous
    heavy operation (mesh fit, HLR export, seam sampling, ...), so a
    multi-hundred-ms handler at least LOOKS busy instead of frozen.
    Best-effort: any Qt failure degrades to a no-op."""

    def __enter__(self):
        try:
            from PySide import QtCore, QtGui
            QtGui.QApplication.setOverrideCursor(
                QtGui.QCursor(QtCore.Qt.WaitCursor))
        except Exception:
            pass
        return self

    def __exit__(self, *exc):
        try:
            from PySide import QtGui
            QtGui.QApplication.restoreOverrideCursor()
        except Exception:
            pass
        return False


class _SelectionWatcher(object):
    """Live viewport-selection -> panel bridge (SW/NX-style selection boxes).

    FreeCAD's SelectionObserver API (`addObserver` on newer builds,
    `addSelectionObserver` on others) calls `addSelection(*args)` on the
    observer whenever the user picks something in the 3D view -- the
    callback signatures vary by version, hence `*args` everywhere. On a
    selection change we invoke the panel's current "live target": the
    focused `_CurveGroup` (its `_add_selected`) or a slot-assign closure
    a panel registered when its slot button was last clicked. Panels
    without an active target simply ignore selection changes. Attached
    lazily by `_CurveGroup`/slot panels, detached on panel close.
    """

    def __init__(self, panel):
        self.panel = panel
        self._attached_via = None

    def attach(self):
        if self._attached_via is not None:
            return True
        try:
            sel = _ensure_freecadgui().Selection
        except Exception:
            return False
        for name in ("addObserver", "addSelectionObserver"):
            add = getattr(sel, name, None)
            if add is None:
                continue
            try:
                add(self)
            except Exception:
                continue
            self._attached_via = name
            return True
        return False

    def detach(self):
        if self._attached_via is None:
            return
        try:
            sel = _ensure_freecadgui().Selection
            remove = getattr(sel, "removeObserver", None) or \
                getattr(sel, "removeSelectionObserver", None)
            if remove is not None:
                remove(self)
        except Exception:
            pass
        self._attached_via = None

    # -- FreeCAD observer callbacks (signatures vary; accept anything) -- #
    def addSelection(self, *args):
        self._on_selection_changed()

    def removeSelection(self, *args):
        pass

    def clearSelection(self, *args):
        pass

    def setPreselect(self, *args):
        pass

    def removePreselect(self, *args):
        pass

    def _on_selection_changed(self):
        target = getattr(self.panel, "_live_selection_target", None)
        if target is None:
            group = getattr(self.panel, "_active_curve_group", None)
            target = getattr(group, "_add_selected", None)
        if target is None:
            return
        try:
            target()
        except Exception as exc:
            try:
                FreeCAD.Console.PrintWarning(
                    "Railform: live selection fill failed (%s)\n" % exc)
            except Exception:
                pass


def _start_selection_watch(panel):
    """Attach (once) the panel's selection watcher; returns it or None.
    Safe no-op when the running FreeCAD build has no observer API."""
    watcher = getattr(panel, "_selection_watcher", None)
    if watcher is None:
        watcher = _SelectionWatcher(panel)
        panel._selection_watcher = watcher
    attached = watcher.attach()
    _start_doc_observe(panel)  # external property-edit sync, same lifecycle
    return watcher if attached else None


def _stop_selection_watch(panel):
    watcher = getattr(panel, "_selection_watcher", None)
    if watcher is not None:
        watcher.detach()
    _stop_doc_observe(panel)


# ---------------------------------------------------------------------- #
# Panel preferences (FreeCAD.ParamGet, same pattern as snapsettings.py /
# toolshelf.py): Live-preview state, collapsible-group state, and --
# for CREATING panels only -- last-used numeric property values, so a
# panel reopens the way the user left it (SW/NX remember-last-values).
# ---------------------------------------------------------------------- #
_PANEL_PARAMS_PATH = "User parameter:BaseApp/RailformStudio/Panels"

# Numeric properties worth remembering across panel opens.
_PREF_NUMERIC_PROPS = (
    "Samples", "Scale", "GridU", "GridV", "MaxDegree", "Tolerance",
    "Thickness", "Distance", "RailSamples", "ProfileSamples", "Radius",
)


def _panel_params():
    try:
        return FreeCAD.ParamGet(_PANEL_PARAMS_PATH)
    except Exception:
        return None


def _pref_bool(key, default):
    params = _panel_params()
    if params is None:
        return default
    try:
        return bool(params.GetBool(key, bool(default)))
    except Exception:
        return default


def _pref_set_bool(key, value):
    params = _panel_params()
    if params is not None:
        try:
            params.SetBool(key, bool(value))
        except Exception:
            pass


class _PanelDocObserver(object):
    """Document observer for EXTERNAL property edits: when the panel's
    object changes via the property editor / tree / another tool while
    the panel is open, sync the panel widgets from the object (instead
    of leaving stale values that overwrite the external edit on the
    next tick). Callback signatures vary by FreeCAD version (*args).
    Attached lazily alongside the selection watcher, detached on close."""

    def __init__(self, panel):
        self.panel = panel
        self._attached = False

    def attach(self):
        if self._attached:
            return True
        add = getattr(FreeCAD, "addDocumentObserver", None)
        if add is None:
            return False
        try:
            add(self)
        except Exception:
            return False
        self._attached = True
        return True

    def detach(self):
        if not self._attached:
            return
        remove = getattr(FreeCAD, "removeDocumentObserver", None)
        if remove is not None:
            try:
                remove(self)
            except Exception:
                pass
        self._attached = False

    def slotChangedObject(self, *args):
        # (doc, obj, prop) on current builds; be permissive.
        obj = None
        for a in args:
            if a is getattr(self.panel, "obj", None):
                obj = a
                break
        if obj is None:
            return
        if getattr(self.panel, "_syncing_external", False):
            return
        sync = getattr(self.panel, "_sync_external_state", None)
        if sync is None:
            return
        try:
            sync()
        except Exception as exc:
            try:
                FreeCAD.Console.PrintWarning(
                    "Railform: external-change sync failed (%s)\n" % exc)
            except Exception:
                pass


def _start_doc_observe(panel):
    observer = getattr(panel, "_doc_observer", None)
    if observer is None:
        observer = _PanelDocObserver(panel)
        panel._doc_observer = observer
    return observer if observer.attach() else None


def _stop_doc_observe(panel):
    observer = getattr(panel, "_doc_observer", None)
    if observer is not None:
        observer.detach()


class _RecomputeGuard(object):
    """Mixin for task panels: re-entrancy-guarded recompute +
    a COALESCED, DEFERRED FreeCADGui.updateGui().

    Panels drive geometry changes from Qt signal handlers (slider/spinner
    valueChanged, button clicked). Pumping the Qt event loop SYNCHRONOUSLY
    from inside such a handler (a bare FreeCADGui.updateGui() does exactly
    that) lets the next queued input event fire on top of the live handler
    stack. A Degree-slider drag fires dozens of _set calls per pixel, each
    ending in updateGui() => re-entrant recomputes of the SAME parametric
    shape: the recipe behind the observed multiloft freeze-then-crash
    (Report-view recompute bar never drains = freeze; the OCC shape of a
    half-finished recompute gets pushed while the renderer still holds
    it = native access violation).

    Defences, shared by every panel:
    * _recompute_obj()      -- a re-entrant call while one recompute is
      already on the stack is dropped, BUT remembered: once the outer
      recompute unwinds, one follow-up recompute runs against the newest
      property state (before, the dropped call was simply lost until the
      next widget event).
    * _defer_gui_update()   -- the event pump moves to a zero-shot Qt
      timer tick, coalesced: any burst of _set calls inside one handler
      schedules exactly ONE redraw after the stack unwinds.
    * _schedule_recompute() -- widget bursts (slider drags, stepper
      clicks, typed spin values) are debounced behind a restartable
      ~150 ms timer: every _set RESTARTS the timer, so a drag produces
      ONE recompute when it settles instead of one full OCCT build per
      tick. Discrete commits (enum/checkbox/button handlers) call
      recompute() directly and stay immediate. This is the piece that
      makes expensive panels (Gordon/Match/BlendSurf at 100-500 ms per
      build) feel responsive: the UI thread is never blocked for N
      queued builds, only for the final one.
    """

    _recompute_depth = 0
    _gui_update_scheduled = False
    _pending_recompute = False
    _debounce_ms = 150

    def _recompute_obj(self):
        """self.obj.recompute(); nested (re-entrant) calls are coalesced
        into ONE follow-up recompute after the outer one unwinds."""
        if getattr(self, "obj", None) is None:
            return
        if self._recompute_depth:
            self._pending_recompute = True
            return
        while True:
            self._pending_recompute = False
            self._recompute_depth += 1
            try:
                self.obj.recompute()
            finally:
                self._recompute_depth -= 1
            if not self._pending_recompute:
                break

    # ---- debounced recompute (widget bursts) -------------------------- #
    def _ensure_debounce_timer(self):
        timer = getattr(self, "_debounce_timer", None)
        if timer is not None:
            return timer
        try:
            from PySide import QtCore
            timer = QtCore.QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(self._on_debounce_timeout)
        except Exception:
            return None
        self._debounce_timer = timer
        return timer

    def _on_debounce_timeout(self):
        self.recompute()

    _preview_delay_ms = 60

    def _schedule_recompute(self, delay_ms=None):
        """Coalesce a burst of widget-driven recomputes into one, fired
        `delay_ms` (default _debounce_ms) after the LAST call. Falls
        back to an immediate recompute when Qt timers are unavailable
        (headless/mocked environments). Panels opting into coarse
        preview (`_supports_coarse_preview`) also get a cheap preview
        build ~60 ms into the burst, so a drag shows approximate
        geometry immediately instead of a frozen shape."""
        timer = self._ensure_debounce_timer()
        if timer is None:
            self.recompute()
            return
        timer.start(self._debounce_ms if delay_ms is None else delay_ms)
        self._schedule_coarse_preview()

    def _schedule_coarse_preview(self):
        if not getattr(self, "_supports_coarse_preview", False):
            return
        if getattr(self, "_preview_scheduled", False):
            return
        self._preview_scheduled = True

        def _tick():
            self._preview_scheduled = False
            timer = getattr(self, "_debounce_timer", None)
            if timer is None:
                return
            try:
                if not timer.isActive():
                    return  # exact build already settled -- no preview needed
            except Exception:
                pass
            self._build_coarse_preview()

        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(self._preview_delay_ms, _tick)
        except Exception:
            self._preview_scheduled = False

    def _build_coarse_preview(self):
        """Build the object with its FP's coarse-preview sampling (the
        Proxy `_preview` flag caps Samples/RailSamples/... inside
        execute()) and show it. The debounced exact build replaces it
        when the burst settles; status readouts are NOT refreshed from
        the coarse shape. No-op without a Proxy/preview-capable FP."""
        proxy = getattr(getattr(self, "obj", None), "Proxy", None)
        if proxy is None:
            return
        try:
            proxy._preview = True
            self._recompute_obj()
            self._defer_gui_update()
        except Exception:
            pass
        finally:
            try:
                proxy._preview = False
            except Exception:
                pass

    def _stop_debounce_timer(self):
        timer = getattr(self, "_debounce_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass

    def _wire_live_checkbox(self, cb, pref_key=None):
        """Connect a 'Live preview' checkbox so re-checking it flushes a
        recompute immediately (several panels created the checkbox but
        never connected it, leaving a stale shape until the next edit).
        With pref_key, the checked state is restored from / saved to
        panel preferences. Returns the checkbox for chaining."""
        if pref_key:
            try:
                cb.setChecked(_pref_bool("Live/" + pref_key, cb.isChecked()))
            except Exception:
                pass

        def _on_checked(on):
            if pref_key:
                _pref_set_bool("Live/" + pref_key, bool(on))
            if on:
                self.recompute()
        cb.toggled.connect(_on_checked)
        return cb

    def _advance_slot_target(self, slots=("FaceA", "FaceB")):
        """After a successful slot assign, point the live-selection
        target at the next still-empty slot (so successive viewport
        picks fill A, then B, like SW selection boxes)."""
        labels = getattr(self, "_slot_labels", {}) or {}
        for s in slots:
            if not getattr(self.obj, s, None) and s in labels:
                self._live_selection_target = (
                    lambda s=s, l=labels[s]: self._assign(s, l))
                return
        self._live_selection_target = None

    # ---- external-change sync (property editor / tree edits) --------- #
    def _register_binding(self, prop, sync_fn):
        """Register a widget sync: sync_fn(obj_value) sets the widget
        (signals blocked by the caller in panel helpers) from the
        object's property. Used by _sync_external_state when the
        document observer reports an external edit."""
        bindings = getattr(self, "_widget_bindings", None)
        if bindings is None:
            bindings = []
            self._widget_bindings = bindings
        bindings.append((prop, sync_fn))

    def _sync_external_state(self):
        """Refresh widgets/clurve-groups from obj after an external
        property change (document observer). Values equal to the
        widgets' current ones are skipped cheaply by the panel
        helpers' own sync functions; the _syncing_external flag stops
        any echo loop through the observer."""
        if getattr(self, "_syncing_external", False):
            return
        obj = getattr(self, "obj", None)
        if obj is None:
            return
        self._syncing_external = True
        try:
            for prop, sync_fn in getattr(self, "_widget_bindings", []) or []:
                try:
                    sync_fn(getattr(obj, prop, None))
                except Exception:
                    pass
            groups = list(getattr(self, "groups", []) or [])
            for attr in ("profiles", "rails"):
                g = getattr(self, attr, None)
                if g is not None and g not in groups:
                    groups.append(g)
            for g in groups:
                try:
                    objs = list(getattr(obj, g.prop, []) or [])
                except Exception:
                    continue
                if objs != list(getattr(g, "objs", []) or []):
                    g.objs = objs
                    try:
                        g._refresh()
                    except Exception:
                        pass
            try:
                self._update_status()
            except Exception:
                pass
        finally:
            self._syncing_external = False

    # ---- NX-style Apply (commit segment, panel stays open) draws ---- #
    def _add_apply_button(self, layout):
        """Add an 'Apply' button: commits the current transaction
        segment and starts a fresh one WITHOUT closing the panel
        (NX Apply semantics; FreeCAD's standard buttons have no Apply,
        so panels opt in explicitly). Returns the button."""
        QtWidgets = _get_qt_widgets()
        btn = QtWidgets.QPushButton("Apply")
        btn.setToolTip("Apply changes and keep this panel open "
                       "(commits progress; Cancel afterwards only "
                       "undoes changes made after the last Apply)")
        btn.clicked.connect(self._apply_keep_open)
        layout.addWidget(btn)
        return btn

    def _apply_keep_open(self, *_args):
        """Settle the current state with an exact recompute (preview
        flag cleared by recompute()), commit the transaction segment,
        and open a fresh one so editing can continue in this panel."""
        self._stop_debounce_timer()
        try:
            self.recompute()
        except Exception:
            pass
        doc = getattr(self, "doc", None)
        if doc is None:
            return False
        try:
            doc.commitTransaction()
        except Exception as exc:
            try:
                FreeCAD.Console.PrintWarning(
                    "Railform: Apply commit failed (%s)\n" % exc)
            except Exception:
                pass
            return False
        try:
            doc.openTransaction(
                getattr(self, "_transaction_title", None) or "Railform edit")
        except Exception:
            pass
        self.creating = False
        # CurvePanel counts per-pick transactions for its abort-undo
        # path; applied picks are committed now, so restart the count.
        if hasattr(self, "_pick_count"):
            self._pick_count = 0
        return True

    # ---- canonical live-preview recompute ------------------------------- #
    def recompute(self, *args, **kwargs):
        """Recompute the panel's object and refresh its status readout.

        ONE implementation for every panel. Before this, ~20 panels each
        carried their own copy and they had drifted: some caught a geometry
        failure and showed "Failed: ...", others (LoftPanel, SurfacePanel)
        let the exception escape into a Qt slot, so a bad edit left the
        panel showing geometry that no longer matched its widgets with no
        explanation -- and `_set` (widget change -> property -> recompute)
        was copy-pasted alongside it.

        Subclass contract:
          * `live` / `_live` (a QCheckBox) -- when present and unchecked, the
            property write still lands but no recompute happens (dialog
            "Live preview" off; Commit recomputes once).
          * `_status` (a QLabel) -- where a failure is reported. Panels
            without one (CurvePanel, the one-shot dialogs) get a status-bar
            flash plus a Report-view error instead.
          * `_update_status()` -- override to refresh the panel's readiness
            line after each recompute; the default does nothing.
          * `gui=` kwarg -- pass gui=False to skip the redraw (e.g. while a
            spinbox is emitting on every keystroke).
        """
        gui = kwargs.get("gui", True)
        # An explicit recompute supersedes any pending debounced one.
        self._stop_debounce_timer()
        try:
            proxy = getattr(getattr(self, "obj", None), "Proxy", None)
            if proxy is not None:
                proxy._preview = False  # exact build, never coarse
        except Exception:
            pass
        if self._live_preview_on():
            try:
                self._recompute_obj()
            except Exception as exc:
                self._show_recompute_error(exc)
                self._defer_gui_update()
                return
            if gui:
                self._defer_gui_update()
        # The status/readiness line refreshes either way: with Live preview
        # off, the shape lags but the panel must still say why it would fail.
        self._update_status()

    def _live_preview_on(self):
        """True when the panel should rebuild geometry now. Panels differ on
        the checkbox name (`live` vs `_live`); absent means always on."""
        live = getattr(self, "live", None)
        if live is None:
            live = getattr(self, "_live", None)
        if live is None:
            return True
        try:
            return bool(live.isChecked())
        except Exception:
            return True

    def _show_recompute_error(self, exc):
        """Report a failed recompute where the user is looking."""
        text = "Failed: %s" % exc
        status = getattr(self, "_status", None)
        if status is not None:
            try:
                status.setText(text)
                status.setStyleSheet(
                    "color:#c0392b;font-size:11px;padding:4px 0;")
                return
            except Exception:
                pass
        try:
            from rfstudio import statusbar
            statusbar.flash(text, error=True)
        except Exception:
            pass
        FreeCAD.Console.PrintError("Railform: %s\n" % text)

    def _update_status(self):
        """Hook: refresh this panel's readiness/status line. No-op by
        default; panels with a status label override it."""

    def _set(self, name, value, immediate=False):
        """Widget -> property -> recompute, the one write path for every
        panel. Override (calling super()) only to react to a specific
        property before recomputing (see MirrorPanel's plane pick mode).

        Debounced by default: a burst of _set calls (slider drag, spinbox
        stepping/typing) coalesces into ONE recompute ~150 ms after the
        last call. Pass immediate=True for discrete commits (enum picks,
        checkboxes) that should rebuild right away."""
        setattr(self.obj, name, value)
        if getattr(self, "creating", False) and name in _PREF_NUMERIC_PROPS \
                and isinstance(value, (int, float)) \
                and not isinstance(value, bool):
            params = _panel_params()
            if params is not None:
                key = "%s/%s" % (getattr(self, "_pref_namespace", None)
                                 or type(self).__name__, name)
                try:
                    if isinstance(value, int):
                        params.SetInt(key, int(value))
                    else:
                        params.SetFloat(key, float(value))
                except Exception:
                    pass
        if immediate:
            self._stop_debounce_timer()
            self.recompute()
        else:
            self._schedule_recompute()

    def _defer_gui_update(self):
        """Schedule ONE coalesced FreeCADGui.updateGui() on a zero-shot Qt
        timer -- never pump the event loop synchronously from a signal
        handler. Fire-and-forget; falls back to a direct (non-pumping)
        call only if Qt timers are unavailable."""
        if self._gui_update_scheduled:
            return
        self._gui_update_scheduled = True

        def _tick():
            self._gui_update_scheduled = False
            try:
                _ensure_freecadgui()
                FreeCADGui.updateGui()
            except Exception:
                pass

        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, _tick)
        except Exception:
            _tick()


# ---------------------------------------------------------------------- #
# _EditPanelBase -- parametric-object task panels (commit/abort transaction)
# ---------------------------------------------------------------------- #
class _EditPanelBase(_RecomputeGuard):
    """Shared open/commit/abort-transaction + resetEdit/closeDialog
    scaffolding for every parametric-object task panel (CurvePanel,
    BlendPanel, SurfacePanel, LoftPanel, OffsetThickenPanel, ShellPanel,
    BlendSurfPanel, ...).

    Subclasses call self._start_edit(edit_obj, title, factory) at the top
    of their __init__. It sets:
        self.doc      -- the active document
        self.creating -- True if this panel is creating a NEW object
        self.obj      -- the object being created/edited
    and opens an undo transaction for the whole edit session.

    Optional hooks a subclass may override (all default to no-ops):
        _pre_accept()     -- called just before the transaction commits
        _pre_reject()      -- called just before the transaction aborts
        _post_abort()      -- called after abort (e.g. undo extra per-pick
                             transactions -- see CurvePanel._pick_count)
        _extra_teardown()     -- extra cleanup after closing dialog
    """

    def __init__(self):
        # These will be set by subclasses
        self.doc = None
        self.creating = False
        self.obj = None

    def _start_edit(self, edit_obj, title, factory):
        """Initialize the edit session: open the undo transaction, then
        create/attach the object being edited."""
        _ensure_freecadgui()
        self.doc = FreeCAD.ActiveDocument or FreeCAD.newDocument()
        self.creating = edit_obj is None
        self._transaction_title = title
        self.doc.openTransaction(title)
        self.obj = edit_obj if edit_obj is not None else factory()
        if self.creating and self.obj is not None:
            self._apply_saved_panel_prefs()
        # Live selection + external-change watchers for the whole edit
        # session (detached in _close). Previously these attached only
        # lazily via _CurveGroup/slot clicks, so slot panels that never
        # got a click never synced external property edits.
        _start_selection_watch(self)

    def _apply_saved_panel_prefs(self):
        """Restore last-used numeric values (creating panels only --
        editing an existing object must show ITS values, not prefs)."""
        params = _panel_params()
        if params is None:
            return
        ns = getattr(self, "_pref_namespace", None) or type(self).__name__
        for prop in _PREF_NUMERIC_PROPS:
            try:
                if prop not in self.obj.PropertiesList:
                    continue
                tid = self.obj.getTypeIdOfProperty(prop)
                key = "%s/%s" % (ns, prop)
                if tid in ("App::PropertyInteger",
                           "App::PropertyIntegerConstraint"):
                    v = params.GetInt(key, -1)
                    if v >= 0:
                        setattr(self.obj, prop, v)
                elif tid == "App::PropertyFloat":
                    v = params.GetFloat(key, float("nan"))
                    if v == v:  # not NaN -> a value was stored
                        setattr(self.obj, prop, float(v))
            except Exception:
                pass

    def accept(self):
        """Accept changes and close dialog."""
        self._stop_debounce_timer()
        try:
            self._pre_accept()
        except Exception as exc:
            FreeCAD.Console.PrintWarning(
                "Railform: pre-accept hook failed (%s)\n" % exc)
        try:
            self._recompute_obj()
        except Exception:
            pass
        try:
            self.doc.commitTransaction()
        except Exception as exc:
            FreeCAD.Console.PrintWarning("Railform: commit failed (%s)\n" % exc)
        self._extra_teardown()
        self._close()
        return True

    def reject(self):
        """Reject changes and close dialog."""
        self._stop_debounce_timer()
        try:
            self._pre_reject()
        except Exception as exc:
            FreeCAD.Console.PrintWarning(
                "Railform: pre-reject hook failed (%s)\n" % exc)
        try:
            self.doc.abortTransaction()
        except Exception as exc:
            FreeCAD.Console.PrintWarning("Railform: abort failed (%s)\n" % exc)
        # _post_abort is abort-ONLY (e.g. CurvePanel undoes its extra
        # per-pick transactions here) -- it must never run on the accept
        # path, so it's called directly here rather than from _close(),
        # which both accept() and reject() call.
        try:
            self._post_abort()
        except Exception as exc:
            FreeCAD.Console.PrintWarning(
                "Railform: post-abort hook failed (%s)\n" % exc)
        self._extra_teardown()
        self._close()
        return True

    def _pre_accept(self):
        """Hook called before accepting changes."""
        pass

    def _pre_reject(self):
        """Hook called before rejecting changes."""
        pass

    def _post_abort(self):
        """Hook called after abort ONLY -- e.g. undo extra per-pick
        transactions (see CurvePanel._pick_count). Never called on accept."""
        pass

    def _extra_teardown(self):
        """Extra teardown after closing dialog. Runs on both accept and
        reject."""
        pass

    def _close(self):
        """Close the dialog."""
        self._stop_debounce_timer()
        _stop_selection_watch(self)
        try:
            _ensure_freecadgui()
            FreeCADGui.Control.closeDialog()
        except Exception:
            pass


# ---------------------------------------------------------------------- #
# Shared UI helpers (used by multiple panels)
# ---------------------------------------------------------------------- #
# NOTE: this module loads Qt LAZILY (_get_qt_widgets) so plain
# `import panel_base` works headless and at workbench startup. The
# helpers below are therefore factory FUNCTIONS, not classes: a
# `class X(QtWidgets.QGroupBox)` body would evaluate QtWidgets at
# import time and break workbench loading with
# "name 'QtWidgets' is not defined". Call sites are unaffected --
# `_CollapsibleGroup("Advanced")` etc. work exactly as before.

def _CollapsibleGroup(title, collapsed=True, pref_key=None):
    """A checkable group box whose content area collapses on toggle.

    Usage: g = _CollapsibleGroup("Advanced"); g.content_layout.addWidget(...)
    Returns the QGroupBox with a `.content_layout` attribute.
    With pref_key, the expanded/collapsed state persists across sessions.
    """
    QtWidgets = _get_qt_widgets()
    if pref_key:
        collapsed = not _pref_bool("Group/" + pref_key, not collapsed)
    box = QtWidgets.QGroupBox(title)
    box.setCheckable(True)
    box.setChecked(not collapsed)
    box.setStyleSheet("QGroupBox::indicator { width: 14px; height: 14px; }")
    inner = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(inner)
    layout.setContentsMargins(8, 4, 8, 8)
    layout.setSpacing(4)
    main = QtWidgets.QVBoxLayout(box)
    main.setContentsMargins(0, 0, 0, 0)
    main.addWidget(inner)
    box.toggled.connect(inner.setVisible)
    if pref_key:
        box.toggled.connect(
            lambda on, k=pref_key: _pref_set_bool("Group/" + k, bool(on)))
    inner.setVisible(not collapsed)
    box.content_layout = layout
    return box


def _ShortcutHintBar(shortcuts_text="X/Y/Z: lock  |  Tab: plane  |  Esc: drop  |  hover+Enter: edit constraint"):
    """A one-line bar showing viewport shortcuts. Fixed height, light style.

    Returns the QWidget with `.lbl` and a `.set_shortcuts(text)` helper.
    """
    QtWidgets = _get_qt_widgets()
    bar = QtWidgets.QWidget()
    bar.setFixedHeight(28)
    lay = QtWidgets.QHBoxLayout(bar)
    lay.setContentsMargins(8, 4, 8, 4)
    lay.setSpacing(8)
    lbl = QtWidgets.QLabel(shortcuts_text)
    lbl.setStyleSheet("color:palette(mid);font-size:10px;")
    lay.addWidget(lbl)
    lay.addStretch(1)
    bar.lbl = lbl

    def set_shortcuts(text):
        lbl.setText(text)
    bar.set_shortcuts = set_shortcuts
    return bar


# ---------------------------------------------------------------------- #
# Coordinate-table styling (points/weights grids).
# ---------------------------------------------------------------------- #
# These DELIBERATELY set no background / gridline / alternate-row / spinbox
# colours: FreeCAD's theme stylesheet (FreeCAD.qss) already styles
# QAbstractItemView / QTableView / QHeaderView / QSpinBox from the user's
# own General->Colors preferences (e.g. gridline-color:@GeneralGridLinesColor,
# alternate-background-color:@GeneralAlternateBackgroundColor), applied
# globally. Setting our own table stylesheet would OVERRIDE that theme per
# widget -- the opposite of matching it. So we only add what the theme
# can't express: axis-coloured X/Y/Z headers, a flat delete button, and a
# muted weight label. (An earlier version detected dark/light via QPalette
# and swapped two hard-coded palettes; that both fought the theme and was
# unreliable -- a global Qt stylesheet doesn't repopulate QPalette, so the
# luminance read didn't reflect what was actually painted.)
# Factory FUNCTIONS (not Qt subclasses) so this module keeps its lazy-Qt
# property (guarded by test_gui_imports #5).

# X/Y/Z header text colours matching the gizmo axes (red/green/blue). One
# mid-tone set that reads on both light and dark table backgrounds, since
# we can't reliably detect the active theme (see note above). These are a
# deliberate RFS semantic, not a theme colour, and are set as item
# foreground (not via stylesheet) so they survive whatever theme is active.
_AXIS_HEADER_RGB = ((214, 69, 69), (52, 164, 84), (58, 123, 213))


def _muted_color():
    """A neutral mid-grey for secondary/placeholder text (e.g. the
    read-only weight label) that stays legible on both light and dark
    FreeCAD themes. A single value, not theme-derived, because a global Qt
    stylesheet theme doesn't repopulate QPalette for us to read."""
    # palette(mid) is a Qt stylesheet reference to the active QPalette's Mid
    # role, so it tracks the live FreeCAD theme instead of fighting it --
    # the same principle the table styling above follows. (Only valid inside
    # a Qt style sheet; do NOT pass this to QColor(...).)
    return "palette(mid)"


def _style_point_table(table):
    """Enable the active FreeCAD theme's own alternating-row and grid
    styling (FreeCAD.qss paints those from the user's colour prefs) and
    colour the X/Y/Z header text to match the gizmo axes. Sets NO
    background / gridline / spinbox colours of its own, so the table
    inherits the active theme rather than overriding it. The first three
    header columns are assumed to be X/Y/Z."""
    from PySide import QtGui
    table.setAlternatingRowColors(True)   # use the theme's alternate colour
    table.setShowGrid(True)               # use the theme's gridline colour
    bold = QtGui.QFont()
    bold.setBold(True)
    for c, rgb in enumerate(_AXIS_HEADER_RGB):
        it = table.horizontalHeaderItem(c)
        if it is not None:
            it.setForeground(QtGui.QBrush(QtGui.QColor(*rgb)))
            it.setFont(bold)


def _delete_cell_button():
    """A flat, borderless 'x' delete button for a table cell. Inherits the
    theme's own text colour at rest (no colour override, so it matches the
    active FreeCAD theme) and turns red only on hover -- replacing the
    filled-maroon button whose rows stacked into a heavy, alarming red
    column."""
    qw = _get_qt_widgets()
    from PySide import QtCore
    btn = qw.QPushButton("×")
    btn.setFixedWidth(22)
    btn.setFlat(True)
    btn.setToolTip("Delete this point")
    try:
        btn.setCursor(QtCore.Qt.PointingHandCursor)
    except Exception:
        pass
    btn.setStyleSheet(
        "QPushButton{background:transparent;border:none;"
        "font-weight:bold;font-size:15px;padding:0;}"
        "QPushButton:hover{color:#e74c3c;}")
    return btn


# Shared status-line styling: one source for the grey/red status text
# that used to be inlined ~20 times across panels (see _status_label).
_STATUS_STYLE = "color:palette(mid);font-size:11px;padding:4px 0;"
_ERROR_STYLE = "color:#c0392b;font-size:11px;padding:4px 0;"


def _status_label(text=""):
    """Shared wrapping status line (grey, 11px) for task panels.

    This exact QLabel + word-wrap + stylesheet block was inlined in
    ~20 panel builds with drifting padding values; the factory is the
    single source (W3 -- shared widget builders). A FACTORY, not a Qt
    subclass, so this module keeps its lazy-Qt property: no Qt name is
    evaluated at import time (guarded by test_gui_imports check #5)."""
    qw = _get_qt_widgets()
    lbl = qw.QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet(_STATUS_STYLE)
    return lbl


def _panel_status(panel, text, is_error=False):
    """Route a message to a panel's status label if it has one,
    otherwise fall back to Console (never silent)."""
    if hasattr(panel, "status") and panel.status is not None:
        if is_error:
            panel.status.setStyleSheet(_ERROR_STYLE)
        else:
            panel.status.setStyleSheet(_STATUS_STYLE)
        panel.status.setText(text)
    elif is_error:
        FreeCAD.Console.PrintError("Railform: " + text + "\n")
    else:
        FreeCAD.Console.PrintWarning("Railform: " + text + "\n")


def _panel_warning(panel, text):
    _panel_status(panel, text, is_error=False)


def _panel_error(panel, text):
    _panel_status(panel, text, is_error=True)


def drop_callbacks(view, specs):
    """Defensively remove Coin event callbacks and clear their IDs.

    specs: sequence of (event_type, owner, attr_name) -- e.g.
    ``("SoMouseButtonEvent", self, "_cb_btn")``.

    Three invariants the raw ``view.removeEventCallback`` call sites kept
    violating, each a known crash/AV ingredient:

    * **Per-callback isolation** -- the old pattern wrapped all removals
      in ONE try/except, so the first failure leaked every callback
      after it (and the missing-attr AttributeError of a half-built
      editor aborted the whole teardown).
    * **Null after remove** -- IDs are always cleared, even when removal
      raises, so a second teardown (panel close + document close) can
      never hand a STALE id back: FreeCAD callback ids are numeric and
      reused, so a stale one can unregister someone else's handler.
    * **Idempotent** -- calling it twice is a no-op.

    Duck-typed on `view`; safe under freecadcmd mocks (no Qt needed)."""
    for etype, owner, attr in specs:
        cb = getattr(owner, attr, None)
        if cb is None:
            continue
        try:
            view.removeEventCallback(etype, cb)
        except Exception as exc:
            try:
                FreeCAD.Console.PrintWarning(
                    "Railform: removing %s callback failed (%s)\n"
                    % (etype, exc))
            except Exception:
                pass
        finally:
            setattr(owner, attr, None)


# ---------------------------------------------------------------------- #
# _ReportPanelBase -- run-and-report QA panels (no doc-object, Close only)
# ---------------------------------------------------------------------- #
class _ReportPanelBase(_RecomputeGuard):
    """Shared scaffolding for run-and-report QA panels
    (SurfaceReviewPanel, WorkflowGuidePanel). These measure and display
    something on demand -- no parametric doc object to keep re-editable,
    so they only need a Close button, no transaction."""

    def getStandardButtons(self):
        QtWidgets = _get_qt_widgets()
        btns = QtWidgets.QDialogButtonBox.Close
        return int(getattr(btns, "value", btns))  # PySide6 flag enum

    def accept(self):
        self._close()
        return True

    def reject(self):
        self._close()
        return True

    def _close(self):
        self._stop_debounce_timer()
        _stop_selection_watch(self)
        try:
            _ensure_freecadgui()
            FreeCADGui.Control.closeDialog()
        except Exception:
            pass


# ---------------------------------------------------------------------- #
# _CurveGroup -- reusable "named link-list" widget
# ---------------------------------------------------------------------- #
class _CurveGroup(object):
    """One labelled group box: a QListWidget of linked objects (a link-list
    property on the panel's document object), with Add-selected/Remove
    buttons and, if `draggable`, Up/Down reorder buttons.

    panel      -- the owning _EditPanelBase (needs .obj and .recompute())
    prop       -- the link-list property name on panel.obj
    title      -- group-box title
    hint       -- one-line hint shown under the title
    max_items  -- optional cap; Add-selected silently stops adding past it
    draggable  -- if True, add Up/Down reorder buttons
    """

    def __init__(self, panel, prop, title, hint, max_items=None,
                draggable=False):
        self.panel = panel
        self.prop = prop
        self.max_items = max_items
        self.objs = list(getattr(panel.obj, prop, []) or [])

        QtWidgets = _get_qt_widgets()
        self.box = QtWidgets.QGroupBox(title)
        lay = QtWidgets.QVBoxLayout(self.box)
        if hint:
            lbl = QtWidgets.QLabel(hint)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color:palette(mid);font-size:10px;")
            lay.addWidget(lbl)

        self.list = QtWidgets.QListWidget()
        self.list.setSelectionMode(
            QtWidgets.QAbstractItemView.ExtendedSelection)
        self.list.setMaximumHeight(120)
        lay.addWidget(self.list)
        # Live selection: clicking into this group makes it the panel's
        # active selection target, and starts the watcher (once) so
        # subsequent viewport picks append here without re-clicking
        # "Add selected" (SW/NX selection-box behaviour).
        self.list.clicked.connect(self._activate)
        self.list.itemSelectionChanged.connect(self._activate)

        btn_row = QtWidgets.QHBoxLayout()
        add_btn = QtWidgets.QPushButton("Add selected")
        add_btn.clicked.connect(self._add_selected)
        add_btn.clicked.connect(self._activate)
        rm_btn = QtWidgets.QPushButton("Remove")
        rm_btn.clicked.connect(self._remove_selected)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(rm_btn)
        if draggable:
            up_btn = QtWidgets.QPushButton("↑")
            up_btn.setFixedWidth(28)
            up_btn.clicked.connect(lambda: self._move(-1))
            down_btn = QtWidgets.QPushButton("↓")
            down_btn.setFixedWidth(28)
            down_btn.clicked.connect(lambda: self._move(1))
            btn_row.addWidget(up_btn)
            btn_row.addWidget(down_btn)
        lay.addLayout(btn_row)

        self._refresh()

    def _refresh(self):
        self.list.clear()
        for o in self.objs:
            self.list.addItem(getattr(o, "Label", getattr(o, "Name", "?")))

    def _activate(self, *_args):
        """Make this group the panel's live-selection target and ensure
        the selection watcher is attached (idempotent)."""
        try:
            self.panel._active_curve_group = self
            self.panel._live_selection_target = None
        except Exception:
            pass
        _start_selection_watch(self.panel)

    def _commit(self, recompute=True):
        """Write objs to the link-list property. recompute=False batches
        several group writes (e.g. panel-open prefill) behind ONE
        recompute by the caller instead of one full build per group."""
        try:
            setattr(self.panel.obj, self.prop, self.objs)
        except Exception as exc:
            FreeCAD.Console.PrintWarning(
                "Railform: could not set %s (%s)\n" % (self.prop, exc))
        if recompute and hasattr(self.panel, "recompute"):
            self.panel.recompute()

    def _add_selected(self):
        for o in _selected_objects():
            if o is self.panel.obj or o in self.objs:
                continue
            if self.max_items is not None and len(self.objs) >= self.max_items:
                break
            self.objs.append(o)
        self._refresh()
        self._commit()

    def _remove_selected(self):
        rows = sorted((self.list.row(it)
                       for it in self.list.selectedItems()), reverse=True)
        for r in rows:
            if 0 <= r < len(self.objs):
                del self.objs[r]
        self._refresh()
        self._commit()

    def _move(self, delta):
        rows = sorted(self.list.row(it) for it in self.list.selectedItems())
        if not rows:
            return
        order = rows if delta < 0 else list(reversed(rows))
        for i in order:
            j = i + delta
            if 0 <= j < len(self.objs):
                self.objs[i], self.objs[j] = self.objs[j], self.objs[i]
        self._refresh()
        for i in rows:
            j = i + delta
            if 0 <= j < len(self.objs):
                self.list.item(j).setSelected(True)
        self._commit()