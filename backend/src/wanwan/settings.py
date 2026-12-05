import os
from pathlib import Path


def get_station_snapshot_path() -> Path:
    configured_path = os.environ.get("WANWAN_STATION_SNAPSHOT")
    if not configured_path:
        raise RuntimeError("WANWAN_STATION_SNAPSHOT is required")
    return Path(configured_path)
