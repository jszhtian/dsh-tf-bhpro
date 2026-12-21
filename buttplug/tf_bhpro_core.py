"""Pure TF-BHPRO Linear/oscillate synthesis core (no BLE, no WebSockets).

SharedState and the helper functions are deterministic for a given clock and
settings. SharedState retains the cached output fields (running/mode/level)
for compatibility with the v3 bridge API; the HAL updates them under its
write lock, while this module never performs I/O.
"""
from dataclasses import dataclass, field
from collections import deque

from tf_bhpro_settings import SETTINGS

POS_MAX = 100.0  # OSSM hw_position_with_duration range 0..100
RHYTHM_TARGETS = ((2, 3.0), (3, 7.0), (4, 10.0))


def analyze_window(samples, reversals, now, window_s=None, amp_min=None, vel_fresh_s=None):
    """samples: iterable of (t, p0, p1, dur_s, dir), normalized positions.
    reversals: iterable of times a direction reversal was seen.
    Return (freq_hz, amplitude 0..1)."""
    window_s = SETTINGS.WINDOW_S if window_s is None else window_s
    amp_min = SETTINGS.AMP_MIN if amp_min is None else amp_min
    vel_fresh_s = SETTINGS.VEL_FRESH_S if vel_fresh_s is None else vel_fresh_s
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


def rhythm_mode(pauses, now: float) -> int:
    """Infer mode 2..4 from completed Linear pauses [(t, cycles, pause_s)]."""
    cfg = SETTINGS
    rec = [p for p in pauses if now - p[0] <= 30.0]
    if not rec or now - rec[-1][0] > cfg.RHYTHM_STALE:
        return 0  # rhythm memory fades when pauses stop coming
    if len(rec) < cfg.MODE_VOTES:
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
    if n >= cfg.MODE_VOTES and n * 2 >= len(recent):
        return mode
    return 0


def check_linear_pause(st: 'SharedState', now: float):
    """Detect a silence pause: last Linear command finished and nothing new arrived."""
    if not st.in_pause and st.lin_state == 'moving':
        quiet = now - (st.last_linear_time + st.last_linear_dur_s)
        if quiet >= SETTINGS.PAUSE_MIN:
            st.in_pause = True
            st.pause_start = st.last_linear_time + st.last_linear_dur_s


def level_from_freq(freq_hz: float) -> int:
    """LEVEL 1 ~ FREQ_MIN Hz, LEVEL 15 ~ FREQ_MAX Hz."""
    if freq_hz <= 0:
        return 0
    freq_min = SETTINGS.FREQ_MIN
    freq_max = SETTINGS.FREQ_MAX
    span = freq_max - freq_min
    if span <= 0:
        return 15 if freq_hz >= freq_max else 1
    lvl = 1 + int(round((min(freq_hz, freq_max) - freq_min) / span * 14))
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
    # linear state machine: idle | moving | holding | pulsing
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
        if SETTINGS.AUTO_MODE and 1 <= self.pending_mode <= 4:
            return self.pending_mode
        return max(1, min(4, SETTINGS.MODE_FIXED))

    def record_pause(self, now: float, dur: float):
        """Remember a completed pause and the stroke cycles that preceded it."""
        cfg = SETTINGS
        if self.turn_count >= 2 and cfg.PAUSE_MIN <= dur <= cfg.PAUSE_MAX:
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
        cfg = SETTINGS
        p = max(0.0, min(1.0, pos / POS_MAX))
        self.last_linear_time = now
        dur_s = max(dur_ms, 50) / 1000.0
        self.last_linear_dur_s = dur_s
        if self.prev_pos is None:
            if cfg.EDGE_MIN_DUR_S > 0 and dur_s + 1e-9 >= cfg.EDGE_MIN_DUR_S and p > cfg.DEADBAND:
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
        if abs(dp) <= cfg.DEADBAND:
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
        if cfg.EDGE_MIN_DUR_S > 0 and dur_s + 1e-9 >= cfg.EDGE_MIN_DUR_S:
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
