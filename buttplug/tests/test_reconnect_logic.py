"""Offline test for the BLE reconnect supervisor in tf_bhpro_bridge.py.

Replaces bleak with fakes and speeds up asyncio.sleep to run in a fraction
of a second. Run:  py -3 buttplug/tests/test_reconnect_logic.py
"""
import asyncio
import importlib.util
import pathlib
import sys
import types

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tf_bhpro_bridge", HERE.parent / "tf_bhpro_bridge.py")
bridge = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bridge  # facade needs its module object for the settings proxy
spec.loader.exec_module(bridge)


_real_sleep = asyncio.sleep


class FastAsyncio:
    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, t):
        return await _real_sleep(t / 100.0)


script = {"ok": False, "scans": 0, "clients": [], "writes": []}


class FakeClient:
    def __init__(self, address, disconnected_callback=None, timeout=None):
        self.address = address
        self._cb = disconnected_callback
        self.connected = False
        self.notified = False
        script["clients"].append(self)

    async def connect(self):
        if not script["ok"]:
            raise RuntimeError("fake connect failed")
        self.connected = True

    async def disconnect(self):
        self.connected = False

    @property
    def is_connected(self):
        return self.connected

    async def start_notify(self, uuid, cb):
        self.notified = True
        self.cb = cb

    async def write_gatt_char(self, uuid, data, response=False):
        if not self.connected:
            raise bridge.BleakError("not connected")
        script["writes"].append(bytes(data))


class FakeScanner:
    @staticmethod
    async def discover(timeout=8.0):
        script["scans"] += 1
        if script["scans"] == 1:
            return []
        script["ok"] = True
        return [types.SimpleNamespace(name="TF-BHPRO", address="AA:BB:CC:DD:EE:FF")]


async def main():
    bridge.asyncio = FastAsyncio()
    bridge.ADDRESS = "AA:BB:CC:DD:EE:FF"  # deterministic: do not depend on a local bridge-config.json
    bridge.FRAME_GAP = 0.001
    bridge.BleakClient = FakeClient
    bridge.BleakScanner = FakeScanner
    b = bridge.Bridge()
    task = asyncio.create_task(b.run_toy())
    for _ in range(400):
        if script["writes"]:
            break
        await asyncio.sleep(0.01)
    assert not task.done(), task.exception() if task.done() else ""
    assert script["writes"], "no STOP written after first connection"
    assert script["writes"][0] == bytes([1, 2, 0, 3, 0x1D, 2, 0xE1]), script["writes"][0].hex()
    assert len(script["clients"]) >= 2 and script["clients"][-1].notified
    c1 = script["clients"][-1]
    # 1) link drop detected by is_connected polling
    c1.connected = False
    for _ in range(400):
        if len(script["writes"]) >= 2: break
        await asyncio.sleep(0.01)
    assert not task.done()
    assert len(script["writes"]) >= 2, "no re-init STOP written after reconnect"
    # 2) link drop via bleak disconnected_callback (event-loop thread)
    c2 = script["clients"][-1]
    assert c2.connected
    script["ok"] = False
    c2._cb(c2)
    n = len(script["writes"])
    for _ in range(400):
        if len(script["writes"]) > n: break
        await asyncio.sleep(0.01)
    assert len(script["writes"]) > n, "callback drop was not recovered"
    assert not task.done()
    # 3) writer guard: a disconnected client raises a caught BleakError
    b.client.connected = False
    try:
        await b.write_toy(bridge.PROP_LEVEL, 3)
        raise AssertionError("write_toy should refuse a dead link")
    except bridge.BleakError:
        pass
    b._stopping = True
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    print("reconnect test OK: clients=%d scans=%d writes=%d" % (len(script["clients"]), script["scans"], len(script["writes"])))


if __name__ == "__main__":
    asyncio.run(main())
