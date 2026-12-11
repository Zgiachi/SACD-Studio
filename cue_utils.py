"""Compatibility shim for `sacd_studio.core.cue_utils`."""

import sys as _sys
from sacd_studio.core import cue_utils as _impl

_sys.modules[__name__] = _impl
