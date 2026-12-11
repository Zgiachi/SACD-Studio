"""Compatibility shim for `sacd_studio.services.audio_player`."""

import sys as _sys
from sacd_studio.services import audio_player as _impl

_sys.modules[__name__] = _impl
