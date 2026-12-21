"""Architecture and public-contract tests for the modular bridge.

These tests are offline: no BLE adapter, network socket, or Intiface process
is used. Run:  py -3 buttplug/tests/test_architecture.py
"""
import ast
import asyncio
import os
import pathlib
import sys
import tempfile
import types

HERE = pathlib.Path(__file__).resolve().parent
BUTTPLUG = HERE.parent
if str(BUTTPLUG) not in sys.path:
    sys.path.insert(0, str(BUTTPLUG))

import tf_bhpro_bridge as bridge
import tf_bhpro_core as core
import tf_bhpro_engine as engine
import tf_bhpro_hal as hal
import tf_bhpro_intiface as iface
import tf_bhpro_settings as settings


def imported_roots(path):
    tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_module_boundaries():
    core_roots = imported_roots(BUTTPLUG / "tf_bhpro_core.py")
    assert not (core_roots & {"asyncio", "bleak", "websockets", "json", "os"})
    assert not (core_roots & {"tf_bhpro_hal", "tf_bhpro_engine", "tf_bhpro_intiface"})

    settings_roots = imported_roots(BUTTPLUG / "tf_bhpro_settings.py")
    assert not (settings_roots & {"asyncio", "bleak", "websockets"})
    assert not (settings_roots & {"tf_bhpro_hal", "tf_bhpro_engine", "tf_bhpro_intiface"})

    hal_roots = imported_roots(BUTTPLUG / "tf_bhpro_hal.py")
    assert "bleak" in hal_roots
    assert not (hal_roots & {"websockets", "tf_bhpro_intiface", "tf_bhpro_engine", "tf_bhpro_core"})

    iface_roots = imported_roots(BUTTPLUG / "tf_bhpro_intiface.py")
    assert "websockets" in iface_roots
    assert not (iface_roots & {"bleak", "tf_bhpro_hal", "tf_bhpro_engine", "tf_bhpro_core"})

    engine_roots = imported_roots(BUTTPLUG / "tf_bhpro_engine.py")
    expected = {"tf_bhpro_core", "tf_bhpro_hal", "tf_bhpro_intiface", "tf_bhpro_settings"}
    assert expected <= engine_roots
    assert not (engine_roots & {"bleak", "websockets"})

    facade_roots = imported_roots(BUTTPLUG / "tf_bhpro_bridge.py")
    assert expected <= facade_roots
    assert not (facade_roots & {"bleak", "websockets"})


def test_facade_api_and_mutable_settings_contract():
    assert isinstance(bridge, types.ModuleType)
    assert bridge.Bridge is engine.Bridge
    assert bridge.SharedState is core.SharedState
    assert bridge.TFBHPROHardware is hal.TFBHPROHardware
    assert bridge.IntifaceDeviceLink is iface.IntifaceDeviceLink
    assert bridge.frame is hal.frame and bridge.decode_frame is iface.decode_frame
    assert bridge.SETTINGS is settings.SETTINGS is core.SETTINGS
    assert bridge.BleakClient is hal.BleakClient
    assert bridge.time is engine.time

    # v3 code used `from tf_bhpro_bridge import *` and direct tunable access.
    namespace = {}
    exec("from tf_bhpro_bridge import *", namespace)
    for name in ("Bridge", "FRAME_GAP", "ADDRESS", "EDGE_PULSE_S", "asyncio", "time"):
        assert name in namespace, name

    old_gap, old_address = bridge.FRAME_GAP, bridge.ADDRESS
    try:
        bridge.FRAME_GAP = 1.234
        bridge.ADDRESS = "placeholder"
        assert settings.SETTINGS.FRAME_GAP == 1.234
        assert bridge.FRAME_GAP == 1.234
        assert settings.SETTINGS.ADDRESS == "placeholder"
        assert bridge.ADDRESS == "placeholder"
        assert "FRAME_GAP" in dir(bridge) and "time" in dir(bridge)
    finally:
        bridge.FRAME_GAP = old_gap
        bridge.ADDRESS = old_address

    # A v3-style test swaps the clock or asyncio module on the facade.
    old_loop, old_time = hal.asyncio, engine.time
    sentinel_loop, sentinel_time = object(), object()
    try:
        bridge.asyncio = sentinel_loop
        assert hal.asyncio is engine.asyncio is iface.asyncio is sentinel_loop
        bridge.time = sentinel_time
        assert engine.time is sentinel_time and bridge.time is sentinel_time
    finally:
        bridge.asyncio = old_loop
        bridge.time = old_time
    assert hal.asyncio is engine.asyncio is iface.asyncio is old_loop
    assert engine.time is old_time


def test_settings_layer_precedence_and_config_parser():
    cfg = settings.Settings()
    assert cfg.FRAME_GAP == 0.35 and cfg.WINDOW_S == 3.0 and cfg.EDGE_PULSE_S == 0.45

    key_names = (
        "TF_BHPRO_ADDRESS", "TF_BHPRO_WINDOW", "TF_BHPRO_EDGE_MIN_DUR",
        "TF_BHPRO_FRAME_GAP", "TF_BHPRO_AUTO_MODE", "TF_BHPRO_MODE",
    )
    saved_env = {name: os.environ.get(name) for name in key_names}
    saved_config = settings.CONFIG
    try:
        for name in key_names:
            os.environ.pop(name, None)
        settings.CONFIG = {"address": "11:22:33:44:55:66"}
        loaded = settings.load_settings()
        assert loaded.ADDRESS == "11:22:33:44:55:66"
        assert loaded.EDGE_MIN_DUR_S == loaded.WINDOW_S == 3.0

        os.environ["TF_BHPRO_ADDRESS"] = "AA:BB:CC:DD:EE:FF"
        os.environ["TF_BHPRO_WINDOW"] = "99"
        os.environ["TF_BHPRO_EDGE_MIN_DUR"] = "0"
        loaded = settings.load_settings()
        assert loaded.ADDRESS == "AA:BB:CC:DD:EE:FF"  # env overrides config
        assert loaded.WINDOW_S == 4.0  # clamped to the 2..4 second range
        assert loaded.EDGE_MIN_DUR_S == 0.0  # explicit opt-out is preserved
    finally:
        settings.CONFIG = saved_config
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        assert settings.load_bridge_config(folder / "missing.json") == {}
        bad = folder / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        assert settings.load_bridge_config(bad) == {}
        not_object = folder / "list.json"
        not_object.write_text("[]", encoding="utf-8")
        assert settings.load_bridge_config(not_object) == {}
        good = folder / "good.json"
        good.write_text('{"address": "01:02:03:04:05:06"}', encoding="utf-8-sig")
        assert settings.load_bridge_config(good) == {"address": "01:02:03:04:05:06"}


