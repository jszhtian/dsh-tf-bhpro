# TF-BHPRO Buttplug WebSocket bridge v3 - OSSM carrier with piston synthesis
#
# This file is now the stable public facade and executable entry point.  The
# implementation is split by responsibility (see docs/architecture.md):
#   tf_bhpro_settings.py  environment/config and shared mutable settings
#   tf_bhpro_hal.py       BLE transport, frames, GATT lock, reconnect (HAL)
#   tf_bhpro_core.py      pure Linear synthesis, rhythm/mode policy (algorithm)
#   tf_bhpro_intiface.py  Device Websocket Server protocol + OSSM decoding
#   tf_bhpro_engine.py    scheduling and orchestration (Bridge)
#
# Existing imports keep working: `from tf_bhpro_bridge import Bridge,
# SharedState, decode_frame, ...`, and the v3 tunable names (FRAME_GAP,
# WINDOW_S, EDGE_PULSE_S, ...) read/write the shared Settings object.
#
# Intiface sees the toy as the built-in "Kinky Makers OSSM" carrier (one
# feature, Oscillate + HwPositionWithDuration).  The bridge translates OSSM
# ASCII frames into native TF-BHPRO BLE MODE/LEVEL/RUN commands.  Slow Linear
# moves (duration >= TF_BHPRO_EDGE_MIN_DUR) trigger one short MODE 1 pulse per
# rising/falling edge; fast Linear moves use frequency/amplitude synthesis.
# Configuration, behaviour and all environment variables are documented in
# README.md section 9, buttplug/INSTALL.md and docs/linear-mode-strategy.md.

import os
import sys
import types
from dataclasses import fields

# Executing this file by path (and importlib tests that exec a spec) must find
# its sibling modules even when the script directory is not on sys.path.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import tf_bhpro_hal as _hal
import tf_bhpro_engine as _engine
import tf_bhpro_intiface as _intiface
from tf_bhpro_settings import (
    BASE_DIR, CONFIG_PATH, CONFIG, SETTINGS, Settings, load_bridge_config,
    load_settings,
)
from tf_bhpro_core import (
    POS_MAX, RHYTHM_TARGETS, SharedState, analyze_window, check_linear_pause,
    level_from_freq, level_from_speed, mode_from_amplitude, rhythm_mode,
)
from tf_bhpro_hal import (
    NAME_HINTS, NOTIFY_UUID, PROP_LEVEL, PROP_MODE, PROP_RUN, SERVICE_UUID,
    STOP_VALUE, TFBHPROHardware, WRITE_UUID, frame,
)
from tf_bhpro_intiface import (
    OSSM_SPEED_RE, OSSM_STREAM_RE, IntifaceDeviceLink, decode_frame,
)
from tf_bhpro_engine import Bridge

# v3 exposed these names for monkeypatching in offline tests.  Forward them
# to the HAL so old test/tools scripts (bridge.BleakClient = FakeClient,
# bridge.asyncio = FastAsyncio) keep working.
_HAL_FORWARD_NAMES = frozenset(('asyncio', 'BleakClient', 'BleakScanner', 'BleakError'))
_SETTING_NAMES = frozenset(f.name for f in fields(Settings))


class _BridgeModule(types.ModuleType):
    """Expose Settings on the v3 facade without capturing mutable values.

    `bridge.FRAME_GAP = 0.01` updates the same Settings object read by all
    layers; `bridge.FRAME_GAP` always returns the current value.  Plain
    attribute reads/writes for constants and methods are untouched.
    """

    def __getattr__(self, name):
        if name in _SETTING_NAMES:
            return getattr(SETTINGS, name)
        if name in _HAL_FORWARD_NAMES:
            return getattr(_hal, name)
        if name == 'time':
            return _engine.time
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name, value):
        if name in _SETTING_NAMES:
            setattr(SETTINGS, name, value)
            return
        if name in _HAL_FORWARD_NAMES:
            # v3 tests swap in a fake asyncio or fake bleak classes on the
            # facade. Keep every layer that imported that name in sync.
            if name == 'asyncio':
                _hal.asyncio = value
                _engine.asyncio = value
                _intiface.asyncio = value
            else:
                setattr(_hal, name, value)
            return
        if name == 'time':
            _engine.time = value
            return
        super().__setattr__(name, value)

    def __dir__(self):
        return sorted(
            set(super().__dir__()) | set(_SETTING_NAMES)
            | set(_HAL_FORWARD_NAMES) | {'time'}
        )


__all__ = [
    'Bridge', 'SharedState', 'Settings', 'SETTINGS', 'TFBHPROHardware',
    'IntifaceDeviceLink', 'frame', 'decode_frame', 'analyze_window',
    'mode_from_amplitude', 'rhythm_mode', 'check_linear_pause',
    'level_from_freq', 'level_from_speed', 'load_bridge_config',
    'load_settings', 'CONFIG', 'CONFIG_PATH', 'BASE_DIR', 'POS_MAX',
    'RHYTHM_TARGETS', 'SERVICE_UUID', 'WRITE_UUID', 'NOTIFY_UUID',
    'PROP_RUN', 'PROP_MODE', 'PROP_LEVEL', 'STOP_VALUE', 'NAME_HINTS',
    'OSSM_SPEED_RE', 'OSSM_STREAM_RE', 'time',
] + sorted(_SETTING_NAMES) + sorted(_HAL_FORWARD_NAMES)


async def main():
    print(f'[config] {CONFIG_PATH} -> address={SETTINGS.ADDRESS or "(scan by name)"}', flush=True)
    bridge = Bridge()
    await bridge.run()


if __name__ == '__main__':
    try:
        _hal.asyncio.run(main())
    except KeyboardInterrupt:
        pass

# Install the facade proxy only when this module is registered normally.
# (import tf_bhpro_bridge / running as __main__ both satisfy this.)
_module = sys.modules.get(__name__)
if _module is not None:
    _module.__class__ = _BridgeModule
