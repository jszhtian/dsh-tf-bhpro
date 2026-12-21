# TF-BHPRO Buttplug WebSocket bridge v3 - OSSM carrier with piston synthesis
#
# Intiface exposes the toy as a "Kinky Makers OSSM" device over the Device
# Websocket Server (user communication specifier: websocket name "TF-BHPRO";
# built-in OSSM base definition: one feature with two outputs, Oscillate and
# HwPositionWithDuration). This script connects as that device, decodes the
# OSSM ASCII frames and drives the real TF-BHPRO over BLE with its native
# frame protocol (bt_toyctl.py).
#
# OSSM frames we act on (ASCII, one command per frame):
#   set:speed:{0..100}        Oscillate output (direct speed)
#   stream:{pos}:{dur}        HwPositionWithDuration output (pos 0..100, dur ms)
#   go:menu / go:strokeEngine / go:streaming   ignored (mode switching noise)
#
# Linear -> piston synthesis (the toy can only oscillate at fixed modes):
#   * Positions are normalised 0..1. We remember the last position the
#     controller asked for. A new stream command at the SAME position (within
#     TF_BHPRO_DEADBAND) means the controller wants to HOLD there: the toy is
#     stopped after TF_BHPRO_HOLD_GRACE seconds. A command at a different
#     position resumes stroking.
#   * While moving, a sliding window (TF_BHPRO_WINDOW, 2..4 s, default 3 s)
#     gathers the performed segments (p0 -> p1 over dur). Two frequency
#     estimates:
#         flip channel: direction reversals / 2 / span   (cycles per second)
#         velocity channel: |dp| / (2 * amplitude * dur)  (cycles per second,
#                           normalised to the observed amplitude)
#     final estimate = max(flip, velocity), EMA smoothed (alpha 0.5 per tick).
#   * Frequency maps to LEVEL 1..15 between TF_BHPRO_FREQ_MIN and
#     TF_BHPRO_FREQ_MAX Hz.
#   * Slow moves: one stream command whose duration is at least the sampling
#     window can never produce two usable samples inside that window. Such a
#     move is an edge, not a frequency: each target change triggers ONE short
#     pulse in MODE 1 (the "Toggle Oscillation" square wave therefore gets one
#     pulse on the rising edge and one on the falling edge). Pulse LEVEL is
#     derived from the moved distance. After the MODE/LEVEL drive sequence
#     (including its trailing frame gap) the pulse is held for
#     TF_BHPRO_EDGE_PULSE seconds and then stopped (plus tick delay); fast
#     stroke streams keep using the frequency path above.
#   * Mode (TF_BHPRO_AUTO_MODE=1): a rhythm vote over completed pauses
#     (3 / 7 / 10 stroke cycles -> MODE 2 / 3 / 4) takes priority; when
#     there is no recent rhythm evidence the amplitude band picks
#     MODE 1..4 (>=0.78 / 0.50 / 0.29). A candidate must hold for 3 ticks
#     and at least TF_BHPRO_MODE_DWELL seconds before it is applied.
#
# Environment:
#   TF_BHPRO_CONFIG       path to the external JSON config (default: bridge-config.json
#                         next to this script; holds {"address": "<ble address>"})
#   TF_BHPRO_WS_URL / TF_BHPRO_IDENTIFIER / TF_BHPRO_ADDRESS  connection
#                         (TF_BHPRO_ADDRESS overrides the config address; empty = scan)
#   TF_BHPRO_MODE         fixed mode 1..4 (default 1)
#   TF_BHPRO_AUTO_MODE    1 = pick mode 1..4 from Linear data (default 1, 0=fixed TF_BHPRO_MODE)
#   TF_BHPRO_FREQ_MIN     1 Hz -> LEVEL 1  (default 1.0)
#   TF_BHPRO_FREQ_MAX     2.5 Hz -> LEVEL 15  (default 2.5)
#   TF_BHPRO_WINDOW       linear sampling window seconds 2..4 (default 3.0)
#   TF_BHPRO_TICK         processor cadence seconds (default 0.15)
#   TF_BHPRO_AMP_MIN      min amplitude 0..1 (default 0.15)
#   TF_BHPRO_DEADBAND     pos diff treated as hold 0..1 (default 0.005)
#   TF_BHPRO_HOLD_GRACE   keep last speed after a hold starts, seconds (default 0.5)
#   TF_BHPRO_VEL_FRESH    velocity channel freshness window seconds (default 1.2)
#   TF_BHPRO_IDLE_TIMEOUT stop when no command for this long (default 1.5, 0=off)
#   TF_BHPRO_FRAME_GAP    gap between BLE writes seconds (default 0.35)
#   TF_BHPRO_PAUSE_MIN    Linear quiet gap that counts as a pause (default 0.35)
#   TF_BHPRO_PAUSE_MAX    longer pauses are ignored by the rhythm vote (default 3.0)
#   TF_BHPRO_MODE_DWELL   min seconds between automatic mode changes (default 2.0)
#   TF_BHPRO_MODE_VOTES   pauses needed to vote a rhythm mode (default 2)
#   TF_BHPRO_RHYTHM_STALE seconds without a new pause before rhythm memory fades (default 12)
#   TF_BHPRO_EDGE_MIN_DUR Linear move duration in seconds at/above which a
#                         move is treated as a slow edge (default = WINDOW, 0=off)
#   TF_BHPRO_EDGE_PULSE   on-time in seconds of one edge-triggered MODE 1 pulse
#                         after its drive frames were applied (default 0.45)

