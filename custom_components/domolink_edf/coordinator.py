"""DataUpdateCoordinator for DomoLink EDF Électricité & Gaz."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    BILLING_REFRESH_SECONDS,
    CONF_ACCESS_TOKEN,
    CONF_BILLING_INTERVAL,
    CONF_CODE_POSTAL,
    CONF_COMPTE_CONTRAT,
    CONF_ID_PERSONNE,
    CONF_ID_TOKEN,
    CONF_IMPORT_HISTORY,
    CONF_REFRESH_TOKEN,
    CONF_REF_BP,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN_EXPIRES_AT,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
)
from .edf_api import (
    EdfApiClient,
    EdfApiError,
    EdfAuthError,
    safe_float,
)
from .statistics import async_import_edf_statistics, parse_edf_datetime_utc

_LOGGER = logging.getLogger(__name__)


def _format_short_day_label(raw_dt: str) -> str:
    """Convert YYYY-MM-DD or DD/MM/YYYY into DD/MM for chart labels."""
    s = str(raw_dt or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}/{s[5:7]}"
    if len(s) >= 5 and s[2] == "/":
        return s[:5]
    return s[:5]


def _enrich_daily_stickers(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize Edelia daily-stickers records into standard chart/sensor format."""
    enriched: list[dict[str, Any]] = []
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        raw_dt = str(rec.get("day") or rec.get("date") or rec.get("dateDebut") or "")
        kwh = safe_float(rec.get("value") if rec.get("value") is not None else rec.get("kwh") or rec.get("conso"))
        euro = safe_float(rec.get("cost") if rec.get("cost") is not None else rec.get("euro"))
        m3 = safe_float(rec.get("m3") if rec.get("m3") is not None else rec.get("volume"))
        item = dict(rec)
        if raw_dt:
            item["date"] = raw_dt
            item["label"] = _format_short_day_label(raw_dt)
        if kwh is not None:
            item["kwh"] = kwh
            item["curr"] = kwh
        if euro is not None:
            item["euro"] = euro
        if m3 is not None:
            item["m3"] = m3
        enriched.append(item)
    return enriched


def _normalize_tempo_color(raw: Any) -> str | None:
    """Normalize Tempo color strings to BLEU / BLANC / ROUGE."""
    if not raw:
        return None
    val = str(raw).strip().upper()
    if "BLEU" in val or "BLUE" in val:
        return "BLEU"
    if "BLANC" in val or "WHITE" in val:
        return "BLANC"
    if "ROUGE" in val or "RED" in val:
        return "ROUGE"
    return None


def _extract_tempo_calendar_map(tempo_data: dict[str, Any]) -> dict[str, str]:
    """Build a {YYYY-MM-DD: BLEU|BLANC|ROUGE} map from AROM effacement calendar."""
    out: dict[str, str] = {}
    items = (
        tempo_data.get("items")
        or tempo_data.get("jours")
        or tempo_data.get("calendrier")
        or []
    )
    if not isinstance(items, list):
        return out
    for rec in items:
        if not isinstance(rec, dict):
            continue
        raw_dt = str(rec.get("dateApplication") or rec.get("date") or rec.get("jour") or "")[:10]
        color = _normalize_tempo_color(
            rec.get("couleur") or rec.get("statut") or rec.get("code") or rec.get("typeJour")
        )
        if len(raw_dt) == 10 and color:
            out[raw_dt] = color
    return out


