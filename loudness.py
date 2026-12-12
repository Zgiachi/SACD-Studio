"""Compatibility shim for `sacd_studio.dsp.loudness`."""

import sys as _sys
from sacd_studio.dsp import loudness as _impl

_sys.modules[__name__] = _impl
