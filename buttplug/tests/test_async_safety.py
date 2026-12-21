"""Regression tests for source switching and serialized BLE writes.

No hardware is used: a fake client records every GATT write and detects
overlapping writes. Run:  py -3 buttplug/tests/test_async_safety.py
"""
import asyncio
import importlib.util
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tf_bhpro_bridge", HERE.parent / "tf_bhpro_bridge.py")
bridge = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bridge  # facade needs its module object for the settings proxy
spec.loader.exec_module(bridge)

STOP = bridge.frame(1, bridge.PROP_RUN, bridge.STOP_VALUE)


class FakeClient:
    def __init__(self, delay=0.0):
        self.connected = True
        self.delay = delay
        self.writes = []
        self.starts = []
        self.active = 0
        self.max_active = 0
        self.notified = False

    @property
    def is_connected(self):
        return self.connected

    async def start_notify(self, uuid, cb):
        self.notified = True

    async def write_gatt_char(self, uuid, data, response=False):
        if not self.connected:
            raise bridge.BleakError("not connected")
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.starts.append(time.monotonic())
        self.writes.append(bytes(data))
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.active -= 1


async def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.005)


async def cancel(task):
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def test_source_switch_stops_previous_output():
    """Oscillate running -> first Linear frame is a hold: must send STOP."""
    old_gap = bridge.FRAME_GAP
    bridge.FRAME_GAP = 0.01
    b = bridge.Bridge()
    st = b.state
    fake = FakeClient()
    b.client = fake
    st.running = True
    st.mode = 1
    st.level = 5
    st.osc_speed = 40
    st.last_osc_time = time.monotonic()
    b._pending.clear()
    writer = asyncio.create_task(b.writer_loop())
    try:
        await asyncio.sleep(0)
        assert st.latest_source() == "osc" and st.desired() == 40
        # Exactly what an Oscillate -> Linear switch delivers first.
        b.process_commands("stream:50:300")
        assert st.latest_source() == "linear"
        assert st.desired() == 0 and st.lin_state == "holding"
        await wait_for(lambda: bool(fake.writes) and not st.running)
        assert fake.writes == [STOP], fake.writes
        assert st.running is False and st.level == 0
    finally:
        await cancel(writer)
        bridge.FRAME_GAP = old_gap


async def test_concurrent_writes_are_serialized():
    """Two writers may not overlap in write_gatt_char or ignore FRAME_GAP."""
    old_gap = bridge.FRAME_GAP
    bridge.FRAME_GAP = 0.03
    b = bridge.Bridge()
    fake = FakeClient(delay=0.02)
    b.client = fake
    try:
        await asyncio.gather(
            b.write_toy(bridge.PROP_LEVEL, 3),
            b.write_toy(bridge.PROP_LEVEL, 5),
            b.write_toy(bridge.PROP_LEVEL, 7),
        )
        assert len(fake.writes) == 3
        assert fake.max_active == 1, fake.max_active
        gaps = [fake.starts[i + 1] - fake.starts[i] for i in range(2)]
        assert min(gaps) >= 0.04, gaps  # write duration + FRAME_GAP, with tolerance
    finally:
        bridge.FRAME_GAP = old_gap


async def test_init_stop_blocks_writer_until_client_is_ready():
    """The reconnect STOP must finish before writer_loop can use the client."""
    old_gap = bridge.FRAME_GAP
    bridge.FRAME_GAP = 0.03
    b = bridge.Bridge()
    st = b.state
    fake = FakeClient(delay=0.04)
    st.osc_speed = 40
    st.last_osc_time = time.monotonic()
    st.running = True
    st.mode = 1
    st.level = 5
    init_task = asyncio.create_task(b._init_toy_session(fake))
    writer = None
    try:
        await wait_for(lambda: bool(fake.writes))
        assert fake.writes[0] == STOP
        assert fake.max_active == 1
        assert b.client is None, "client published before its init STOP completed"
        # A WebSocket command wakes the writer while the STOP is in flight.
        b._pending.set()
        writer = asyncio.create_task(b.writer_loop())
        await asyncio.sleep(0.015)
        assert fake.max_active == 1, fake.max_active
        assert len(fake.writes) == 1, fake.writes
        await init_task
        assert b.client is fake and fake.notified
        await wait_for(lambda: len(fake.writes) >= 3 and st.running)
        assert fake.max_active == 1, fake.max_active
        assert fake.writes[0] == STOP
        assert fake.writes[1] == bridge.frame(2, bridge.PROP_MODE, 1), fake.writes[1]
        assert fake.writes[2] == bridge.frame(3, bridge.PROP_LEVEL, 6), fake.writes[2]
        assert (st.mode, st.level, st.running) == (1, 6, True)
    finally:
        await cancel(writer)
        if not init_task.done():
            init_task.cancel()
            try:
                await init_task
            except asyncio.CancelledError:
                pass
        bridge.FRAME_GAP = old_gap


async def main():
    await test_source_switch_stops_previous_output()
    print("source switch test OK")
    await test_concurrent_writes_are_serialized()
    print("concurrent write test OK")
    await test_init_stop_blocks_writer_until_client_is_ready()
    print("init serialization test OK")
    print("ASYNC SAFETY TESTS OK")


if __name__ == "__main__":
    asyncio.run(main())
