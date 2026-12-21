"""Regression tests for slow (duration >= sampling window) Linear moves.

Intiface UI "Toggle Oscillation" (Duration 3000 ms, Range 0..100) sends one
"stream:100:3000" / "stream:0:3000" per edge. The old frequency path turned
that into 0.15 s LEVEL-1 blips only (almost no response). Each edge now has
to produce one short MODE 1 pulse and then STOP. No hardware is used.

Run:  py -3 buttplug/tests/test_slow_linear_edge.py
"""
import asyncio
import importlib.util
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tf_bhpro_bridge", HERE.parent / "tf_bhpro_bridge.py")
b = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = b  # facade needs its module object for the settings proxy
spec.loader.exec_module(b)


def test_edges_both_directions_trigger_one_pulse():
    old = b.EDGE_MIN_DUR_S
    b.EDGE_MIN_DUR_S = 3.0
    try:
        st = b.SharedState()
        st.pending_mode = 3  # auto mode must not win while a pulse is active
        # First Toggle command 0 -> 100 from an idle bridge: the assumed initial
        # target 0 makes this a rising edge, so it pulses immediately.
        assert st.on_linear_stream(0.0, 100, 3000) is True
        assert st.lin_state == "pulsing" and st.linear_speed == 100
        assert st.pulse_until == float("inf")  # writer has not armed it yet
        assert st.target_mode() == 1
        st.pulse_until = 0.5  # pretend the writer applied the drive frames
        # Falling edge 100 -> 0: one pulse.
        assert st.on_linear_stream(3.0, 0, 3000) is True
        assert st.lin_state == "pulsing" and st.linear_speed == 100
        assert st.pulse_until == float("inf")  # writer has not armed it yet
        assert st.target_mode() == 1
        st.pulse_until = 3.5  # pretend the writer applied the drive frames
        # Rising edge 0 -> 100: the second pulse for the square wave.
        assert st.on_linear_stream(6.0, 100, 3000) is True
        assert st.lin_state == "pulsing" and st.linear_speed == 100
        assert st.pulse_until == float("inf") and st.target_mode() == 1
        st.pulse_until = 6.5
        assert st.on_linear_stream(9.0, 0, 3000) is True
        # A first target of 0 is only a baseline; the following rise still pulses.
        st = b.SharedState()
        assert st.on_linear_stream(0.0, 0, 3000) is False
        assert st.on_linear_stream(3.0, 100, 3000) is True
        print("edge directions test OK")
    finally:
        b.EDGE_MIN_DUR_S = old


def test_duration_threshold_and_strength():
    old = b.EDGE_MIN_DUR_S
    b.EDGE_MIN_DUR_S = 3.0
    try:
        # Just below the window keeps the old frequency path.
        st = b.SharedState()
        st.on_linear_stream(0.0, 0, 300)
        assert st.on_linear_stream(1.0, 100, 2999) is False
        assert st.lin_state == "moving" and len(st.samples) == 1
        # Equal to the window counts as slow (Intiface slider max = 3000 ms).
        st = b.SharedState()
        st.on_linear_stream(0.0, 0, 3000)
        assert st.on_linear_stream(3.0, 100, 3000) is True
        # A 60 % moved distance gives a proportionally weaker single pulse.
        st = b.SharedState()
        st.on_linear_stream(0.0, 0, 3000)
        assert st.on_linear_stream(3.0, 60, 3000) is True
        assert b.level_from_speed(st.linear_speed) == 9  # round(0.60 * 15)
        # Same position is a hold, not another edge; it ends an active pulse.
        assert st.on_linear_stream(4.0, 60, 3000) is False
        assert st.lin_state == "holding" and st.linear_speed == 0
        assert st.pulse_until == 0.0
        print("threshold/strength test OK")
    finally:
        b.EDGE_MIN_DUR_S = old


class FakeClient:
    def __init__(self):
        self.is_connected = True
        self.writes = []

    async def write_gatt_char(self, uuid, data, response=False):
        self.writes.append(bytes(data))
        await asyncio.sleep(0)


async def wait_for(predicate, timeout=2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.005)


async def cancel(task):
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_square_wave_writes_short_mode1_pulses():
    """Scaled-down end-to-end run through process_commands -> writer/processor."""
    names = ("FRAME_GAP", "TICK_S", "WINDOW_S", "EDGE_MIN_DUR_S", "EDGE_PULSE_S",
             "IDLE_TIMEOUT", "AUTO_MODE", "VEL_FRESH_S", "AMP_MIN", "HOLD_GRACE")
    old = {n: getattr(b, n) for n in names}
    b.FRAME_GAP = 0.012
    b.TICK_S = 0.01
    b.WINDOW_S = 0.16
    b.EDGE_MIN_DUR_S = 0.16
    b.EDGE_PULSE_S = 0.03
    b.IDLE_TIMEOUT = 0
    b.AUTO_MODE = True
    b.VEL_FRESH_S = 0.04
    b.AMP_MIN = 0.15
    b.HOLD_GRACE = 0.02
    bridge = b.Bridge()
    fake = FakeClient()
    bridge.client = fake
    bridge.state.pending_mode = 3  # would have selected MODE 3 without the pulse override
    writer = asyncio.create_task(bridge.writer_loop())
    processor = asyncio.create_task(bridge.processor_loop())
    try:
        # Same shape as Intiface Toggle Oscillation with Duration 3000 ms:
        # first target 100, then 0, 100, 0 at one duration per command.
        bridge.process_commands("stream:100:160")
        await asyncio.sleep(0.16)
        bridge.process_commands("stream:0:160")
        await asyncio.sleep(0.16)
        bridge.process_commands("stream:100:160")
        await asyncio.sleep(0.16)
        bridge.process_commands("stream:0:160")
        # Four edges (first rise, fall, rise, fall); scaled much faster than the real 3 s UI case.
        await wait_for(lambda: len(fake.writes) >= 12 and not bridge.state.running)
        await asyncio.sleep(0.03)
        got = [(w[4], w[5]) for w in fake.writes]
        expected = [(b.PROP_MODE, 1), (b.PROP_LEVEL, 15), (b.PROP_RUN, b.STOP_VALUE)] * 4
        assert got == expected, got
        assert bridge.state.linear_speed == 0
        assert bridge.state.lin_state in ("holding", "idle")
        # Every pulse is a normal frame shape with rolling sequence numbers.
        for i, w in enumerate(fake.writes):
            assert len(w) == 7 and w[0] == i % 15 + 1 and w[1:4] == bytes([2, 0, 3])
            assert (-(w[4] + w[5])) & 0xFF == w[6]
        print("slow square-wave integration test OK:", len(fake.writes), "writes")
    finally:
        await cancel(writer)
        await cancel(processor)
        for n, v in old.items():
            setattr(b, n, v)


async def main():
    test_edges_both_directions_trigger_one_pulse()
    test_duration_threshold_and_strength()
    await test_square_wave_writes_short_mode1_pulses()
    print("SLOW LINEAR EDGE TESTS OK")


if __name__ == "__main__":
    asyncio.run(main())
