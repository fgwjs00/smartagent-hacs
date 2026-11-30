"""Season helpers used by the Home Assistant integration."""
from __future__ import annotations

from datetime import datetime


def ha_season_for_datetime(value: datetime) -> str:
    try:
        from core.season import season_for_datetime as _season_for_datetime  # type: ignore[import-not-found]

        season = str(_season_for_datetime(value) or "").strip()
        if season:
            return season
    except Exception:
        pass

    month = int(getattr(value, "month", 0) or 0)
    if month in (3, 4, 5):
        return "spring"
    if month in (6, 7, 8):
        return "summer"
    if month in (9, 10, 11):
        return "autumn"
    if month in (12, 1, 2):
        return "winter"
    return ""
