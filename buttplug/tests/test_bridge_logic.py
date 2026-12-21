import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import tf_bhpro_bridge as b

def mk():
    return b.SharedState()

# 2 Hz full strokes: 0->1 every 0.5s
st = mk()
t = 100.0
st.on_linear_stream(t, 0, 500)
for i in range(1, 9):
    t += 0.5
    st.on_linear_stream(t, 100 if i % 2 else 0, 500)
f, a = b.analyze_window(st.samples, st.reversals, t)
print('2Hz?', round(f, 2), round(a, 2), 'state', st.lin_state, 'revs', len(st.reversals))
assert abs(f - 1.0) < 0.05, f
# expected flip: revs at t1..t8 -> 8 revs span 3.5 -> 8/2/3.5=1.14 .. wait because first segment no reversal.

# 1 Hz: 0->1->0 every 0.5s is 1 Hz; check with longer period 1.0s per half
st = mk()
st.on_linear_stream(0.0, 0, 1000)
for i in range(1, 7):
    st.on_linear_stream(i * 1.0, 100 if i % 2 else 0, 1000)
f, a = b.analyze_window(st.samples, st.reversals, 6.0)
print('1Hz?', round(f, 2), round(a, 2))

# hold: move then same position twice
st = mk()
st.on_linear_stream(10.0, 0, 300)
st.on_linear_stream(10.3, 100, 300)
print('moving', st.lin_state, st.prev_pos)
st.on_linear_stream(11.0, 100, 300)
print('hold', st.lin_state, st.hold_since, st.prev_pos)
assert st.lin_state == 'holding'
st.on_linear_stream(11.3, 0, 300)
print('resume', st.lin_state, st.prev_pos, len(st.samples), st.freq_ema)
assert st.lin_state == 'moving' and len(st.samples) == 1 and st.freq_ema == 0.0

# decode
print(b.decode_frame('set:speed:42'), b.decode_frame('stream:75:600'), b.decode_frame('go:menu'))
assert b.decode_frame('stream:75:600') == ('linear', 75, 600)
assert b.level_from_freq(1.0) == 1 and b.level_from_freq(2.5) == 15 and b.level_from_freq(1.75) == 8
print('OK')