class FakeClient:
    def __init__(self):
        self.is_connected = True
        self.notified = False
        self.writes = []
        self.disconnected = False

    async def start_notify(self, uuid, callback):
        self.notified = True

    async def write_gatt_char(self, uuid, data, response=False):
        if not self.is_connected:
            raise bridge.BleakError("not connected")
        self.writes.append((uuid, bytes(data), response))

    async def disconnect(self):
        self.disconnected = True
        self.is_connected = False


async def test_hal_output_state_machine_in_isolation():
    cfg = settings.Settings(FRAME_GAP=0.0)
    ready = []
    hw = hal.TFBHPROHardware(cfg, core.SharedState(), on_ready=lambda: ready.append(True))
    fake = FakeClient()

    def operations():
        return [(data[4], data[5]) for _uuid, data, _response in fake.writes]

    await hw._init_toy_session(fake)
    assert fake.notified and hw.client is fake and ready == [True]
    assert fake.writes[0][0] == hal.WRITE_UUID and fake.writes[0][2] is False
    assert operations() == [(hal.PROP_RUN, hal.STOP_VALUE)]
    assert not hw.state.running and hw.state.level == 0

    fake.writes.clear()
    await hw.apply_output(2, 5)
    assert operations() == [(hal.PROP_MODE, 2), (hal.PROP_LEVEL, 5)]
    assert (hw.state.running, hw.state.mode, hw.state.level) == (True, 2, 5)

    fake.writes.clear()
    await hw.apply_output(2, 5)  # unchanged output is a no-op
    assert fake.writes == []

    await hw.apply_output(3, 5)  # a new MODE resets LEVEL physically, rewrite it
    assert operations() == [(hal.PROP_MODE, 3), (hal.PROP_LEVEL, 5)]
    assert (hw.state.mode, hw.state.level) == (3, 5)

    fake.writes.clear()
    await hw.apply_output(3, 7)  # same mode, only LEVEL changes
    assert operations() == [(hal.PROP_LEVEL, 7)]

    fake.writes.clear()
    await hw.apply_output(3, 0)
    assert operations() == [(hal.PROP_RUN, hal.STOP_VALUE)]
    assert (hw.state.running, hw.state.level) == (False, 0)

    fake.writes.clear()
    await hw.apply_output(3, 0)  # already stopped: do not repeat STOP
    assert fake.writes == []

    await hw.apply_output(99, 42)  # clamp to mode 4 / level 15
    assert operations() == [(hal.PROP_MODE, 4), (hal.PROP_LEVEL, 15)]
    assert (hw.state.running, hw.state.mode, hw.state.level) == (True, 4, 15)

    fake.writes.clear()
    fake.is_connected = False
    try:
        await hw.apply_output(1, 1)
    except bridge.BleakError:
        pass
    else:
        raise AssertionError("disconnected HAL must refuse to write")
    assert fake.writes == []
    assert (hw.state.running, hw.state.mode, hw.state.level) == (True, 4, 15)


class FakeWS:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send(self, data):
        if self.fail:
            raise RuntimeError("send failed")
        self.sent.append(data)


async def test_intiface_adapter_contract():
    assert iface.decode_frame("set:speed:150") == ("osc", 100)
    assert iface.decode_frame("stream:100:3000") == ("linear", 100, 3000)
    assert iface.decode_frame("stream:5:1") == ("linear", 5, 50)
    assert iface.decode_frame("go:menu") is None

    received = []
    link = iface.IntifaceDeviceLink(settings.Settings(), on_commands=received.append)
    ws = FakeWS()
    link.ws = ws

    link.handle_text("stream:100:3000\nset:speed:25")
    assert received == ["stream:100:3000\nset:speed:25"]
    link.handle_binary(b"set:speed:37")
    assert received[-1] == "set:speed:37"
    link.handle_text("go:menu")
    assert received[-1] == "go:menu"  # adapter forwards, orchestrator decides

    count = len(received)
    link.handle_text("ping")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert ws.sent == [b"pong"] and len(received) == count
    link.handle_binary(b"ping")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert ws.sent == [b"pong", b"pong"] and len(received) == count

    link.handle_binary(b"\xff")  # non-ASCII binary is ignored, not forwarded
    assert len(received) == count

    failing = iface.IntifaceDeviceLink(settings.Settings())
    failing.ws = FakeWS(fail=True)
    await failing._send(b"pong")  # transport errors are logged, not raised


async def async_main():
    await test_hal_output_state_machine_in_isolation()
    await test_intiface_adapter_contract()


if __name__ == "__main__":
    test_module_boundaries()
    test_facade_api_and_mutable_settings_contract()
    test_settings_layer_precedence_and_config_parser()
    asyncio.run(async_main())
    print("ARCHITECTURE TESTS OK")