import asyncio
import json
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field

from bleak import BleakClient, BleakError, BleakScanner
import websockets

WS_URL = os.environ.get('TF_BHPRO_WS_URL', 'ws://127.0.0.1:54817')
IDENTIFIER = os.environ.get('TF_BHPRO_IDENTIFIER', 'TF-BHPRO')
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get('TF_BHPRO_CONFIG') or os.path.join(BASE_DIR, 'bridge-config.json')


def load_bridge_config(path: str) -> dict:
    """Read the external JSON config (device address etc.) next to this script."""
    try:
        with open(path, 'r', encoding='utf-8-sig') as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except Exception as exc:
        print(f'[config] cannot read {path}: {exc!r}', flush=True)
        return {}
    if not isinstance(data, dict):
        print(f'[config] {path} must contain a JSON object', flush=True)
        return {}
    return data


CONFIG = load_bridge_config(CONFIG_PATH)
# Address is never hard-coded here: env override > bridge-config.json > scan by name.
ADDRESS = (os.environ.get('TF_BHPRO_ADDRESS') or str(CONFIG.get('address') or '')).strip()
MODE_FIXED = int(os.environ.get('TF_BHPRO_MODE', '1'))
AUTO_MODE = os.environ.get('TF_BHPRO_AUTO_MODE', '1') == '1'
FREQ_MIN = float(os.environ.get('TF_BHPRO_FREQ_MIN', '1.0'))
FREQ_MAX = float(os.environ.get('TF_BHPRO_FREQ_MAX', '2.5'))
WINDOW_S = min(4.0, max(2.0, float(os.environ.get('TF_BHPRO_WINDOW', '3.0'))))
TICK_S = float(os.environ.get('TF_BHPRO_TICK', '0.15'))
AMP_MIN = float(os.environ.get('TF_BHPRO_AMP_MIN', '0.15'))
DEADBAND = float(os.environ.get('TF_BHPRO_DEADBAND', '0.005'))
HOLD_GRACE = float(os.environ.get('TF_BHPRO_HOLD_GRACE', '0.5'))
VEL_FRESH_S = float(os.environ.get('TF_BHPRO_VEL_FRESH', '1.2'))
FRAME_GAP = float(os.environ.get('TF_BHPRO_FRAME_GAP', '0.35'))
IDLE_TIMEOUT = float(os.environ.get('TF_BHPRO_IDLE_TIMEOUT', '1.5'))
PAUSE_MIN = float(os.environ.get('TF_BHPRO_PAUSE_MIN', '0.35'))
PAUSE_MAX = float(os.environ.get('TF_BHPRO_PAUSE_MAX', '3.0'))
MODE_DWELL = float(os.environ.get('TF_BHPRO_MODE_DWELL', '2.0'))
MODE_VOTES = int(os.environ.get('TF_BHPRO_MODE_VOTES', '2'))
RHYTHM_STALE = float(os.environ.get('TF_BHPRO_RHYTHM_STALE', '12.0'))
EDGE_MIN_DUR_S = max(0.0, float(os.environ.get('TF_BHPRO_EDGE_MIN_DUR', str(WINDOW_S))))
EDGE_PULSE_S = max(0.0, float(os.environ.get('TF_BHPRO_EDGE_PULSE', '0.45')))

