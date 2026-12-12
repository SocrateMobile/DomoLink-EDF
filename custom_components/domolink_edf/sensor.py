"""Sensor platform for DomoLink EDF Électricité & Gaz."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CURRENCY_EURO,
    PERCENTAGE,
    UnitOfEnergy,
    UnitOfTemperature,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import EdfDataUpdateCoordinator
from .edf_api import safe_float

_LOGGER = logging.getLogger(__name__)


def _parse_date_only(raw_dt: Any) -> date | None:
    """Parse ISO or French date string to datetime.date."""
    if not raw_dt:
        return None
    s = str(raw_dt).strip()
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _latest_record(records: list[dict[str, Any]], key: str) -> float | None:
    """Return the latest non-null numeric value for `key` from daily records."""
    for rec in reversed(records or []):
        if isinstance(rec, dict) and rec.get(key) is not None:
            val = safe_float(rec.get(key))
            if val is not None:
                return val
    return None


def _sum_current_month(records: list[dict[str, Any]], key: str) -> float | None:
    """Sum values in `records` belonging to the latest/current month."""
    if not records:
        return None
    prefix = datetime.now().strftime("%Y-%m")
    vals = [
        safe_float(r.get(key))
        for r in records
        if isinstance(r, dict) and str(r.get("date") or "").startswith(prefix)
    ]
    clean = [v for v in vals if v is not None]
    if not clean:
        # Fallback: sum all records if current month not yet populated
        clean = [v for v in (safe_float(r.get(key)) for r in records if isinstance(r, dict)) if v is not None]
    return round(sum(clean), 3) if clean else None


def _extract_tariff_prices(data: dict[str, Any]) -> dict[str, float | None]:
    """Extract Base / HP / HC kWh prices from AROM tarifs-offres or Edelia breakdowns."""
    billing = data.get("billing") or {}
    tarifs = billing.get("tarifs_offres") or {}
    prices: dict[str, float | None] = {"base": None, "hp": None, "hc": None, "gaz": None}

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            code = str(obj.get("code") or obj.get("libelle") or obj.get("type") or "").upper()
            p = safe_float(obj.get("prixKwhTTC") or obj.get("prixKwh") or obj.get("tarifTTC") or obj.get("price"))
            if p is not None and p > 0:
                if "HC" in code or "CREUSE" in code:
                    prices["hc"] = prices["hc"] or p
                elif "HP" in code or "PLEINE" in code:
                    prices["hp"] = prices["hp"] or p
                elif "GAZ" in code:
                    prices["gaz"] = prices["gaz"] or p
                elif "BASE" in code or "BLEU" in code:
                    prices["base"] = prices["base"] or p
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for it in obj:
                _walk(it)

    _walk(tarifs)
    return prices


def _extract_latest_weather_temp(data: dict[str, Any]) -> float | None:
    """Extract latest daily temperature from Edelia /v1/sites/-/daily-weathers."""
    weather = data.get("weather") or {}
    items = weather.get("items") or weather.get("weathers") or []
    if isinstance(items, list):
        for rec in reversed(items):
            if isinstance(rec, dict):
                val = safe_float(
                    rec.get("temperature") or rec.get("avgTemperature") or rec.get("temp")
                )
                if val is not None:
                    return round(val, 1)
    return None


def _extract_tempo_day(data: dict[str, Any], offset_days: int = 0) -> str | None:
    """Extract Tempo / EJP color for today (offset=0) or tomorrow (offset=1)."""
    tempo = data.get("tempo") or {}
    items = tempo.get("items") or tempo.get("jours") or tempo.get("calendrier") or []
    if isinstance(items, list) and len(items) > offset_days:
        rec = items[offset_days]
        if isinstance(rec, dict):
            return str(rec.get("couleur") or rec.get("statut") or rec.get("code") or "") or None
    key = "today" if offset_days == 0 else "tomorrow"
    if isinstance(tempo.get(key), dict):
        return str(tempo[key].get("couleur") or tempo[key].get("statut") or "") or None
    if tempo.get(key):
        return str(tempo[key])
    return None


def _extract_latest_daily_cost_record(data: dict[str, Any]) -> dict[str, Any]:
    """Return the latest daily cost record from elec_daily_costs (or elec_daily fallback)."""
    costs = data.get("elec_daily_costs") or []
    for rec in reversed(costs):
        if isinstance(rec, dict) and rec.get("total_cost_eur") is not None:
            return rec
    for rec in reversed(data.get("elec_daily") or []):
        if isinstance(rec, dict) and (rec.get("euro") is not None or rec.get("cost") is not None):
            return {
                "date": rec.get("date"),
                "total_cost_eur": safe_float(rec.get("euro") if rec.get("euro") is not None else rec.get("cost")),
                "kwh": safe_float(rec.get("kwh")),
            }
    return {}


def _extract_daily_cost_attrs(data: dict[str, Any]) -> dict[str, Any]:
    """Expose Tempo color, subscription cost, tariff breakdown, and 30d history for ApexCharts."""
    latest = _extract_latest_daily_cost_record(data)
    attrs: dict[str, Any] = {}
    if latest.get("date"):
        attrs["date"] = latest["date"]
    if latest.get("tempo_color"):
        attrs["tempo_color"] = latest["tempo_color"]
    if latest.get("energy_cost_eur") is not None:
        attrs["energy_cost_eur"] = latest["energy_cost_eur"]
    if latest.get("subscription_cost_eur") is not None:
        attrs["subscription_cost_eur"] = latest["subscription_cost_eur"]
    if latest.get("tariffs"):
        attrs["tariffs"] = latest["tariffs"]
    history = data.get("elec_daily_costs") or []
    if history:
        attrs["daily_history"] = history
    return attrs


def _extract_ecowatt_today(data: dict[str, Any]) -> int | None:
    """Extract Ecowatt grid status (1=vert, 2=orange, 3=rouge)."""
    eco = data.get("ecowatt") or {}
    signals = eco.get("signals") or []
    if isinstance(signals, list) and signals:
        first = signals[0]
        if isinstance(first, dict):
            val = safe_float(first.get("dvalue") or first.get("value"))
            return int(val) if val is not None else None
    return None


def _extract_top_usage(data: dict[str, Any], energy: str) -> tuple[str | None, dict[str, Any]]:
    """Extract top usage category and breakdown attributes from Edelia usage-breakdowns."""
    billing = data.get("billing") or {}
    key = "elec_usage_breakdowns" if energy == "ELEC" else "gaz_usage_breakdowns"
    raw = billing.get(key) or {}
    items = raw.get("items") or []
    if not isinstance(items, list) or not items:
        return None, {}
    valid = [it for it in items if isinstance(it, dict)]
    if not valid:
        return None, {}
    top = max(valid, key=lambda it: safe_float(it.get("cost") or it.get("kwh") or it.get("percentage")) or 0.0)
    label = str(top.get("label") or top.get("category") or top.get("usage") or "") or None
    return label, {"totalCost": raw.get("totalCost"), "items": valid}


@dataclass(frozen=True, kw_only=True)
class EdfSensorDescription(SensorEntityDescription):
    """Describe an EDF sensor."""

    device_role: str  # "elec" | "gaz" | "account"
    value_fn: Callable[[dict[str, Any]], Any]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    condition_fn: Callable[[dict[str, Any]], bool] | None = None


def _has_elec(d: dict[str, Any]) -> bool:
    return bool((d.get("summary") or {}).get("has_elec", True))


def _has_gaz(d: dict[str, Any]) -> bool:
    return bool((d.get("summary") or {}).get("has_gaz"))


SENSOR_DESCRIPTIONS: tuple[EdfSensorDescription, ...] = (
    # ---------------- ELECTRICITY (Edelia + AROM) ----------------
    EdfSensorDescription(
        key="elec_daily_conso",
        name="Consommation Électricité Veille",
        device_role="elec",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:flash",
        condition_fn=_has_elec,
        value_fn=lambda d: _latest_record(d.get("elec_daily") or [], "kwh"),
    ),
    EdfSensorDescription(
        key="elec_daily_cost",
        name="Coût Électricité Veille",
        device_role="elec",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:currency-eur",
        condition_fn=_has_elec,
        value_fn=lambda d: _extract_latest_daily_cost_record(d).get("total_cost_eur"),
        attrs_fn=_extract_daily_cost_attrs,
    ),
    EdfSensorDescription(
        key="elec_monthly_conso",
        name="Consommation Électricité Mois",
        device_role="elec",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:calendar-month",
        condition_fn=_has_elec,
        value_fn=lambda d: _sum_current_month(d.get("elec_daily") or [], "kwh"),
    ),
    EdfSensorDescription(
        key="elec_monthly_cost",
        name="Coût Électricité Mois",
        device_role="elec",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:cash",
        condition_fn=_has_elec,
        value_fn=lambda d: _sum_current_month(d.get("elec_daily") or [], "euro"),
    ),
    EdfSensorDescription(
        key="elec_annual_conso",
        name="Consommation Électricité Annuelle",
        device_role="elec",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:chart-bar",
        condition_fn=_has_elec,
        value_fn=lambda d: safe_float(
            (d.get("elec_yearly_cmp") or {}).get("currentYearConsumption")
            or (d.get("elec_yearly_cmp") or {}).get("totalKwh")
        ),
    ),
    EdfSensorDescription(
        key="elec_kwh_price",
        name="Tarif Électricité Base",
        device_role="elec",
        native_unit_of_measurement="EUR/kWh",
        icon="mdi:tag-outline",
        condition_fn=_has_elec,
        value_fn=lambda d: _extract_tariff_prices(d)["base"],
    ),
    EdfSensorDescription(
        key="elec_price_hp",
        name="Tarif Heures Pleines",
        device_role="elec",
        native_unit_of_measurement="EUR/kWh",
        icon="mdi:weather-sunny",
        condition_fn=_has_elec,
        value_fn=lambda d: _extract_tariff_prices(d)["hp"],
    ),
    EdfSensorDescription(
        key="elec_price_hc",
        name="Tarif Heures Creuses",
        device_role="elec",
        native_unit_of_measurement="EUR/kWh",
        icon="mdi:weather-night",
        condition_fn=_has_elec,
        value_fn=lambda d: _extract_tariff_prices(d)["hc"],
    ),
    EdfSensorDescription(
        key="elec_hc_ratio",
        name="Taux d'Optimisation Heures Creuses",
        device_role="elec",
        native_unit_of_measurement=PERCENTAGE,
        icon="mdi:percent",
        condition_fn=_has_elec,
        value_fn=lambda d: safe_float(
            (d.get("elec_tariff_breakdowns") or {}).get("hcPercentage")
            or (d.get("elec_tariff_breakdowns") or {}).get("offPeakRatio")
        ),
    ),
    EdfSensorDescription(
        key="ext_temperature",
        name="Température Extérieure Moyenne",
        device_role="elec",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer",
        condition_fn=_has_elec,
        value_fn=_extract_latest_weather_temp,
    ),
    EdfSensorDescription(
        key="elec_usage_repartition",
        name="Usage Principal Électricité",
        device_role="elec",
        icon="mdi:chart-pie",
        condition_fn=_has_elec,
        value_fn=lambda d: _extract_top_usage(d, "ELEC")[0],
        attrs_fn=lambda d: _extract_top_usage(d, "ELEC")[1],
    ),
    EdfSensorDescription(
        key="tempo_today",
        name="Couleur Tempo Aujourd'hui",
        device_role="elec",
        icon="mdi:palette",
        condition_fn=_has_elec,
        value_fn=lambda d: _extract_tempo_day(d, 0),
    ),
    EdfSensorDescription(
        key="tempo_tomorrow",
        name="Couleur Tempo Demain",
        device_role="elec",
        icon="mdi:palette-outline",
        condition_fn=_has_elec,
        value_fn=lambda d: _extract_tempo_day(d, 1),
    ),
    EdfSensorDescription(
        key="ecowatt_today",
        name="Signal Ecowatt Réseau",
        device_role="elec",
        icon="mdi:transmission-tower",
        condition_fn=_has_elec,
        value_fn=_extract_ecowatt_today,
    ),
    # ---------------- GAS (Edelia) ----------------
    EdfSensorDescription(
        key="gaz_index_m3",
        name="Index Compteur Gaz",
        device_role="gaz",
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        device_class=SensorDeviceClass.GAS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:meter-gas",
        condition_fn=_has_gaz,
        value_fn=lambda d: _latest_record(
            (d.get("gaz_indexes") or {}).get("items") or [], "index"
        )
        or _latest_record((d.get("gaz_indexes") or {}).get("items") or [], "value"),
    ),
    EdfSensorDescription(
        key="gaz_daily_m3",
        name="Consommation Gaz Veille (m³)",
        device_role="gaz",
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        device_class=SensorDeviceClass.GAS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fire",
        condition_fn=_has_gaz,
        value_fn=lambda d: _latest_record(d.get("gaz_daily") or [], "m3"),
    ),
    EdfSensorDescription(
        key="gaz_daily_kwh",
        name="Consommation Gaz Veille (kWh)",
        device_role="gaz",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fire",
        condition_fn=_has_gaz,
        value_fn=lambda d: _latest_record(d.get("gaz_daily") or [], "kwh"),
    ),
    EdfSensorDescription(
        key="gaz_daily_cost",
        name="Coût Gaz Veille",
        device_role="gaz",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:currency-eur",
        condition_fn=_has_gaz,
        value_fn=lambda d: _latest_record(d.get("gaz_daily") or [], "euro"),
    ),
    EdfSensorDescription(
        key="gaz_monthly_kwh",
        name="Consommation Gaz Mois (kWh)",
        device_role="gaz",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:fire-circle",
        condition_fn=_has_gaz,
        value_fn=lambda d: _sum_current_month(d.get("gaz_daily") or [], "kwh"),
    ),
    EdfSensorDescription(
        key="gaz_monthly_cost",
        name="Coût Gaz Mois",
        device_role="gaz",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:cash",
        condition_fn=_has_gaz,
        value_fn=lambda d: _sum_current_month(d.get("gaz_daily") or [], "euro"),
    ),
    EdfSensorDescription(
        key="gaz_kwh_price",
        name="Tarif Gaz kWh",
        device_role="gaz",
        native_unit_of_measurement="EUR/kWh",
        icon="mdi:tag-outline",
        condition_fn=_has_gaz,
        value_fn=lambda d: _extract_tariff_prices(d)["gaz"],
    ),
    EdfSensorDescription(
        key="gaz_usage_repartition",
        name="Usage Principal Gaz",
        device_role="gaz",
        icon="mdi:chart-pie",
        condition_fn=_has_gaz,
        value_fn=lambda d: _extract_top_usage(d, "GAS")[0],
        attrs_fn=lambda d: _extract_top_usage(d, "GAS")[1],
    ),
    # ---------------- ACCOUNT & BILLING (PSC XML) ----------------
    EdfSensorDescription(
        key="account_solde",
        name="Solde à Payer",
        device_role="account",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        icon="mdi:wallet-outline",
        value_fn=lambda d: safe_float(
            ((d.get("billing") or {}).get("accord_commercial") or {}).get("soldeReel")
        )
        if ((d.get("billing") or {}).get("accord_commercial") or {}).get("soldeReel") is not None
        else safe_float(((d.get("billing") or {}).get("comptes_tp") or {}).get("balance")),
    ),
    EdfSensorDescription(
        key="account_mensualite",
        name="Mensualité Globale",
        device_role="account",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        icon="mdi:calendar-sync",
        value_fn=lambda d: (
            lambda m: round((safe_float(m.get("elecAmount")) or 0.0) + (safe_float(m.get("gazAmount")) or 0.0), 2)
            if (m.get("elecAmount") is not None or m.get("gazAmount") is not None)
            else safe_float(m.get("previousAmount"))
        )((d.get("billing") or {}).get("mens_sans_surprise") or {}),
    ),
    EdfSensorDescription(
        key="account_regularisation_estimee",
        name="Régularisation Estimée (Mensualisation Sans Surprise)",
        device_role="account",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        icon="mdi:scale-balance",
        value_fn=lambda d: safe_float(
            ((d.get("billing") or {}).get("mens_sans_surprise") or {}).get("estimateImpact")
        ),
    ),
    EdfSensorDescription(
        key="account_next_invoice_date",
        name="Date Prochaine Facture",
        device_role="account",
        device_class=SensorDeviceClass.DATE,
        icon="mdi:calendar-clock",
        value_fn=lambda d: _parse_date_only(
            ((d.get("billing") or {}).get("accord_commercial") or {}).get("nextBillDate")
            or ((d.get("billing") or {}).get("mens_sans_surprise") or {}).get("nextBillDate")
        ),
    ),
    EdfSensorDescription(
        key="account_last_payment",
        name="Dernier Paiement",
        device_role="account",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        icon="mdi:credit-card-check-outline",
        value_fn=lambda d: (
            lambda hist: safe_float(hist[0].get("montant")) if hist else None
        )(((d.get("billing") or {}).get("compte_client") or {}).get("paymentsHistory") or []),
    ),
    EdfSensorDescription(
        key="account_echeances_restantes",
        name="Échéances Restantes",
        device_role="account",
        icon="mdi:counter",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: (
            lambda m: int(float(m["nbEcheanciesChangeables"]))
            if m.get("nbEcheanciesChangeables") is not None
            else len((((d.get("billing") or {}).get("calendrier_paiement") or {}).get("echeances")) or [])
        )((d.get("billing") or {}).get("mens_sans_surprise") or {}),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EDF sensors from a config entry."""
    coordinator: EdfDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data or {}

    entities = [
        EdfSensor(coordinator, desc)
        for desc in SENSOR_DESCRIPTIONS
        if desc.condition_fn is None or desc.condition_fn(data)
    ]
    async_add_entities(entities)


class EdfSensor(CoordinatorEntity[EdfDataUpdateCoordinator], SensorEntity):
    """Representation of an EDF sensor."""

    entity_description: EdfSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EdfDataUpdateCoordinator,
        description: EdfSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        cc = coordinator.compte_contrat
        self._attr_unique_id = f"edf_{cc}_{description.key}"

        if description.device_role == "elec":
            dev_name = f"EDF Électricité ({cc})"
            dev_model = "Contrat Électricité / Linky"
        elif description.device_role == "gaz":
            dev_name = f"EDF Gaz ({cc})"
            dev_model = "Contrat Gaz / Gazpar"
        else:
            dev_name = f"EDF Compte ({cc})"
            dev_model = "Accord Commercial Particuliers"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{cc}_{description.device_role}")},
            name=dev_name,
            manufacturer="EDF",
            model=dev_model,
        )

    @property
    def native_value(self) -> Any:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.coordinator.data or self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
