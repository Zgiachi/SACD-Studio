"""Modal dialog windows for SACD Studio."""

from sacd_studio.ui.dialogs.authoring_dsp import AuthoringDspDialog, attach_tooltip
from sacd_studio.ui.dialogs.iso_metadata import EditIsoMetadataDialog
from sacd_studio.ui.dialogs.iso_picker import PickIsoTracksDialog
from sacd_studio.ui.dialogs.lookup import OnlineLookupDialog
from sacd_studio.ui.dialogs.tools_settings import ToolsSettingsDialog
from sacd_studio.ui.dialogs.track_editor import EditTrackDialog
from sacd_studio.ui.dialogs.transcoder import TranscodeDsdDialog
from sacd_studio.ui.widgets.spectrum_dialog import SpectrumAnalyzerDialog

__all__ = [
    "AuthoringDspDialog",
    "attach_tooltip",
    "EditTrackDialog",
    "SpectrumAnalyzerDialog",
    "OnlineLookupDialog",
    "PickIsoTracksDialog",
    "TranscodeDsdDialog",
    "ToolsSettingsDialog",
    "EditIsoMetadataDialog",
]
