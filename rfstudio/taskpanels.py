# -*- coding: utf-8 -*-
"""Curated task panels -- re-export shim.

Implementations live in:
  * rfstudio.panel_base    -- selection helpers, _CurveGroup widget, and the
                              _EditPanelBase / _ReportPanelBase scaffolding
  * rfstudio.panel_curve   -- CurvePanel, BlendPanel
  * rfstudio.panel_surface -- SurfacePanel, LoftPanel, OffsetThickenPanel,
                              ShellPanel, BlendSurfPanel
  * rfstudio.panel_qa      -- SurfaceReviewPanel, WorkflowGuidePanel
  * rfstudio.panel_import  -- ImportRailsPanel
  * rfstudio.panel_solids  -- BooleanPanel, MeshToSurfacePanel,
                              HiddenLineExportPanel, MirrorPanel

Everything is re-exported under this name, so both
`from rfstudio import taskpanels; taskpanels.LoftPanel(...)` and
`from rfstudio.taskpanels import LoftPanel` work.

GUI-only. The geometry these panels drive lives in rfstudio.core.
"""

from rfstudio.panel_base import (  # noqa: F401
    _std_buttons, _selected_objects, _selected_faces, _selected_points,
    _CurveGroup, _EditPanelBase, _ReportPanelBase,
)
from rfstudio.panel_curve import _CoordSpin, CurvePanel, BlendPanel  # noqa: F401
from rfstudio.panel_lawcurve import LawCurvePanel  # noqa: F401
from rfstudio.panel_surface import (  # noqa: F401
    SurfacePanel, LoftPanel, OffsetThickenPanel, ShellPanel, BlendSurfPanel,
    StitchShellPanel, PolylineFilletPanel,
    JoinCurvePanel, BlendSurfClosedPanel,
    TrimByIntersectionPanel, TrimSoSPanel,
)
from rfstudio.panel_qa import (  # noqa: F401
    SurfaceReviewPanel,
    WorkflowGuidePanel,
)
from rfstudio.panel_import import ImportRailsPanel  # noqa: F401
from rfstudio.panel_solids import (  # noqa: F401
    BooleanPanel, MeshToSurfacePanel, HiddenLineExportPanel, MirrorPanel,
)