POS_MAX = 100.0  # OSSM hw_position_with_duration range 0..100

SERVICE_UUID = '0000ffac-0000-1000-8000-00805f9b34fb'
WRITE_UUID = '0000ffb7-0000-1000-8000-00805f9b34fb'
NOTIFY_UUID = '0000ffb8-0000-1000-8000-00805f9b34fb'
PROP_RUN = 0x1D
PROP_MODE = 0x1E
PROP_LEVEL = 0x1F
STOP_VALUE = 2

NAME_HINTS = ('TF-BHPRO', 'TFBHPRO', 'BHPRO', 'TF-BH', '春风', 'CHUNFENG')

OSSM_SPEED_RE = re.compile(r'set:speed:([0-9]+)')
OSSM_STREAM_RE = re.compile(r'stream:([0-9]+):([0-9]+)')


def frame(sn: int, prop: int, value: int) -> bytes:
    chk = (-(prop + value)) & 0xFF
    return bytes([sn, 0x02, 0x00, 0x03, prop, value, chk])


def decode_frame(text: str):
    """Return ('osc', speed 0..100) | ('linear', pos 0..100, dur_ms) | None."""
    m = OSSM_SPEED_RE.match(text)
    if m:
        return ('osc', min(int(m.group(1)), 100))
    m = OSSM_STREAM_RE.match(text)
    if m:
        return ('linear', min(int(m.group(1)), 100), max(int(m.group(2)), 50))
    return None


def analyze_window(samples, reversals, now, window_s=None, amp_min=None, vel_fresh_s=None):
    """samples: iterable of (t, p0, p1, dur_s, dir), normalized positions.
    reversals: iterable of times a direction reversal was seen.
    Return (freq_hz, amplitude 0..1)."""
    window_s = WINDOW_S if window_s is None else window_s
    amp_min = AMP_MIN if amp_min is None else amp_min
    vel_fresh_s = VEL_FRESH_S if vel_fresh_s is None else vel_fresh_s
    pts = [s for s in samples if now - s[0] <= window_s]
    if len(pts) < 2:
        return 0.0, 0.0
    positions = [p for s in pts for p in (s[1], s[2])]
    amp = max(positions) - min(positions)
    if amp < amp_min:
        return 0.0, amp
    revs = [t for t in reversals if now - t <= window_s]
    freq_flip = 0.0
    if len(revs) >= 2:
        span = revs[-1] - revs[0]
        if span < 0.3:
            span = 0.3
        # consecutive reversals mark turning points (half a cycle apart),
        # so (N-1) intervals over span = half-cycles per second
        freq_flip = ((len(revs) - 1) / 2.0) / span
    freq_vel = 0.0
    for (t, p0, p1, dur_s, _d) in pts:
        if now - t <= vel_fresh_s and dur_s > 0:
            v = abs(p1 - p0) / (2.0 * amp * dur_s)
            if v > freq_vel:
                freq_vel = v
    return max(freq_flip, freq_vel), amp


def mode_from_amplitude(amp: float) -> int:
    """Amplitude bands (0..1) -> device mode 1..4 (auto mode)."""
    if amp >= 0.78:
        return 1
    if amp >= 0.50:
        return 2
    if amp >= 0.29:
        return 3
    return 4


# Mode 2/3/4 repeat: N cycles then a 0.5-1s pause; Mode 1 is continuous.
RHYTHM_TARGETS = ((2, 3.0), (3, 7.0), (4, 10.0))


def rhythm_mode(pauses, now: float) -> int:
    """Infer mode 2..4 from completed Linear pauses [(t, cycles, pause_s)]."""
    rec = [p for p in pauses if now - p[0] <= 30.0]
    if not rec or now - rec[-1][0] > RHYTHM_STALE:
        return 0  # rhythm memory fades when pauses stop coming
    if len(rec) < MODE_VOTES:
        return 0
    recent = rec[-4:]
    votes = {}
    last_seen = {}
    for idx, (_t, cycles, _dur) in enumerate(recent):
        best = None
        for mode, target in RHYTHM_TARGETS:
            diff = abs(cycles - target)
            if diff <= max(0.75, target * 0.12) and (best is None or diff < best[1]):
                best = (mode, diff)
        if best is not None:
            votes[best[0]] = votes.get(best[0], 0) + 1
            last_seen[best[0]] = idx
    if not votes:
        return 0
    # ties go to the cadence seen most recently (mode transitions settle faster)
    mode = max(votes, key=lambda m: (votes[m], last_seen[m]))
    n = votes[mode]
    if n >= MODE_VOTES and n * 2 >= len(recent):
        return mode
    return 0


