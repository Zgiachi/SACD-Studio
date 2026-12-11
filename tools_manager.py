"""Compatibility shim for `sacd_studio.services.tools_manager`."""

import sys as _sys
from sacd_studio.services import tools_manager as _impl

_sys.modules[__name__] = _impl
