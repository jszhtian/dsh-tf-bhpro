"""Unit tests for the Linear-data mode strategy (no hardware, no BLE)."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import tf_bhpro_bridge as b


def simulate(blocks, start=100.0, half=0.3, tick=0.15):
    """blocks: list of (cycles, pause_s). Returns (state, end_time)."""
    st = b.SharedState()
    t = start
    next_tick = start
    pos = 0

    def advance(to):
        nonlocal next_tick
        while next_tick + tick <= to + 1e-9:
            next_tick += tick
            b.check_linear_pause(st, next_tick)

    for bi, (cycles, pause) in enumerate(blocks):
        n = int(round(cycles * 2))
        for _ in range(n):
            advance(t)
            st.on_linear_stream(t, pos, int(half * 1000))
            pos = 100 - pos
            t += half
        if bi < len(blocks) - 1:
            t += pause
    return st, t


# 1) 3 cycles then ~1s pause -> Mode 2 (user's example)
st, t = simulate([(3, 1.0)] * 5)
print('3-cycle pauses:', [(round(c, 2), round(d, 2)) for (_tt, c, d) in st.pauses], '->', b.rhythm_mode(st.pauses, t))
assert b.rhythm_mode(st.pauses, t) == 2

# 2) 7 cycles -> Mode 3
st, t = simulate([(7, 0.8)] * 4)
print('7-cycle pauses:', [(round(c, 2), round(d, 2)) for (_tt, c, d) in st.pauses], '->', b.rhythm_mode(st.pauses, t))
assert b.rhythm_mode(st.pauses, t) == 3

# 3) 10 cycles -> Mode 4
st, t = simulate([(10, 1.0)] * 4)
print('10-cycle pauses:', [(round(c, 2), round(d, 2)) for (_tt, c, d) in st.pauses], '->', b.rhythm_mode(st.pauses, t))
assert b.rhythm_mode(st.pauses, t) == 4

# 4) 4-cycle pauses are not a device mode cadence -> no rhythm vote
st, t = simulate([(4, 1.0)] * 4)
print('4-cycle pauses:', [(round(c, 2), round(d, 2)) for (_tt, c, d) in st.pauses], '->', b.rhythm_mode(st.pauses, t))
assert b.rhythm_mode(st.pauses, t) == 0

# 5) continuous strokes without pauses -> no rhythm vote
st, t = simulate([(12, 0.0)])
print('continuous:', len(st.pauses), 'pauses ->', b.rhythm_mode(st.pauses, t))
assert b.rhythm_mode(st.pauses, t) == 0

# 6) amplitude bands unchanged: 50<->100 (amp 0.5) -> Mode 2
assert b.mode_from_amplitude(1.0) == 1
assert b.mode_from_amplitude(0.5) == 2
assert b.mode_from_amplitude(0.3) == 3
assert b.mode_from_amplitude(0.2) == 4

# 7) explicit hold commands (same position) count as a pause
st = b.SharedState()
t = 10.0
seq = [(0, 300), (100, 300), (0, 300), (100, 300), (0, 300), (100, 300)]
for i, (p, d) in enumerate(seq):
    st.on_linear_stream(t + i * 0.3, p, d)
st.on_linear_stream(t + 1.8, 100, 1000)  # explicit hold
for k in range(1, 4):
    st.on_linear_stream(t + 1.8 + 0.25 * k, 100, 1000)
st.on_linear_stream(t + 2.8, 0, 300)  # resume
print('explicit-hold pauses:', [(round(c, 2), round(d, 2)) for (_tt, c, d) in st.pauses])
assert len(st.pauses) == 1 and abs(st.pauses[0][1] - 3.0) < 0.6  # one pause is not yet a vote

print('ALL OK')
