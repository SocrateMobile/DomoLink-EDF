"""Retroactive Energy Dashboard statistics importer for DomoLink EDF."""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from .const import DOMAIN
from .edf_api import safe_float

_LOGGER = logging.getLogger(__name__)

try:
    from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
    from homeassistant.components.recorder.statistics import async_add_external_statistics
    from homeassistant.core import HomeAssistant

    HAS_HA_RECORDER = True
except ImportError:
    HAS_HA_RECORDER = False
    StatisticData = None  # type: ignore[assignment,misc]
    StatisticMetaData = None  # type: ignore[assignment,misc]
    async_add_external_statistics = None  # type: ignore[assignment]
    HomeAssistant = Any  # type: ignore[assignment,misc]


def parse_edf_datetime_utc(raw_date: Any) -> datetime | None:
    """Parse EDF / Edelia date strings and align strictly to top-of-hour UTC for HA recorder."""
    if not raw_date:
        return None
    s = str(raw_date).strip()

    dt: datetime | None = None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        for fmt in (
            "%d/%m/%Y %H:%M:%S",
            "%d/%m/%Y %H:%M",
            "%d/%m/%Y",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
            "%m/%Y",
            "%Y-%m",
        ):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue

    if dt is None:
        return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)

    return dt.replace(minute=0, second=0, microsecond=0)


def build_cumulative_series(
    records: list[dict[str, Any]],
    value_key: str,
    date_keys: tuple[str, ...] = ("day", "date", "dateDebut", "datetime", "month"),
    initial_sum: float = 0.0,
) -> list[dict[str, Any]]:
    """Convert EDF/Edelia period records into deduplicated monotonic cumulative points."""
    dated_values: dict[datetime, float] = {}

    for rec in records:
        if not isinstance(rec, dict):
            continue
        raw_val = safe_float(rec.get(value_key))
        if raw_val is None or raw_val < 0:
            continue

        dt_utc = None
        for dk in date_keys:
            dt_utc = parse_edf_datetime_utc(rec.get(dk))
            if dt_utc is not None:
                break
        if dt_utc is None:
            continue

        dated_values[dt_utc] = raw_val

    running_sum = float(initial_sum)
    series: list[dict[str, Any]] = []
    for dt_utc in sorted(dated_values):
        val = dated_values[dt_utc]
        running_sum += val
        series.append({"start": dt_utc, "state": val, "sum": round(running_sum, 4)})
    return series


async def _async_get_prior_sum(
    hass: HomeAssistant,
    statistic_id: str,
    first_start: datetime,
) -> float:
    """Query HA recorder for the latest cumulative sum strictly before first_start."""
    if not HAS_HA_RECORDER:
        return 0.0
    try:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period

        rec_inst = get_instance(hass)
        prior = await rec_inst.async_add_executor_job(
            statistics_during_period,
            hass,
            datetime(2000, 1, 1, tzinfo=timezone.utc),
            first_start,
            {statistic_id},
            "hour",
            None,
            {"sum"},
        )
        rows = prior.get(statistic_id) or []
        for row in reversed(rows):
            if row.get("sum") is not None:
                return float(row["sum"])
    except Exception as err:
        _LOGGER.debug("Prior sum lookup skipped for %s: %s", statistic_id, err)
    return 0.0


async def _async_import_single_stat(
    hass: HomeAssistant,
    statistic_id: str,
    name: str,
    unit: str,
    records: list[dict[str, Any]],
    value_key: str,
) -> int:
    """Import one external statistic series into Home Assistant recorder."""
    if not HAS_HA_RECORDER:
        _LOGGER.warning("Home Assistant recorder unavailable; skipping statistics import.")
        return 0

    probe = build_cumulative_series(records, value_key=value_key)
    if not probe:
        return 0

    prior_sum = await _async_get_prior_sum(hass, statistic_id, probe[0]["start"])
    points = build_cumulative_series(records, value_key=value_key, initial_sum=prior_sum)

    metadata_kwargs: dict[str, Any] = {
        "has_mean": False,
        "has_sum": True,
        "name": name,
        "source": DOMAIN,
        "statistic_id": statistic_id,
        "unit_of_measurement": unit,
    }
    try:
        metadata = StatisticMetaData(mean_type=None, unit_class=None, **metadata_kwargs)
    except TypeError:
        metadata = StatisticMetaData(**metadata_kwargs)

    stat_data = [
        StatisticData(start=p["start"], state=p["state"], sum=p["sum"])
        for p in points
    ]
    async_add_external_statistics(hass, metadata, stat_data)
    _LOGGER.info("Imported %d EDF statistics points for %s", len(stat_data), statistic_id)
    return len(stat_data)


async def async_import_edf_statistics(
    hass: HomeAssistant,
    compte_contrat: str,
    elec_daily: list[dict[str, Any]] | None = None,
    gaz_daily: list[dict[str, Any]] | None = None,
    elec_hourly: list[dict[str, Any]] | None = None,
) -> int:
    """Import EDF electricity and gas historical consumption & cost into HA Energy Dashboard."""
    total_points = 0
    cc = str(compte_contrat).strip()

    if elec_daily:
        total_points += await _async_import_single_stat(
            hass,
            f"{DOMAIN}:{cc}_elec_consumption",
            f"EDF Électricité ({cc})",
            "kWh",
            elec_daily,
            value_key="kwh",
        )
        total_points += await _async_import_single_stat(
            hass,
            f"{DOMAIN}:{cc}_elec_cost",
            f"EDF Coût Électricité ({cc})",
            "EUR",
            elec_daily,
            value_key="euro",
        )

    if elec_hourly:
        total_points += await _async_import_single_stat(
            hass,
            f"{DOMAIN}:{cc}_elec_hourly",
            f"EDF Courbe de Charge Électricité ({cc})",
            "kWh",
            elec_hourly,
            value_key="kwh",
        )

    if gaz_daily:
        total_points += await _async_import_single_stat(
            hass,
            f"{DOMAIN}:{cc}_gaz_consumption_m3",
            f"EDF Gaz Volume ({cc})",
            "m³",
            gaz_daily,
            value_key="m3",
        )
        total_points += await _async_import_single_stat(
            hass,
            f"{DOMAIN}:{cc}_gaz_consumption_kwh",
            f"EDF Gaz Énergie ({cc})",
            "kWh",
            gaz_daily,
            value_key="kwh",
        )
        total_points += await _async_import_single_stat(
            hass,
            f"{DOMAIN}:{cc}_gaz_cost",
            f"EDF Coût Gaz ({cc})",
            "EUR",
            gaz_daily,
            value_key="euro",
        )

    return total_points