def check_linear_pause(st: 'SharedState', now: float):
    """Detect a silence pause: last Linear command finished and nothing new arrived."""
    if not st.in_pause and st.lin_state == 'moving':
        quiet = now - (st.last_linear_time + st.last_linear_dur_s)
        if quiet >= PAUSE_MIN:
            st.in_pause = True
            st.pause_start = st.last_linear_time + st.last_linear_dur_s


def level_from_freq(freq_hz: float) -> int:
    """LEVEL 1 ~ FREQ_MIN Hz, LEVEL 15 ~ FREQ_MAX Hz."""
    if freq_hz <= 0:
        return 0
    span = FREQ_MAX - FREQ_MIN
    if span <= 0:
        return 15 if freq_hz >= FREQ_MAX else 1
    lvl = 1 + int(round((min(freq_hz, FREQ_MAX) - FREQ_MIN) / span * 14))
    return max(1, min(15, lvl))


def level_from_speed(speed: int) -> int:
    return max(1, min(15, round(speed * 15 / 100)))


@dataclass
class SharedState:
    running: bool = False
    mode: int = 0
    level: int = 0
    linear_speed: int = 0      # 0..100 from piston synthesis
    vibrate_speed: int = 0     # 0..100 (legacy V frames; unused by OSSM)
    osc_speed: int = 0         # 0..100 from set:speed
    freq_ema: float = 0.0
    last_linear_time: float = 0.0
    last_vibrate_time: float = 0.0
    last_osc_time: float = 0.0
    samples: deque = field(default_factory=deque)      # (t, p0, p1, dur_s, dir)
    reversals: deque = field(default_factory=deque)    # times of direction reversals
    pending_mode: int = 0
    # linear state machine: idle | moving | holding
    lin_state: str = 'idle'
    hold_since: float = 0.0
    prev_pos: float = None     # last commanded normalized position (remembered)
    last_dir: int = 0
    last_move_time: float = 0.0
    last_linear_dur_s: float = 0.0
    turn_count: int = 0       # reversals since the last pause boundary
    in_pause: bool = False    # silence gap after the last Linear command
    pause_start: float = 0.0
    pauses: deque = field(default_factory=deque)  # (t, cycles, pause_s)
    # Slow-move edge pulses. pulse_until is +inf between the trigger and the
    # writer finishing its drive frames; the writer then arms the deadline.
    pulse_until: float = 0.0

    def latest_source(self):
        t = max(self.last_linear_time, self.last_osc_time, self.last_vibrate_time)
        if t <= 0:
            return None
        if t == self.last_vibrate_time:
            return 'vibrate'
        if t == self.last_osc_time:
            return 'osc'
        return 'linear'

    def desired(self) -> int:
        src = self.latest_source()
        if src == 'vibrate':
            return self.vibrate_speed
        if src == 'osc':
            return self.osc_speed
        if src == 'linear':
            return self.linear_speed
        return 0

    def target_mode(self) -> int:
        if self.lin_state == 'pulsing':
            return 1  # edge-triggered single strokes always use continuous MODE 1
        if AUTO_MODE and 1 <= self.pending_mode <= 4:
            return self.pending_mode
        return max(1, min(4, MODE_FIXED))

    def record_pause(self, now: float, dur: float):
        """Remember a completed pause and the stroke cycles that preceded it."""
        if self.turn_count >= 2 and PAUSE_MIN <= dur <= PAUSE_MAX:
            self.pauses.append((now, (self.turn_count + 1) / 2.0, dur))
            while len(self.pauses) > 8:
                self.pauses.popleft()
        self.turn_count = 0

    def on_linear_stream(self, now: float, pos: int, dur_ms: int) -> bool:
        """Feed one OSSM stream:pos:dur command.

        Returns True when the command is a slow move that triggered one
        edge-pulse. Fast moves (dur below EDGE_MIN_DUR_S) keep using the
        original frequency/hold state machine.
        """
        p = max(0.0, min(1.0, pos / POS_MAX))
        self.last_linear_time = now
        self.last_linear_dur_s = max(dur_ms, 50) / 1000.0
        if self.prev_pos is None:
            dur_s = max(dur_ms, 50) / 1000.0
            if EDGE_MIN_DUR_S > 0 and dur_s + 1e-9 >= EDGE_MIN_DUR_S and p > DEADBAND:
                # Intiface starts its Linear target at 0 and Toggle Oscillation's
                # first slow command is 100. Treat an idle bridge's initial target
                # as 0 so the first rising edge actuates immediately instead of
                # spending three seconds learning a baseline. Only the slow-edge
                # path seeds this value; fast commands keep the old baseline rule.
                self.prev_pos = 0.0
            else:
                # First fast / zero command: remember the position; nothing to compare yet.
                self.prev_pos = p
                self.lin_state = 'holding'
                self.hold_since = now
                return False
        dp = p - self.prev_pos
        if abs(dp) <= DEADBAND:
            # Same position as the previous command -> controller holds here.
            if self.in_pause:
                self.record_pause(now, now - self.pause_start)
                self.in_pause = False
            was_pulsing = self.lin_state == 'pulsing'
            if self.lin_state != 'holding':
                self.lin_state = 'holding'
                self.hold_since = now
            if was_pulsing:
                # A hold arriving during a burst ends that one actuation now.
                self.linear_speed = 0
                self.pulse_until = 0.0
            self.prev_pos = p
            return False
        d = 1 if dp > 0 else -1
        dur_s = max(dur_ms, 50) / 1000.0
        if EDGE_MIN_DUR_S > 0 and dur_s + 1e-9 >= EDGE_MIN_DUR_S:
            # A single move longer than the sampling window is an edge, not
            # a frequency. Trigger one discrete pulse whatever the direction
            # (rising 0->1 and falling 1->0 both count as one actuation).
            # Strength follows the distance moved: full stroke -> LEVEL 15.
            level = max(1, min(15, int(round(abs(dp) * 15.0))))
            self.lin_state = 'pulsing'
            self.pulse_until = float('inf')  # armed by the writer after driving
            self.linear_speed = level * 100 // 15
            self.freq_ema = 0.0
            self.samples.clear()
            self.reversals.clear()
            self.turn_count = 0
            self.in_pause = False
            self.hold_since = 0.0
            self.last_dir = d
            self.last_move_time = now
            self.prev_pos = p
            return True
        # A command that actually moves: close any pause that just ended.
        resumed = self.in_pause or self.lin_state != 'moving'
        was_pulsing = self.lin_state == 'pulsing'
        if self.in_pause:
            self.record_pause(now, now - self.pause_start)
            self.in_pause = False
        elif self.lin_state == 'holding' and self.hold_since > 0:
            self.record_pause(now, now - self.hold_since)
        if resumed:
            # Starting a new stroke train: forget the old window.
            self.samples.clear()
            self.reversals.clear()
            self.freq_ema = 0.0
            self.pulse_until = 0.0
            if was_pulsing:
                self.linear_speed = 0
            self.last_dir = d
            self.lin_state = 'moving'
            self.turn_count = 0
        elif d != self.last_dir:
            self.reversals.append(now)
            self.last_dir = d
            self.turn_count += 1
        self.samples.append((now, self.prev_pos, p, dur_s, d))
        self.prev_pos = p
        self.last_move_time = now
        return False

    def reset_linear_to_idle(self):
        self.linear_speed = 0
        self.lin_state = 'idle'
        self.hold_since = 0.0
        self.freq_ema = 0.0
        self.last_dir = 0
        self.samples.clear()
        self.reversals.clear()
        self.pulse_until = 0.0
        # keep prev_pos: remember the last requested position


