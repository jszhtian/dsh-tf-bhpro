"""TF-BHPRO bridge orchestrator: connects Intiface commands to Linear core and HAL.

Bridge owns timing tasks (writer/processor/idle watchdog), mode state and
the latest-wins scheduling policy. It performs no direct BLE access and no
WebSocket I/O: those live in tf_bhpro_hal and tf_bhpro_intiface.
"""
import asyncio
import time

from tf_bhpro_settings import SETTINGS
from tf_bhpro_core import (
    SharedState, analyze_window, check_linear_pause, level_from_freq,
    level_from_speed, mode_from_amplitude, rhythm_mode,
)
from tf_bhpro_hal import TFBHPROHardware
from tf_bhpro_intiface import IntifaceDeviceLink, decode_frame


class Bridge:
    def __init__(self):
        self.state = SharedState()
        self._pending = asyncio.Event()
        self.hardware = TFBHPROHardware(SETTINGS, self.state, on_ready=self._pending.set)
        self.iface = IntifaceDeviceLink(SETTINGS, on_commands=self.process_commands)
        self._mode_stable = 0
        self._mode_changed_at = 0.0
        self._pulse_gen = 0
        self._writer_task = None
        self._proc_task = None
        self._idle_task = None
        self._toy_task = None

    # ---- compatibility attributes (the v3 API exposed these on Bridge) ----
    @property
    def client(self):
        return self.hardware.client

    @client.setter
    def client(self, value):
        self.hardware.client = value

    @property
    def ws(self):
        return self.iface.ws

    @ws.setter
    def ws(self, value):
        self.iface.ws = value

    @property
    def seq(self):
        return self.hardware.seq

    @seq.setter
    def seq(self, value):
        self.hardware.seq = value

    @property
    def _gatt_lock(self):
        return self.hardware._gatt_lock

    @property
    def _ble_lost(self):
        return self.hardware._ble_lost

    @property
    def _stopping(self):
        return self.hardware._stopping

    @_stopping.setter
    def _stopping(self, value):
        self.hardware._stopping = value

    def next_seq(self) -> int:
        return self.hardware.next_seq()

    async def _write_toy_locked(self, client, prop: int, value: int):
        return await self.hardware._write_toy_locked(client, prop, value)

    async def write_toy(self, prop: int, value: int):
        return await self.hardware.write_toy(prop, value)

    async def apply_speed(self, speed: int):
        """Map speed 0..100 + current target mode to HAL's atomic output op."""
        st = self.state
        mode = st.target_mode()
        level = level_from_speed(speed) if speed > 0 else 0
        await self.hardware.apply_output(mode, level)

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
                    st.pulse_until = time.monotonic() + SETTINGS.EDGE_PULSE_S
            except Exception as exc:
                now = time.monotonic()
                if now - last_err_print > 5.0:
                    last_err_print = now
                    print(f'[writer] apply failed: {exc!r}', flush=True)

    async def processor_loop(self):
        """Evaluate the linear window and the hold state each tick."""
        st = self.state
        cfg = SETTINGS
        while True:
            await asyncio.sleep(cfg.TICK_S)
            now = time.monotonic()
            window_s = cfg.WINDOW_S
            while st.samples and now - st.samples[0][0] > window_s:
                st.samples.popleft()
            while st.reversals and now - st.reversals[0] > window_s:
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
                if elapsed >= cfg.HOLD_GRACE and st.linear_speed > 0:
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
            if cfg.AUTO_MODE:
                band = rhythm_mode(st.pauses, now)
                if band == 0 and freq > 0:
                    band = mode_from_amplitude(amp)
                if band and band != st.pending_mode:
                    self._mode_stable += 1
                    if self._mode_stable >= 3 and now - self._mode_changed_at >= cfg.MODE_DWELL:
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
        cfg = SETTINGS
        while True:
            await asyncio.sleep(0.25)
            if cfg.IDLE_TIMEOUT <= 0:
                continue
            src = st.latest_source()
            if src is None:
                continue
            t = max(st.last_linear_time, st.last_osc_time, st.last_vibrate_time)
            idle_for = time.monotonic() - t
            idle_limit = cfg.IDLE_TIMEOUT
            if src == 'linear':
                # a long commanded move keeps the toy alive for its duration
                idle_limit = max(cfg.IDLE_TIMEOUT, st.last_linear_dur_s + 0.5)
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

    # ---- HAL / Intiface compatibility wrappers ----
    def _on_toy_disconnected(self, client):
        return self.hardware._on_toy_disconnected(client)

    async def _init_toy_session(self, client):
        return await self.hardware._init_toy_session(client)

    async def _connect_toy(self):
        return await self.hardware._connect_toy()

    async def run_toy(self):
        return await self.hardware.run_toy()

    async def run_ws(self):
        return await self.iface.run_ws()

    def handle_binary(self, data: bytes):
        return self.iface.handle_binary(data)

    def handle_text(self, message: str):
        return self.iface.handle_text(message)

    async def _send(self, data: bytes):
        return await self.iface._send(data)

    def process_commands(self, text: str):
        st = self.state
        cfg = SETTINGS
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
        self._toy_task = asyncio.create_task(self.hardware.run_toy())
        while not self._stopping:
            started = time.monotonic()
            try:
                await self.iface.run_ws()
                lasted = time.monotonic() - started
                wait = 2 if lasted > 5 else 8  # back off when closed immediately
                print(f'[ws] connection closed after {lasted:.1f}s; reconnecting in {wait}s', flush=True)
                await asyncio.sleep(wait)
            except Exception as exc:
                print(f'[ws] error: {exc!r}; reconnecting in 3s', flush=True)
                await asyncio.sleep(3)

    async def stop(self):
        await self.hardware.stop()