def build_daily_tempo_costs(
    elec_daily: list[dict[str, Any]],
    consumptions_v2: dict[str, Any],
    tempo_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """Combine Edelia v2 consumptions, daily-stickers, and Tempo calendar into daily cost records."""
    tempo_map = _extract_tempo_calendar_map(tempo_data or {})
    by_date: dict[str, dict[str, Any]] = {}

    # 1. Seed from daily-stickers (always present)
    for rec in elec_daily or []:
        if not isinstance(rec, dict):
            continue
        day = str(rec.get("date") or "")[:10]
        if len(day) != 10:
            continue
        entry: dict[str, Any] = {
            "date": day,
            "label": rec.get("label") or _format_short_day_label(day),
            "kwh": safe_float(rec.get("kwh")),
            "total_cost_eur": safe_float(rec.get("euro") if rec.get("euro") is not None else rec.get("cost")),
            "energy_cost_eur": safe_float(rec.get("energyCost") or rec.get("energy_cost")),
            "subscription_cost_eur": safe_float(rec.get("subscriptionCost") or rec.get("abonnement")),
            "tempo_color": _normalize_tempo_color(
                rec.get("tempoColor") or rec.get("color") or rec.get("couleur")
            )
            or tempo_map.get(day),
        }
        if rec.get("tariffs") or rec.get("breakdowns"):
            entry["tariffs"] = rec.get("tariffs") or rec.get("breakdowns")
        by_date[day] = entry

    # 2. Enrich / override with Edelia /v2/sites/-/consumptions (includes subscription & tariff breakdown)
    v2_items = (
        (consumptions_v2 or {}).get("items")
        or (consumptions_v2 or {}).get("consumptions")
        or (consumptions_v2 or {}).get("days")
        or []
    )
    if isinstance(v2_items, list):
        for rec in v2_items:
            if not isinstance(rec, dict):
                continue
            day = str(
                rec.get("date") or rec.get("beginDate") or rec.get("dateDebut") or rec.get("day") or ""
            )[:10]
            if len(day) != 10:
                continue
            existing = by_date.get(day, {"date": day, "label": _format_short_day_label(day)})

            kwh = safe_float(
                rec.get("kwh")
                if rec.get("kwh") is not None
                else rec.get("consumption") or rec.get("value")
            )
            total_cost = safe_float(
                rec.get("totalCost")
                if rec.get("totalCost") is not None
                else rec.get("cost")
                if rec.get("cost") is not None
                else rec.get("euro")
                if rec.get("euro") is not None
                else rec.get("amount")
            )
            sub_cost = safe_float(
                rec.get("subscriptionCost")
                if rec.get("subscriptionCost") is not None
                else rec.get("subscription")
                if rec.get("subscription") is not None
                else rec.get("abonnement")
                if rec.get("abonnement") is not None
                else rec.get("fixedCost")
            )
            energy_cost = safe_float(
                rec.get("energyCost")
                if rec.get("energyCost") is not None
                else rec.get("variableCost")
            )
            if total_cost is None and energy_cost is not None and sub_cost is not None:
                total_cost = round(energy_cost + sub_cost, 4)
            elif energy_cost is None and total_cost is not None and sub_cost is not None:
                energy_cost = round(max(0.0, total_cost - sub_cost), 4)

            color = (
                _normalize_tempo_color(
                    rec.get("tempoColor")
                    or rec.get("tariffColor")
                    or rec.get("color")
                    or rec.get("couleur")
                    or rec.get("dayType")
                )
                or existing.get("tempo_color")
                or tempo_map.get(day)
            )
            tariffs = (
                rec.get("tariffBreakdowns")
                or rec.get("breakdowns")
                or rec.get("tariffs")
                or rec.get("headings")
                or existing.get("tariffs")
            )

            merged = {
                "date": day,
                "label": existing.get("label") or _format_short_day_label(day),
                "kwh": kwh if kwh is not None else existing.get("kwh"),
                "total_cost_eur": total_cost if total_cost is not None else existing.get("total_cost_eur"),
                "energy_cost_eur": energy_cost if energy_cost is not None else existing.get("energy_cost_eur"),
                "subscription_cost_eur": sub_cost if sub_cost is not None else existing.get("subscription_cost_eur"),
                "tempo_color": color,
            }
            if tariffs:
                merged["tariffs"] = tariffs
            by_date[day] = merged

    return [by_date[d] for d in sorted(by_date)]


def _enrich_hourly_load_curve(raw_curve: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize Edelia /v2/sites/-/last-load-curve payload into hourly records."""
    records = raw_curve.get("values") or raw_curve.get("points") or raw_curve.get("items") or []
    if not isinstance(records, list):
        return []
    enriched: list[dict[str, Any]] = []
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            continue
        raw_dt = str(rec.get("date") or rec.get("dateDebut") or rec.get("timestamp") or "")
        dt_utc = parse_edf_datetime_utc(raw_dt) if raw_dt else None
        hour = dt_utc.hour if dt_utc is not None else (rec.get("hour") if isinstance(rec.get("hour"), int) else idx % 24)
        kwh = safe_float(rec.get("value") if rec.get("value") is not None else rec.get("kwh"))
        euro = safe_float(rec.get("cost") if rec.get("cost") is not None else rec.get("euro"))
        item = dict(rec)
        item.setdefault("hour", hour)
        if raw_dt:
            item.setdefault("date", raw_dt)
        if kwh is not None:
            item["kwh"] = kwh
            item["value"] = kwh
        if euro is not None:
            item["euro"] = euro
        enriched.append(item)
    return enriched


def _normalize_tempo_color(raw: Any) -> str | None:
    """Normalize Tempo color strings to BLEU / BLANC / ROUGE."""
    if not raw:
        return None
    val = str(raw).strip().upper()
    if "BLEU" in val or "BLUE" in val:
        return "BLEU"
    if "BLANC" in val or "WHITE" in val:
        return "BLANC"
    if "ROUGE" in val or "RED" in val:
        return "ROUGE"
    return None


def _extract_tempo_calendar_map(tempo_data: dict[str, Any]) -> dict[str, str]:
    """Build a {YYYY-MM-DD: BLEU|BLANC|ROUGE} map from AROM effacement calendar."""
    out: dict[str, str] = {}
    items = (
        tempo_data.get("items")
        or tempo_data.get("jours")
        or tempo_data.get("calendrier")
        or []
    )
    if not isinstance(items, list):
        return out
    for rec in items:
        if not isinstance(rec, dict):
            continue
        raw_dt = str(rec.get("dateApplication") or rec.get("date") or rec.get("jour") or "")[:10]
        color = _normalize_tempo_color(
            rec.get("couleur") or rec.get("statut") or rec.get("code") or rec.get("typeJour")
        )
        if len(raw_dt) == 10 and color:
            out[raw_dt] = color
    return out


def build_daily_tempo_costs(
    elec_daily: list[dict[str, Any]],
    consumptions_v2: dict[str, Any],
    tempo_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """Combine Edelia v2 consumptions, daily-stickers, and Tempo calendar into daily cost records."""
    tempo_map = _extract_tempo_calendar_map(tempo_data or {})
    by_date: dict[str, dict[str, Any]] = {}

    # 1. Seed from daily-stickers (always present)
    for rec in elec_daily or []:
        if not isinstance(rec, dict):
            continue
        day = str(rec.get("date") or "")[:10]
        if len(day) != 10:
            continue
        entry: dict[str, Any] = {
            "date": day,
            "label": rec.get("label") or _format_short_day_label(day),
            "kwh": safe_float(rec.get("kwh")),
            "total_cost_eur": safe_float(rec.get("euro") if rec.get("euro") is not None else rec.get("cost")),
            "energy_cost_eur": safe_float(rec.get("energyCost") or rec.get("energy_cost")),
            "subscription_cost_eur": safe_float(rec.get("subscriptionCost") or rec.get("abonnement")),
            "tempo_color": _normalize_tempo_color(
                rec.get("tempoColor") or rec.get("color") or rec.get("couleur")
            )
            or tempo_map.get(day),
        }
        if rec.get("tariffs") or rec.get("breakdowns"):
            entry["tariffs"] = rec.get("tariffs") or rec.get("breakdowns")
        by_date[day] = entry

    # 2. Enrich / override with Edelia /v2/sites/-/consumptions (includes subscription & tariff breakdown)
    v2_items = (
        (consumptions_v2 or {}).get("items")
        or (consumptions_v2 or {}).get("consumptions")
        or (consumptions_v2 or {}).get("days")
        or []
    )
    if isinstance(v2_items, list):
        for rec in v2_items:
            if not isinstance(rec, dict):
                continue
            day = str(
                rec.get("date") or rec.get("beginDate") or rec.get("dateDebut") or rec.get("day") or ""
            )[:10]
            if len(day) != 10:
                continue
            existing = by_date.get(day, {"date": day, "label": _format_short_day_label(day)})

            kwh = safe_float(
                rec.get("kwh")
                if rec.get("kwh") is not None
                else rec.get("consumption") or rec.get("value")
            )
            total_cost = safe_float(
                rec.get("totalCost")
                if rec.get("totalCost") is not None
                else rec.get("cost")
                if rec.get("cost") is not None
                else rec.get("euro")
                if rec.get("euro") is not None
                else rec.get("amount")
            )
            sub_cost = safe_float(
                rec.get("subscriptionCost")
                if rec.get("subscriptionCost") is not None
                else rec.get("subscription")
                if rec.get("subscription") is not None
                else rec.get("abonnement")
                if rec.get("abonnement") is not None
                else rec.get("fixedCost")
            )
            energy_cost = safe_float(
                rec.get("energyCost")
                if rec.get("energyCost") is not None
                else rec.get("variableCost")
            )
            if total_cost is None and energy_cost is not None and sub_cost is not None:
                total_cost = round(energy_cost + sub_cost, 4)
            elif energy_cost is None and total_cost is not None and sub_cost is not None:
                energy_cost = round(max(0.0, total_cost - sub_cost), 4)

            color = (
                _normalize_tempo_color(
                    rec.get("tempoColor")
                    or rec.get("tariffColor")
                    or rec.get("color")
                    or rec.get("couleur")
                    or rec.get("dayType")
                )
                or existing.get("tempo_color")
                or tempo_map.get(day)
            )
            tariffs = (
                rec.get("tariffBreakdowns")
                or rec.get("breakdowns")
                or rec.get("tariffs")
                or rec.get("headings")
                or existing.get("tariffs")
            )

            merged = {
                "date": day,
                "label": existing.get("label") or _format_short_day_label(day),
                "kwh": kwh if kwh is not None else existing.get("kwh"),
                "total_cost_eur": total_cost if total_cost is not None else existing.get("total_cost_eur"),
                "energy_cost_eur": energy_cost if energy_cost is not None else existing.get("energy_cost_eur"),
                "subscription_cost_eur": sub_cost if sub_cost is not None else existing.get("subscription_cost_eur"),
                "tempo_color": color,
            }
            if tariffs:
                merged["tariffs"] = tariffs
            by_date[day] = merged

    return [by_date[d] for d in sorted(by_date)]


def extract_contract_summary(
    individu_data: dict[str, Any], target_cc: str | None = None
) -> dict[str, Any]:
    """Extract normalized BusinessPartner, AccordCommercial, and Energy Contracts from EDF individu."""
    root = individu_data.get("donneesRetour") or individu_data
    accords = (
        root.get("listeAccordCommercial")
        or root.get("accordsCommerciaux")
        or root.get("accordsCo")
        or []
    )
    if isinstance(accords, dict):
        accords = [accords]

    for acc in accords:
        if not isinstance(acc, dict):
            continue
        acc_id = str(acc.get("id") or acc.get("numeroAccordCommercial") or acc.get("numAcc") or "")
        if target_cc and acc_id != target_cc:
            continue

        bp_obj = acc.get("bp") or acc.get("businessPartner") or {}
        bp_id = str(bp_obj.get("id") or bp_obj.get("numeroBp") or root.get("idBp") or "")
        ident = bp_obj.get("identite") or bp_obj.get("identitePart") or {}
        coords = bp_obj.get("coordonnees") or {}

        addr = acc.get("adresse") or acc.get("address") or {}
        cp = str(addr.get("codePostal") or addr.get("cp") or "")
        ville = str(addr.get("ville") or addr.get("commune") or "")
        rue = " ".join(
            p for p in (str(addr.get("numeroVoie") or ""), str(addr.get("libelleVoie") or "")) if p
        ).strip()

        contrats = acc.get("contrats") or acc.get("contractList") or []
        elec_contract = next(
            (
                c
                for c in contrats
                if str(c.get("energie") or c.get("typeEnergie") or c.get("type") or "")
                .upper()
                .startswith("ELEC")
            ),
            None,
        )
        gaz_contract = next(
            (
                c
                for c in contrats
                if str(c.get("energie") or c.get("typeEnergie") or c.get("type") or "")
                .upper()
                .startswith("GAZ")
            ),
            None,
        )

        elec_offre = (elec_contract or {}).get("offreSouscrite") or {}
        elec_tech = (elec_contract or {}).get("donneesTechniques") or {}
        gaz_offre = (gaz_contract or {}).get("offreSouscrite") or {}
        gaz_tech = (gaz_contract or {}).get("donneesTechniques") or {}

        return {
            "ref_bp": bp_id,
            "id_personne": bp_id,
            "nom": ident.get("nom") or "",
            "prenom": ident.get("prenom") or "",
            "email": coords.get("email") or "",
            "compte_contrat": acc_id,
            "code_postal": cp,
            "ville": ville,
            "adresse_complete": f"{rue}, {cp} {ville}".strip(" ,"),
            "type_tarif": elec_offre.get("optionTarifaire") or elec_offre.get("libelle") or "",
            "has_elec": elec_contract is not None,
            "has_gaz": gaz_contract is not None,
            "elec_contract": elec_contract or {},
            "gaz_contract": gaz_contract or {},
            "pdl": elec_tech.get("pdl") or elec_tech.get("prm") or "",
            "pce": gaz_tech.get("pce") or "",
            "puissance_kva": safe_float(elec_offre.get("puissanceSouscrite")),
            "services_souscrits": acc.get("servicesSouscrits") or acc.get("subscribedServices") or [],
        }
    return {}


class EdfDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator managing EDF API polling, token persistence, and history backfill."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: EdfApiClient,
    ) -> None:
        self.entry = entry
        self.client = client
        self.ref_bp: str = entry.data.get(CONF_REF_BP, "")
        self.compte_contrat: str = entry.data.get(CONF_COMPTE_CONTRAT, "")
        self.code_postal: str = entry.data.get(CONF_CODE_POSTAL, "")
        self.id_personne: str = entry.data.get(CONF_ID_PERSONNE, "")

        self._last_billing_fetch: float = 0.0
        self._billing_cache: dict[str, Any] = {}
        self._history_imported: bool = False

        options = getattr(entry, "options", None) or {}
        scan_mins = int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_SECONDS // 60))
        self._billing_refresh_seconds = int(
            options.get(CONF_BILLING_INTERVAL, BILLING_REFRESH_SECONDS // 3600)
        ) * 3600

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.compte_contrat}",
            update_interval=timedelta(minutes=max(5, scan_mins)),
        )

    def apply_options(self) -> None:
        """Apply updated scan_interval and billing_interval options in-place."""
        options = getattr(self.entry, "options", None) or {}
        scan_mins = int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_SECONDS // 60))
        self._billing_refresh_seconds = int(
            options.get(CONF_BILLING_INTERVAL, BILLING_REFRESH_SECONDS // 3600)
        ) * 3600
        self.update_interval = timedelta(minutes=max(5, scan_mins))

    async def _async_safe_call(self, label: str, coro: Any, default: Any = None) -> Any:
        """Execute an optional EDF endpoint call, propagating auth errors."""
        try:
            return await coro
        except EdfAuthError:
            raise
        except EdfApiError as err:
            _LOGGER.debug("Optional EDF endpoint %s unavailable: %s", label, err)
            return {} if default is None else default
        except Exception as err:
            _LOGGER.warning("Unexpected error on EDF endpoint %s: %s", label, err)
            return {} if default is None else default

    async def async_persist_tokens(self, tokens: dict[str, Any]) -> None:
        """Persist refreshed OAuth2 tokens into HA ConfigEntry."""
        new_data = dict(self.entry.data)
        new_data[CONF_ACCESS_TOKEN] = tokens.get("access_token")
        if tokens.get("refresh_token"):
            new_data[CONF_REFRESH_TOKEN] = tokens["refresh_token"]
        if tokens.get("id_token"):
            new_data[CONF_ID_TOKEN] = tokens["id_token"]
        new_data[CONF_TOKEN_EXPIRES_AT] = tokens.get("token_expires_at", 0.0)
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch EDF consumption, weather, Tempo/EJP, Ecowatt/Ecogaz, and billing data."""
        try:
            await self.client.async_ensure_valid_token()
        except EdfAuthError as err:
            raise ConfigEntryAuthFailed(f"EDF authentication expired: {err}") from err
        except EdfApiError as err:
            raise UpdateFailed(f"Error refreshing EDF token: {err}") from err

        # api-particuliers.edf.com may return 403 WAF on some networks; degrade gracefully
        # so Edelia (api-edf.edelia.fr), AROM (Tempo), SiteCP (EcoWatt/EcoGaz) and ZLinky keep working.
        individu = await self._async_safe_call(
            "individu_trade_agreements",
            self.client.async_get_individu_trade_agreements(),
            default={},
        )

        summary = extract_contract_summary(individu, target_cc=self.compte_contrat)
        if not summary:
            summary = {
                "ref_bp": self.ref_bp,
                "id_personne": self.id_personne,
                "compte_contrat": self.compte_contrat,
                "code_postal": self.code_postal,
                "has_elec": True,
                "has_gaz": False,
            }

        bp = summary.get("ref_bp") or self.ref_bp
        acc_co = summary.get("compte_contrat") or self.compte_contrat
        has_elec = bool(summary.get("has_elec"))
        has_gaz = bool(summary.get("has_gaz"))

        now = datetime.now()
        end_date = now.strftime("%Y-%m-%d")
        begin_30d = (now - timedelta(days=30)).strftime("%Y-%m-%d")
        begin_2d = (now - timedelta(days=2)).strftime("%Y-%m-%d")
        begin_month_12 = (now - timedelta(days=365)).strftime("%Y-%m")
        end_month = now.strftime("%Y-%m")

        tasks: dict[str, Any] = {
            "edelia_profile": self._async_safe_call(
                "edelia_profile", self.client.async_get_edelia_profile(bp, acc_co)
            ),
            "edelia_status": self._async_safe_call(
                "edelia_status", self.client.async_get_edelia_subscriptions_status(bp, acc_co)
            ),
            "weather": self._async_safe_call(
                "daily_weathers", self.client.async_get_daily_weathers(bp, acc_co, begin_30d, end_date)
            ),
            "tempo": self._async_safe_call(
                "effacement_tempo", self.client.async_get_effacement_calendar("EFFACEMENT_TEMPO")
            ),
            "ecowatt": self._async_safe_call(
                "ecowatt", self.client.async_get_ecowatt_signals()
            ),
            "ecogaz": self._async_safe_call(
                "ecogaz", self.client.async_get_ecogaz_signals()
            ),
        }

        if has_elec:
            tasks["elec_daily"] = self._async_safe_call(
                "elec_daily_stickers",
                self.client.async_get_daily_stickers(bp, acc_co, "ELEC", begin_30d, end_date),
                default=[],
            )
            tasks["elec_consumptions_v2"] = self._async_safe_call(
                "elec_consumptions_v2",
                self.client.async_get_daily_consumptions_v2(bp, acc_co, begin_30d, end_date, "ELEC"),
                default={},
            )
            tasks["elec_load_curve"] = self._async_safe_call(
                "elec_load_curve",
                self.client.async_post_last_load_curve(bp, acc_co, begin_2d, end_date),
            )
            tasks["elec_tariff_breakdowns"] = self._async_safe_call(
                "elec_tariff_breakdowns",
                self.client.async_get_elec_tariff_breakdowns(bp, acc_co, begin_30d, end_date),
            )
            tasks["elec_yearly_cmp"] = self._async_safe_call(
                "elec_yearly_cmp",
                self.client.async_get_yearly_elec_comparisons(bp, acc_co),
            )

        if has_gaz:
            tasks["gaz_daily"] = self._async_safe_call(
                "gaz_daily_stickers",
                self.client.async_get_daily_stickers(bp, acc_co, "GAS", begin_30d, end_date),
                default=[],
            )
            tasks["gaz_indexes"] = self._async_safe_call(
                "gaz_indexes",
                self.client.async_get_gas_indexes(bp, acc_co, begin_30d, end_date),
            )
            tasks["gaz_monthly"] = self._async_safe_call(
                "gaz_monthly",
                self.client.async_get_monthly_gas_consumptions(bp, acc_co, begin_month_12, end_month),
            )
            tasks["gaz_yearly_cmp"] = self._async_safe_call(
                "gaz_yearly_cmp",
                self.client.async_get_yearly_gas_comparisons(bp, acc_co),
            )

        keys = list(tasks.keys())
        results = await asyncio.gather(*tasks.values())
        fetched = dict(zip(keys, results))

        # Billing refresh cycle (default 6h)
        now_ts = time.time()
        if not self._billing_cache or (now_ts - self._last_billing_fetch) >= self._billing_refresh_seconds:
            billing_tasks: dict[str, Any] = {
                "comptes_tp": self._async_safe_call(
                    "psc_lire_comptes_tp", self.client.async_psc_lire_comptes_tp(bp)
                ),
                "accord_commercial": self._async_safe_call(
                    "psc_visualiser_accord", self.client.async_psc_visualiser_accord_commercial(bp, acc_co)
                ),
                "compte_client": self._async_safe_call(
                    "psc_compte_client", self.client.async_psc_visualiser_compte_client(bp, acc_co)
                ),
                "mens_sans_surprise": self._async_safe_call(
                    "psc_mens_sans_surprise", self.client.async_psc_visualiser_mens_sans_surprise(bp, acc_co)
                ),
                "calendrier_paiement": self._async_safe_call(
                    "psc_calendrier_paiement", self.client.async_psc_visualiser_calendrier_paiement(bp, acc_co)
                ),
                "factures": self._async_safe_call(
                    "psc_bills_list", self.client.async_psc_get_bills_list(acc_co), default=[]
                ),
                "tarifs_offres": self._async_safe_call(
                    "arom_tarifs", self.client.async_get_arom_tarifs_offres()
                ),
            }
            if has_elec:
                billing_tasks["elec_usage_breakdowns"] = self._async_safe_call(
                    "elec_usage_breakdowns", self.client.async_get_usage_breakdowns(bp, acc_co, "ELEC")
                )
            if has_gaz:
                billing_tasks["gaz_usage_breakdowns"] = self._async_safe_call(
                    "gaz_usage_breakdowns", self.client.async_get_usage_breakdowns(bp, acc_co, "GAS")
                )

            b_keys = list(billing_tasks.keys())
            b_res = await asyncio.gather(*billing_tasks.values())
            self._billing_cache = dict(zip(b_keys, b_res))
            self._last_billing_fetch = now_ts

        elec_daily = _enrich_daily_stickers(fetched.get("elec_daily") or [])
        gaz_daily = _enrich_daily_stickers(fetched.get("gaz_daily") or [])
        elec_hourly = _enrich_hourly_load_curve(fetched.get("elec_load_curve") or {})
        elec_daily_costs = build_daily_tempo_costs(
            elec_daily,
            fetched.get("elec_consumptions_v2") or {},
            fetched.get("tempo") or {},
        )

        data: dict[str, Any] = {
            "summary": summary,
            "edelia_profile": fetched.get("edelia_profile") or {},
            "edelia_status": fetched.get("edelia_status") or {},
            "elec_daily": elec_daily,
            "elec_daily_costs": elec_daily_costs,
            "gaz_daily": gaz_daily,
            "elec_hourly": elec_hourly,
            "elec_tariff_breakdowns": fetched.get("elec_tariff_breakdowns") or {},
            "elec_yearly_cmp": fetched.get("elec_yearly_cmp") or {},
            "gaz_indexes": fetched.get("gaz_indexes") or {},
            "gaz_monthly": (fetched.get("gaz_monthly") or {}).get("items") or [],
            "gaz_yearly_cmp": fetched.get("gaz_yearly_cmp") or {},
            "weather": fetched.get("weather") or {},
            "tempo": fetched.get("tempo") or {},
            "ecowatt": fetched.get("ecowatt") or {},
            "ecogaz": fetched.get("ecogaz") or {},
            "billing": self._billing_cache,
            "last_sync_utc": datetime.now(timezone.utc).isoformat(),
        }

        if not self._history_imported and self.entry.data.get(CONF_IMPORT_HISTORY, True):
            self._history_imported = True
            self.hass.async_create_task(
                async_import_edf_statistics(
                    self.hass,
                    acc_co,
                    elec_daily=elec_daily,
                    gaz_daily=gaz_daily,
                    elec_hourly=elec_hourly,
                )
            )

        return data

    async def async_import_full_history(self, months: int = 12) -> int:
        """Fetch up to `months` months of EDF history and import into HA recorder."""
        bp = self.ref_bp
        acc_co = self.compte_contrat
        now = datetime.now()
        end_date = now.strftime("%Y-%m-%d")
        begin_date = (now - timedelta(days=min(36, max(1, months)) * 31)).strftime("%Y-%m-%d")

        elec_raw = await self._async_safe_call(
            "history_elec",
            self.client.async_get_daily_stickers(bp, acc_co, "ELEC", begin_date, end_date),
            default=[],
        )
        gaz_raw = await self._async_safe_call(
            "history_gaz",
            self.client.async_get_daily_stickers(bp, acc_co, "GAS", begin_date, end_date),
            default=[],
        )

        return await async_import_edf_statistics(
            self.hass,
            acc_co,
            elec_daily=_enrich_daily_stickers(elec_raw),
            gaz_daily=_enrich_daily_stickers(gaz_raw),
        )
