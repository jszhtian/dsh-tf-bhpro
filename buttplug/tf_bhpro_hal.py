"""TF-BHPRO hardware abstraction layer (HAL).

Only this module talks to BLE.  It owns the GATT write lock, frame sequence
number, reconnect supervisor, notification subscription and the device's
write-order quirks (writing MODE resets LEVEL, STOP is RUN=2).  It knows
nothing about Buttplug/Intiface, WebSockets, OSSM or Linear synthesis.

Public surface used by the orchestrator and tests:
  TFBHPROHardware.apply_output(mode, level) -> serialized MODE/LEVEL or STOP
  TFBHPROHardware.write_toy(prop, value)    -> one raw protocol frame
  TFBHPROHardware.run_toy()                 -> keep the BLE link alive
  frame(sn, prop, value)                     -> native 7-byte frame
"""
import asyncio
from dataclasses import dataclass

from bleak import BleakClient, BleakError, BleakScanner

from tf_bhpro_settings import SETTINGS

SERVICE_UUID = '0000ffac-0000-1000-8000-00805f9b34fb'
WRITE_UUID = '0000ffb7-0000-1000-8000-00805f9b34fb'
NOTIFY_UUID = '0000ffb8-0000-1000-8000-00805f9b34fb'
PROP_RUN = 0x1D
PROP_MODE = 0x1E
PROP_LEVEL = 0x1F
STOP_VALUE = 2

NAME_HINTS = ('TF-BHPRO', 'TFBHPRO', 'BHPRO', 'TF-BH', '春风', 'CHUNFENG')


def frame(sn: int, prop: int, value: int) -> bytes:
    chk = (-(prop + value)) & 0xFF
    return bytes([sn, 0x02, 0x00, 0x03, prop, value, chk])


@dataclass
class _OutputCache:
    """Fallback for standalone HAL use; the bridge passes its SharedState."""
    running: bool = False
    mode: int = 0
    level: int = 0


class TFBHPROHardware:
    """Native TF-BHPRO BLE transport and connection lifecycle."""

    def __init__(self, settings=None, state=None, *, on_ready=None):
        self.settings = SETTINGS if settings is None else settings
        # running/mode/level are the last successfully applied output state.
        # SharedState carries these fields for API compatibility with v3.
        self.state = state if state is not None else _OutputCache()
        self.client = None
        self.seq = 0
        # Serializes every GATT write (including the startup STOP). The
        # post-write gap is kept inside the lock so two tasks can never
        # interleave frames or run back-to-back writes without FRAME_GAP.
        self._gatt_lock = asyncio.Lock()
        self._ble_lost = asyncio.Event()
        self._stopping = False
        self._on_ready = on_ready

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
        await asyncio.sleep(self.settings.FRAME_GAP)

    async def write_toy(self, prop: int, value: int):
        """Compatibility raw-frame write; prefer apply_output()."""
        async with self._gatt_lock:
            await self._write_toy_locked(self.client, prop, value)

    async def apply_output(self, mode: int, level: int):
        """Apply an already-mapped mode/level as one atomic hardware action.

        level <= 0 writes RUN=2 (only if the device is running). Positive
        level writes MODE when stopped or when the mode changes; writing
        MODE resets the toy's LEVEL to 3, so LEVEL is forced afterwards.
        The lock spans the whole sequence and its trailing frame gap.
        """
        mode = max(1, min(4, int(mode)))
        level = max(0, min(15, int(level)))
        async with self._gatt_lock:
            st = self.state
            client = self.client
            if level <= 0:
                if st.running:
                    await self._write_toy_locked(client, PROP_RUN, STOP_VALUE)
                    st.running = False
                    st.level = 0
                return
            if not st.running or st.mode != mode:
                await self._write_toy_locked(client, PROP_MODE, mode)
                st.mode = mode
                # writing MODE makes the toy reset its LEVEL to 3: force a LEVEL write
                st.level = 0
            if st.level != level:
                await self._write_toy_locked(client, PROP_LEVEL, level)
                st.level = level
            st.running = True

    def _handle_notify(self, _char, data):
        print(f'[notify] {data.hex(" ")}', flush=True)

    def _on_toy_disconnected(self, client):
        """bleak runs this on the event loop when the GATT link drops."""
        print(f'[toy] disconnected: {client.address}', flush=True)
        self._ble_lost.set()

    async def _init_toy_session(self, client):
        try:
            await client.start_notify(NOTIFY_UUID, self._handle_notify)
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
        if self._on_ready is not None:
            self._on_ready()

    async def _connect_toy(self):
        """One connection attempt: direct address first, then a scan."""
        address = self.settings.ADDRESS if self.settings.ADDRESS and ':' in self.settings.ADDRESS else None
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

    async def stop(self):
        self._stopping = True
        try:
            await self.client.disconnect()
        except Exception:
            pass
