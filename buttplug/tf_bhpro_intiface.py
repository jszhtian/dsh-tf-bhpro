"""Intiface Device WebSocket protocol adapter for the OSSM carrier.

This module knows the websocket endpoint, the Device Websocket Server init
packet, ping/pong and OSSM ASCII command decoding. It has no BLE imports and
does not decide how a command drives the toy; decoded frames are decoded by
the bridge orchestrator via the on_commands callback.
"""
import asyncio
import json
import re

import websockets

from tf_bhpro_settings import SETTINGS

OSSM_SPEED_RE = re.compile(r'set:speed:([0-9]+)')
OSSM_STREAM_RE = re.compile(r'stream:([0-9]+):([0-9]+)')


def decode_frame(text: str):
    """Return ('osc', speed 0..100) | ('linear', pos 0..100, dur_ms) | None."""
    m = OSSM_SPEED_RE.match(text)
    if m:
        return ('osc', min(int(m.group(1)), 100))
    m = OSSM_STREAM_RE.match(text)
    if m:
        return ('linear', min(int(m.group(1)), 100), max(int(m.group(2)), 50))
    return None


class IntifaceDeviceLink:
    """One Device Websocket Server client with ping and OSSM decoding."""

    def __init__(self, settings=None, *, on_commands=None):
        self.settings = SETTINGS if settings is None else settings
        self.on_commands = on_commands
        self.ws = None

    async def run_ws(self):
        url = self.settings.WS_URL
        print(f'[ws] connecting {url}', flush=True)
        async with websockets.connect(url) as ws:
            self.ws = ws
            identifier = self.settings.IDENTIFIER
            init = json.dumps({
                'identifier': identifier,
                'address': identifier,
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
        self._commands(text)

    def handle_text(self, message: str):
        if message == 'ping':
            asyncio.ensure_future(self._send(b'pong'))
            return
        self._commands(message)

    def _commands(self, text: str):
        if self.on_commands is not None:
            self.on_commands(text)

    async def _send(self, data: bytes):
        try:
            await self.ws.send(data)
        except Exception as exc:
            print(f'[ws] send failed: {exc!r}', flush=True)