class Bridge:
    def __init__(self):
        self.client = None
        self.ws = None
        self.seq = 0
        self.state = SharedState()
        self._pending = asyncio.Event()
        # Serializes every GATT write (including the startup STOP). The
        # post-write gap is kept inside the lock so two tasks can never
        # interleave frames or run back-to-back writes without FRAME_GAP.
        self._gatt_lock = asyncio.Lock()
        self._mode_stable = 0
        self._mode_changed_at = 0.0
        self._pulse_gen = 0
        self._writer_task = None
        self._proc_task = None
        self._idle_task = None
        self._toy_task = None
        self._stopping = False
        # set by bleak's disconnected_callback or by the link poll in run_toy
        self._ble_lost = asyncio.Event()

    def next_seq(self) -> int:
        self.seq = self.seq % 15 + 1
        return self.seq

    async def _write_toy_locked(self, client, prop: int, value: int):
        """Write one frame while the caller holds self._gatt_lock."""
        if client is None or not client.is_connected:
            raise BleakError('device not connected')
        sn = self.next_seq()
        data = frame(sn, prop, value)
        try:
            await client.write_gatt_char(WRITE_UUID, data, response=False)
        except Exception as exc:
            print(f'[toy] write failed: {exc!r}', flush=True)
            raise
        print(f'[toy] sn={sn} frame={data.hex(" ")}', flush=True)
        await asyncio.sleep(FRAME_GAP)

    async def write_toy(self, prop: int, value: int):
        async with self._gatt_lock:
            await self._write_toy_locked(self.client, prop, value)

    async def apply_speed(self, speed: int):
        # Hold the lock for the whole sequence: a MODE/LEVEL pair must not be
        # split by another writer, and the state updates must match the order
        # of the BLE frames actually sent.
        async with self._gatt_lock:
            st = self.state
            client = self.client
            mode = st.target_mode()
            if speed <= 0:
                if st.running:
                    await self._write_toy_locked(client, PROP_RUN, STOP_VALUE)
                    st.running = False
                    st.level = 0
                return
            target = level_from_speed(speed)
            if not st.running or st.mode != mode:
                await self._write_toy_locked(client, PROP_MODE, mode)
                st.mode = mode
                # writing MODE makes the toy reset its LEVEL to 3: force a LEVEL write
                st.level = 0
            if st.level != target:
                await self._write_toy_locked(client, PROP_LEVEL, target)
                st.level = target
            st.running = True

    async def writer_loop(self):
        st = self.state
        last_err_print = 0.0
        while True:
            await self._pending.wait()
            self._pending.clear()
            gen = self._pulse_gen
            try:
                await self.apply_speed(st.desired())
                last_err_print = 0.0
                # Arm the single-pulse timeout only after the MODE/LEVEL
                # frames were applied. A newer edge (different gen) arms its
                # own deadline; a failed write is replayed after reconnect.
                if (st.lin_state == 'pulsing' and gen == self._pulse_gen
                        and st.linear_speed > 0):
                    st.pulse_until = time.monotonic() + EDGE_PULSE_S
            except Exception as exc:
                now = time.monotonic()
                if now - last_err_print > 5.0:
                    last_err_print = now
                    print(f'[writer] apply failed: {exc!r}', flush=True)

    async def processor_loop(self):
        """Evaluate the linear window and the hold state each tick."""
        st = self.state
        while True:
            await asyncio.sleep(TICK_S)
            now = time.monotonic()
            while st.samples and now - st.samples[0][0] > WINDOW_S:
                st.samples.popleft()
            while st.reversals and now - st.reversals[0] > WINDOW_S:
                st.reversals.popleft()
            check_linear_pause(st, now)
            if st.lin_state == 'pulsing':
                if st.pulse_until != float('inf') and now >= st.pulse_until:
                    print(f'[edge] pulse complete at pos={st.prev_pos:.3f} -> stop', flush=True)
                    st.linear_speed = 0
                    st.pulse_until = 0.0
                    st.lin_state = 'holding'
                    st.hold_since = now
                    self._pending.set()
                continue
            if st.lin_state == 'holding':
                elapsed = now - st.hold_since if st.hold_since > 0 else 0.0
                if elapsed >= HOLD_GRACE and st.linear_speed > 0:
                    print(f'[linear] hold {elapsed:.2f}s at pos={st.prev_pos:.3f} -> stop', flush=True)
                    st.linear_speed = 0
                    st.freq_ema = 0.0
                    st.samples.clear()
                    st.reversals.clear()
                    self._pending.set()
                continue
            if st.lin_state != 'moving':
                if st.linear_speed != 0:
                    st.linear_speed = 0
                    self._pending.set()
                continue
            freq, amp = analyze_window(st.samples, st.reversals, now)
            if freq > 0:
                st.freq_ema = 0.5 * freq + 0.5 * st.freq_ema
            else:
                st.freq_ema = 0.0
            if AUTO_MODE:
                band = rhythm_mode(st.pauses, now)
                if band == 0 and freq > 0:
                    band = mode_from_amplitude(amp)
                if band and band != st.pending_mode:
                    self._mode_stable += 1
                    if self._mode_stable >= 3 and now - self._mode_changed_at >= MODE_DWELL:
                        st.pending_mode = band
                        self._mode_stable = 0
                        self._mode_changed_at = now
                        print(f'[mode] -> {band} (rhythm={rhythm_mode(st.pauses, now)} amp={amp:.2f} freq={freq:.2f}Hz)', flush=True)
                        self._pending.set()
                else:
                    self._mode_stable = 0
            speed = level_from_freq(st.freq_ema) * 100 // 15
            if speed != st.linear_speed:
                print(f'[piston] state={st.lin_state} freq={st.freq_ema:.2f}Hz amp={amp:.2f} -> speed={speed}', flush=True)
                st.linear_speed = speed
                self._pending.set()

    async def idle_watchdog(self):
        st = self.state
        while True:
            await asyncio.sleep(0.25)
            if IDLE_TIMEOUT <= 0:
                continue
            src = st.latest_source()
            if src is None:
                continue
            t = max(st.last_linear_time, st.last_osc_time, st.last_vibrate_time)
            idle_for = time.monotonic() - t
            idle_limit = IDLE_TIMEOUT
            if src == 'linear':
                # a long commanded move keeps the toy alive for its duration
                idle_limit = max(IDLE_TIMEOUT, st.last_linear_dur_s + 0.5)
            if idle_for < idle_limit:
                continue
            if src == 'linear' and (st.linear_speed > 0 or st.lin_state == 'moving'):
                print(f'[idle] no linear commands for {idle_for:.1f}s -> stop', flush=True)
                st.reset_linear_to_idle()
                self._pending.set()
            elif src == 'osc' and st.osc_speed > 0:
                print(f'[idle] no oscillate commands for {idle_for:.1f}s -> stop', flush=True)
                st.osc_speed = 0
                self._pending.set()
            elif src == 'vibrate' and st.vibrate_speed > 0:
                print(f'[idle] no vibrate commands for {idle_for:.1f}s -> stop', flush=True)
                st.vibrate_speed = 0
                self._pending.set()

    def _on_toy_disconnected(self, client):
        """bleak runs this on the event loop when the GATT link drops."""
        print(f'[toy] disconnected: {client.address}', flush=True)
        self._ble_lost.set()

    async def _init_toy_session(self, client):
        def handle_notify(_char, data):
            print(f'[notify] {data.hex(" ")}', flush=True)

        try:
            await client.start_notify(NOTIFY_UUID, handle_notify)
        except Exception as exc:
            print(f'[toy] notify subscribe failed: {exc!r}', flush=True)
        self._ble_lost.clear()
        st = self.state
        # Send the initialization STOP before publishing the new client, all
        # while holding the write lock. The writer waits for us, then replays
        # the latest cached speed against the freshly reset state.
        async with self._gatt_lock:
            await self._write_toy_locked(client, PROP_RUN, STOP_VALUE)
            self.client = client
            st.running = False
            st.level = 0
        # a speed cached while the link was down is replayed by the writer
        self._pending.set()

    async def _connect_toy(self):
        """One connection attempt: direct address first, then a scan."""
        address = ADDRESS if ADDRESS and ':' in ADDRESS else None
        if address:
            print(f'[toy] connecting {address}...', flush=True)
            try:
                client = BleakClient(address, disconnected_callback=self._on_toy_disconnected)
                await client.connect()
                if not client.is_connected:
                    raise RuntimeError('connect returned but client is not connected')
                await self._init_toy_session(client)
                return client
            except Exception as exc:
                print(f'[toy] direct connect failed: {exc!r}', flush=True)
        print('[toy] scanning for device...', flush=True)
        devices = await BleakScanner.discover(timeout=8.0)
        target = None
        for d in devices:
            name = d.name or ''
            for hint in NAME_HINTS:
                if hint.upper() in name.upper():
                    target = d
                    break
            if target:
                break
        if target is None:
            raise RuntimeError('TF-BHPRO not found in scan')
        print(f'[toy] found {target.name} {target.address}', flush=True)
        client = BleakClient(target.address, disconnected_callback=self._on_toy_disconnected)
        await client.connect()
        if not client.is_connected:
            raise RuntimeError('connect returned but client is not connected')
        await self._init_toy_session(client)
        return client

    async def run_toy(self):
        """Keep the BLE link alive: reconnect forever with a capped backoff.

        Direct-connect failures, scan misses and mid-session link losses are
        all retried here instead of terminating the bridge. Intiface keeps
        its websocket connection; the next command after a reconnect is
        replayed by the writer.
        """
        delay = 1.0
        while not self._stopping:
            self._ble_lost.clear()
            try:
                client = await self._connect_toy()
            except Exception as exc:
                print(f'[toy] connect failed: {exc!r}; retrying in {delay:.0f}s', flush=True)
                await asyncio.sleep(delay)
                delay = min(delay * 2.0, 10.0)
                continue
            delay = 1.0
            print('[toy] connected', flush=True)
            while not self._stopping and not self._ble_lost.is_set() and client.is_connected:
                await asyncio.sleep(0.5)
            if self._stopping:
                break
            print('[toy] link lost; reconnecting...', flush=True)
            self.client = None
            st = self.state
            st.running = False
            st.level = 0
            try:
                await client.disconnect()
            except Exception:
                pass
            await asyncio.sleep(1.0)

    async def run_ws(self):
        print(f'[ws] connecting {WS_URL}', flush=True)
        async with websockets.connect(WS_URL) as ws:
            self.ws = ws
            init = json.dumps({
                'identifier': IDENTIFIER,
                'address': IDENTIFIER,
                'version': 1,
            })
            await ws.send(init)
            print(f'[ws] init sent: {init}', flush=True)
            async for message in ws:
                if isinstance(message, bytes):
                    self.handle_binary(message)
                elif isinstance(message, str):
                    self.handle_text(message)

    def handle_binary(self, data: bytes):
        if data == b'ping':
            asyncio.ensure_future(self._send(b'pong'))
            return
        try:
            text = data.decode('ascii')
        except UnicodeDecodeError:
            print(f'[ws] binary {data.hex(" ")}', flush=True)
            return
        self.process_commands(text)

    def handle_text(self, message: str):
        if message == 'ping':
            asyncio.ensure_future(self._send(b'pong'))
            return
        self.process_commands(message)

    async def _send(self, data: bytes):
        try:
            await self.ws.send(data)
        except Exception as exc:
            print(f'[ws] send failed: {exc!r}', flush=True)

    def process_commands(self, text: str):
        st = self.state
        now = time.monotonic()
        for token in text.splitlines():
            token = token.strip()
            if not token:
                continue
            info = decode_frame(token)
            if info is None:
                continue
            kind = info[0]
            if kind == 'linear':
                _, pos, dur = info
                triggered = st.on_linear_stream(now, pos, dur)
                if triggered:
                    self._pulse_gen += 1
                    print(
                        f'[edge] slow Linear move ({dur} ms) at pos={st.prev_pos:.3f} '
                        f'-> Mode 1 level={level_from_speed(st.linear_speed)} pulse',
                        flush=True,
                    )
                # Every Linear frame must wake the writer. The first one can
                # switch latest_source from osc to linear, making desired()
                # drop to zero immediately; without this event the previous
                # output would keep running (especially for a hold command).
                self._pending.set()
            elif kind == 'osc':
                speed = info[1]
                print(f'[cmd] ossm set:speed={speed}', flush=True)
                st.osc_speed = speed
                st.last_osc_time = now
                self._pending.set()

    async def run(self):
        self._writer_task = asyncio.create_task(self.writer_loop())
        self._proc_task = asyncio.create_task(self.processor_loop())
        self._idle_task = asyncio.create_task(self.idle_watchdog())
        # BLE runs as a supervisor: it retries forever and never blocks the
        # Intiface websocket side (the device stays listed while the toy is off).
        self._toy_task = asyncio.create_task(self.run_toy())
        while not self._stopping:
            started = time.monotonic()
            try:
                await self.run_ws()
                lasted = time.monotonic() - started
                wait = 2 if lasted > 5 else 8  # back off when closed immediately
                print(f'[ws] connection closed after {lasted:.1f}s; reconnecting in {wait}s', flush=True)
                await asyncio.sleep(wait)
            except Exception as exc:
                print(f'[ws] error: {exc!r}; reconnecting in 3s', flush=True)
                await asyncio.sleep(3)

    async def stop(self):
        self._stopping = True
        try:
            await self.client.disconnect()
        except Exception:
            pass


async def main():
    print(f'[config] {CONFIG_PATH} -> address={ADDRESS or "(scan by name)"}', flush=True)
    bridge = Bridge()
    await bridge.run()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
