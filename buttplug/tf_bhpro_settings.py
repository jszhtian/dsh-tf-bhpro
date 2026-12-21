"""Runtime settings for the TF-BHPRO bridge (single source of truth).

Environment is read once when this module is imported.  The mutable Settings
instance is shared by all layers, so diagnostics/tests can tune one value
without rebuilding objects.  No BLE or WebSocket imports belong here.
"""
import json
import os
from dataclasses import dataclass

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


@dataclass
class Settings:
    # connection / identity
    WS_URL: str = 'ws://127.0.0.1:54817'
    IDENTIFIER: str = 'TF-BHPRO'
    ADDRESS: str = ''
    # linear synthesis
    MODE_FIXED: int = 1
    AUTO_MODE: bool = True
    FREQ_MIN: float = 1.0
    FREQ_MAX: float = 2.5
    WINDOW_S: float = 3.0
    TICK_S: float = 0.15
    AMP_MIN: float = 0.15
    DEADBAND: float = 0.005
    HOLD_GRACE: float = 0.5
    VEL_FRESH_S: float = 1.2
    # BLE pacing
    FRAME_GAP: float = 0.35
    # idle / rhythm / mode policy
    IDLE_TIMEOUT: float = 1.5
    PAUSE_MIN: float = 0.35
    PAUSE_MAX: float = 3.0
    MODE_DWELL: float = 2.0
    MODE_VOTES: int = 2
    RHYTHM_STALE: float = 12.0
    # slow Linear edges
    EDGE_MIN_DUR_S: float = 3.0
    EDGE_PULSE_S: float = 0.45


def load_settings() -> Settings:
    """Build the mutable settings object from environment and local JSON."""
    window_s = min(4.0, max(2.0, float(os.environ.get('TF_BHPRO_WINDOW', '3.0'))))
    return Settings(
        WS_URL=os.environ.get('TF_BHPRO_WS_URL', 'ws://127.0.0.1:54817'),
        IDENTIFIER=os.environ.get('TF_BHPRO_IDENTIFIER', 'TF-BHPRO'),
        # Address is never hard-coded: env override > bridge-config.json > scan by name.
        ADDRESS=(os.environ.get('TF_BHPRO_ADDRESS') or str(CONFIG.get('address') or '')).strip(),
        MODE_FIXED=int(os.environ.get('TF_BHPRO_MODE', '1')),
        AUTO_MODE=os.environ.get('TF_BHPRO_AUTO_MODE', '1') == '1',
        FREQ_MIN=float(os.environ.get('TF_BHPRO_FREQ_MIN', '1.0')),
        FREQ_MAX=float(os.environ.get('TF_BHPRO_FREQ_MAX', '2.5')),
        WINDOW_S=window_s,
        TICK_S=float(os.environ.get('TF_BHPRO_TICK', '0.15')),
        AMP_MIN=float(os.environ.get('TF_BHPRO_AMP_MIN', '0.15')),
        DEADBAND=float(os.environ.get('TF_BHPRO_DEADBAND', '0.005')),
        HOLD_GRACE=float(os.environ.get('TF_BHPRO_HOLD_GRACE', '0.5')),
        VEL_FRESH_S=float(os.environ.get('TF_BHPRO_VEL_FRESH', '1.2')),
        FRAME_GAP=float(os.environ.get('TF_BHPRO_FRAME_GAP', '0.35')),
        IDLE_TIMEOUT=float(os.environ.get('TF_BHPRO_IDLE_TIMEOUT', '1.5')),
        PAUSE_MIN=float(os.environ.get('TF_BHPRO_PAUSE_MIN', '0.35')),
        PAUSE_MAX=float(os.environ.get('TF_BHPRO_PAUSE_MAX', '3.0')),
        MODE_DWELL=float(os.environ.get('TF_BHPRO_MODE_DWELL', '2.0')),
        MODE_VOTES=int(os.environ.get('TF_BHPRO_MODE_VOTES', '2')),
        RHYTHM_STALE=float(os.environ.get('TF_BHPRO_RHYTHM_STALE', '12.0')),
        EDGE_MIN_DUR_S=max(0.0, float(os.environ.get('TF_BHPRO_EDGE_MIN_DUR', str(window_s)))),
        EDGE_PULSE_S=max(0.0, float(os.environ.get('TF_BHPRO_EDGE_PULSE', '0.45'))),
    )


SETTINGS = load_settings()
