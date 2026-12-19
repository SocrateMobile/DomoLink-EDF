"""Unit tests for DomoLink EDF Électricité & Gaz integration."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
import sys
import types
from typing import Any
from unittest.mock import MagicMock

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMP_DIR = os.path.join(REPO_ROOT, "custom_components", "domolink_edf")


def _install_ha_stubs() -> None:
    """Install lightweight Home Assistant stubs for standalone pytest execution."""
    if "aiohttp" not in sys.modules:
        try:
            import aiohttp  # noqa: F401
        except ImportError:
            aiohttp_stub = types.ModuleType("aiohttp")
            aiohttp_stub.ClientError = type("ClientError", (Exception,), {})
            aiohttp_stub.ClientSession = MagicMock
            aiohttp_stub.ClientTimeout = MagicMock
            aiohttp_stub.DummyCookieJar = MagicMock
            aiohttp_stub.TCPConnector = MagicMock
            sys.modules["aiohttp"] = aiohttp_stub

    if "voluptuous" not in sys.modules:
        try:
            import voluptuous  # noqa: F401
        except ImportError:
            vol_stub = types.ModuleType("voluptuous")
            vol_stub.Schema = lambda s: s
            vol_stub.Required = lambda k, **kw: k
            vol_stub.Optional = lambda k, **kw: k
            vol_stub.In = lambda v: v
            vol_stub.All = lambda *a: a
            vol_stub.Range = lambda **kw: None
            sys.modules["voluptuous"] = vol_stub

    if "homeassistant" not in sys.modules:
        ha = types.ModuleType("homeassistant")
        sys.modules["homeassistant"] = ha

        for sub in (
            "homeassistant.config_entries",
            "homeassistant.core",
            "homeassistant.exceptions",
            "homeassistant.const",
            "homeassistant.data_entry_flow",
            "homeassistant.helpers",
            "homeassistant.helpers.entity",
            "homeassistant.helpers.entity_platform",
            "homeassistant.helpers.update_coordinator",
            "homeassistant.components",
            "homeassistant.components.sensor",
            "homeassistant.components.binary_sensor",
        ):
            sys.modules[sub] = types.ModuleType(sub)

        sys.modules["homeassistant.core"].HomeAssistant = Any
        sys.modules["homeassistant.core"].ServiceCall = Any
        sys.modules["homeassistant.config_entries"].ConfigEntry = Any
        sys.modules["homeassistant.config_entries"].ConfigFlow = type("ConfigFlow", (), {"__init_subclass__": lambda cls, **kw: None})
        sys.modules["homeassistant.config_entries"].OptionsFlow = type("OptionsFlow", (), {})
        sys.modules["homeassistant.data_entry_flow"].FlowResult = dict
        sys.modules["homeassistant.exceptions"].ConfigEntryAuthFailed = type("ConfigEntryAuthFailed", (Exception,), {})

        const_mod = sys.modules["homeassistant.const"]
        const_mod.CURRENCY_EURO = "EUR"
        const_mod.PERCENTAGE = "%"
        const_mod.UnitOfEnergy = types.SimpleNamespace(KILO_WATT_HOUR="kWh")
        const_mod.UnitOfTemperature = types.SimpleNamespace(CELSIUS="°C")
        const_mod.UnitOfVolume = types.SimpleNamespace(CUBIC_METERS="m³")

        ent_mod = sys.modules["homeassistant.helpers.entity"]
        ent_mod.DeviceInfo = dict
        ent_mod.EntityCategory = types.SimpleNamespace(DIAGNOSTIC="diagnostic")

        sys.modules["homeassistant.helpers.entity_platform"].AddEntitiesCallback = Any

        uc_mod = sys.modules["homeassistant.helpers.update_coordinator"]
        uc_mod.DataUpdateCoordinator = type("DataUpdateCoordinator", (), {"__class_getitem__": classmethod(lambda cls, item: cls)})
        uc_mod.CoordinatorEntity = type("CoordinatorEntity", (), {"__class_getitem__": classmethod(lambda cls, item: cls)})
        uc_mod.UpdateFailed = type("UpdateFailed", (Exception,), {})

        from dataclasses import dataclass

        @dataclass(frozen=True, kw_only=True)
        class _SensorEntityDescription:
            key: str = ""
            name: str | None = None
            native_unit_of_measurement: str | None = None
            device_class: str | None = None
            state_class: str | None = None
            icon: str | None = None
            entity_category: str | None = None

        @dataclass(frozen=True, kw_only=True)
        class _BinarySensorEntityDescription:
            key: str = ""
            name: str | None = None
            device_class: str | None = None
            entity_category: str | None = None

        sens_mod = sys.modules["homeassistant.components.sensor"]
        sens_mod.SensorDeviceClass = types.SimpleNamespace(
            ENERGY="energy", MONETARY="monetary", TEMPERATURE="temperature", GAS="gas", DATE="date"
        )
        sens_mod.SensorStateClass = types.SimpleNamespace(
            MEASUREMENT="measurement", TOTAL="total", TOTAL_INCREASING="total_increasing"
        )
        sens_mod.SensorEntity = type("SensorEntity", (), {})
        sens_mod.SensorEntityDescription = _SensorEntityDescription

        bsens_mod = sys.modules["homeassistant.components.binary_sensor"]
        bsens_mod.BinarySensorDeviceClass = types.SimpleNamespace(CONNECTIVITY="connectivity")
        bsens_mod.BinarySensorEntity = type("BinarySensorEntity", (), {})
        bsens_mod.BinarySensorEntityDescription = _BinarySensorEntityDescription


def _load_package() -> Any:
    _install_ha_stubs()
    pkg_name = "custom_components.domolink_edf"
    if "custom_components" not in sys.modules:
        cc_pkg = types.ModuleType("custom_components")
        cc_pkg.__path__ = [os.path.join(REPO_ROOT, "custom_components")]
        sys.modules["custom_components"] = cc_pkg

    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [COMP_DIR]
    sys.modules[pkg_name] = pkg

    for mod_name in ("const", "edf_api", "statistics", "zlinky", "coordinator", "sensor", "binary_sensor", "diagnostics"):
        full_name = f"{pkg_name}.{mod_name}"
        spec = importlib.util.spec_from_file_location(full_name, os.path.join(COMP_DIR, f"{mod_name}.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = mod
        assert spec and spec.loader
        spec.loader.exec_module(mod)
    return pkg


_load_package()

from custom_components.domolink_edf import binary_sensor, coordinator, diagnostics, edf_api, sensor, statistics  # noqa: E402


def test_pkce_and_oauth_callback() -> None:
    verifier, challenge = edf_api.generate_pkce_pair()
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected

    code, state = edf_api.parse_oauth_callback("edfetmoiauth:/oauthcallback?code=abc123&state=xyz789")
    assert code == "abc123"
    assert state == "xyz789"

    code_raw, state_raw = edf_api.parse_oauth_callback("raw_code_only")
    assert code_raw == "raw_code_only"
    assert state_raw is None


def test_extract_id_token_claims() -> None:
    payload = base64.urlsafe_b64encode(json.dumps({"email": "test@edf.fr", "sub": "12345"}).encode()).rstrip(b"=").decode()
    jwt = f"hdr.{payload}.sig"
    claims = edf_api.extract_id_token_claims(jwt)
    assert claims["email"] == "test@edf.fr"
    assert claims["sub"] == "12345"


def test_psc_xml_parsers() -> None:
    xml_tp = """<?xml version="1.0" encoding="UTF-8"?>
    <msgReponse xmlns:ent="http://www.edf.fr/commerce/passerelle/commun/v2/entete">
      <ent:enteteSortie><ent:codeRetour>0</ent:codeRetour></ent:enteteSortie>
      <ent:corpsSortie><ent:listeComptes><ent:compteTP>
        <ent:paiement><ent:montant>142.55</ent:montant></ent:paiement>
      </ent:compteTP></ent:listeComptes></ent:corpsSortie>
    </msgReponse>"""
    res_tp = edf_api.parse_psc_lire_comptes_tp(xml_tp)
    assert res_tp["statusCode"] == "0"
    assert res_tp["balance"] == pytest.approx(142.55)

    xml_acc = """<visualiserAccordCommercial_Response>
      <codeRetour>OK</codeRetour>
      <soldeReel>-25.40</soldeReel>
      <nextBillDate>2026-12-05</nextBillDate>
      <billingPeriodicity>MENSUEL</billingPeriodicity>
    </visualiserAccordCommercial_Response>"""
    res_acc = edf_api.parse_psc_visualiser_accord_commercial(xml_acc)
    assert res_acc["soldeReel"] == pytest.approx(-25.40)
    assert res_acc["nextBillDate"] == "2026-12-05"

    xml_mens = """<visualiserInformationsMensSansSurprise_Response>
      <statusCode>OK</statusCode>
      <elecAmount>85.0</elecAmount>
      <gazAmount>45.0</gazAmount>
      <estimateImpact>112.30</estimateImpact>
      <nbEcheanciesChangeables>4</nbEcheanciesChangeables>
    </visualiserInformationsMensSansSurprise_Response>"""
    res_mens = edf_api.parse_psc_mens_sans_surprise(xml_mens)
    assert res_mens["elecAmount"] == pytest.approx(85.0)
    assert res_mens["gazAmount"] == pytest.approx(45.0)
    assert res_mens["estimateImpact"] == pytest.approx(112.30)
    assert res_mens["nbEcheanciesChangeables"] == "4"


def test_extract_contract_summary() -> None:
    individu = {
        "donneesRetour": {
            "listeAccordCommercial": [
                {
                    "id": "ACC001",
                    "bp": {"id": "BP001", "identite": {"nom": "DUPONT", "prenom": "Jean"}},
                    "adresse": {"numeroVoie": "10", "libelleVoie": "Rue de Paris", "codePostal": "75001", "ville": "PARIS"},
                    "contrats": [
                        {"energie": "ELEC", "offreSouscrite": {"optionTarifaire": "TEMPO", "puissanceSouscrite": "9"}, "donneesTechniques": {"pdl": "12345678901234"}},
                        {"energie": "GAZ", "offreSouscrite": {"libelle": "Avantage Gaz"}, "donneesTechniques": {"pce": "98765432109876"}},
                    ],
                }
            ]
        }
    }
    summary = coordinator.extract_contract_summary(individu)
    assert summary["ref_bp"] == "BP001"
    assert summary["compte_contrat"] == "ACC001"
    assert summary["has_elec"] is True
    assert summary["has_gaz"] is True
    assert summary["type_tarif"] == "TEMPO"
    assert summary["pdl"] == "12345678901234"
    assert summary["pce"] == "98765432109876"


def test_sensors_and_binary_sensors() -> None:
    data = {
        "summary": {"has_elec": True, "has_gaz": True},
        "edelia_status": {"elecSubscribed": True, "gasSubscribed": False},
        "elec_daily": [
            {"date": "2026-11-14", "kwh": 12.5, "euro": 2.40},
            {"date": "2026-11-15", "kwh": 14.0, "euro": 2.80},
        ],
        "gaz_daily": [
            {"date": "2026-11-15", "m3": 3.2, "kwh": 34.5, "euro": 3.90},
        ],
        "weather": {"items": [{"temperature": 11.4}]},
        "tempo": {"items": [{"couleur": "BLEU"}, {"couleur": "BLANC"}]},
        "ecowatt": {"signals": [{"dvalue": 1}]},
        "billing": {
            "accord_commercial": {"soldeReel": 0.0, "nextBillDate": "2026-12-01"},
            "mens_sans_surprise": {"elecAmount": 90.0, "gazAmount": 50.0, "estimateImpact": -42.5, "nbEcheanciesChangeables": "3"},
            "compte_client": {"paymentsHistory": [{"montant": 140.0, "datePiece": "2026-11-05"}]},
        },
    }
    by_key = {d.key: d for d in sensor.SENSOR_DESCRIPTIONS}
    assert by_key["elec_daily_conso"].value_fn(data) == pytest.approx(14.0)
    assert by_key["gaz_daily_kwh"].value_fn(data) == pytest.approx(34.5)
    assert by_key["ext_temperature"].value_fn(data) == pytest.approx(11.4)
    assert by_key["tempo_today"].value_fn(data) == "BLEU"
    assert by_key["tempo_tomorrow"].value_fn(data) == "BLANC"
    assert by_key["ecowatt_today"].value_fn(data) == 1
    assert by_key["account_mensualite"].value_fn(data) == pytest.approx(140.0)
    assert by_key["account_regularisation_estimee"].value_fn(data) == pytest.approx(-42.5)
    assert by_key["account_echeances_restantes"].value_fn(data) == 3

    b_by_key = {d.key: d for d in binary_sensor.BINARY_DESCRIPTIONS}
    assert b_by_key["elec_communicant"].value_fn(data) is True
    assert b_by_key["gaz_communicant"].value_fn(data) is False


def test_statistics_dedup_and_cumulative() -> None:
    records = [
        {"day": "2026-11-14", "kwh": 10.0},
        {"day": "2026-11-14", "kwh": 12.0},  # duplicate overrides
        {"day": "2026-11-15", "kwh": 8.0},
    ]
    series = statistics.build_cumulative_series(records, value_key="kwh", initial_sum=100.0)
    assert len(series) == 2
    assert series[0]["start"] == datetime(2026, 11, 14, 0, 0, tzinfo=timezone.utc)
    assert series[0]["sum"] == pytest.approx(112.0)
    assert series[1]["sum"] == pytest.approx(120.0)


def test_diagnostics_redaction() -> None:
    redacted = diagnostics.async_redact_data(
        {"access_token": "secret", "pdl": "123456", "ville": "PARIS"},
        diagnostics.TO_REDACT,
    )
    assert redacted["access_token"] == "**REDACTED**"
    assert redacted["pdl"] == "**REDACTED**"
    assert redacted["ville"] == "PARIS"


def test_build_daily_tempo_costs_and_sensor_attrs() -> None:
    elec_daily = [
        {"date": "2026-12-10", "label": "10/12", "kwh": 15.0, "euro": 3.10},
        {"date": "2026-12-11", "label": "11/12", "kwh": 18.0, "euro": 3.90},
    ]
    consumptions_v2 = {
        "items": [
            {
                "date": "2026-12-11",
                "kwh": 18.2,
                "totalCost": 4.52,
                "energyCost": 3.94,
                "subscriptionCost": 0.58,
                "tempoColor": "ROUGE",
                "tariffBreakdowns": [{"code": "ROUGE_HP", "kwh": 12.0, "cost": 3.10}],
            }
        ]
    }
    tempo = {
        "items": [
            {"dateApplication": "2026-12-10", "couleur": "BLEU"},
            {"dateApplication": "2026-12-11", "couleur": "ROUGE"},
        ]
    }
    costs = coordinator.build_daily_tempo_costs(elec_daily, consumptions_v2, tempo)
    assert len(costs) == 2
    assert costs[0]["date"] == "2026-12-10"
    assert costs[0]["tempo_color"] == "BLEU"
    assert costs[0]["total_cost_eur"] == pytest.approx(3.10)

    assert costs[1]["date"] == "2026-12-11"
    assert costs[1]["tempo_color"] == "ROUGE"
    assert costs[1]["total_cost_eur"] == pytest.approx(4.52)
    assert costs[1]["subscription_cost_eur"] == pytest.approx(0.58)
    assert costs[1]["energy_cost_eur"] == pytest.approx(3.94)
    assert len(costs[1]["tariffs"]) == 1

    by_key = {d.key: d for d in sensor.SENSOR_DESCRIPTIONS}
    data = {"summary": {"has_elec": True}, "elec_daily": elec_daily, "elec_daily_costs": costs}
    assert by_key["elec_daily_cost"].value_fn(data) == pytest.approx(4.52)
    attrs = by_key["elec_daily_cost"].attrs_fn(data)
    assert attrs["tempo_color"] == "ROUGE"
    assert attrs["subscription_cost_eur"] == pytest.approx(0.58)
    assert attrs["energy_cost_eur"] == pytest.approx(3.94)
    assert len(attrs["daily_history"]) == 2


def test_oauth_url_and_refresh_omit_scope_and_403_includes_body() -> None:
    import asyncio
    from urllib.parse import parse_qs, urlparse

    class _FakeResp:
        def __init__(self, status: int, body: str) -> None:
            self.status = status
            self._body = body

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def text(self) -> str:
            return self._body

    class _FakeSession:
        def __init__(self) -> None:
            self.last_post_data: dict[str, Any] | None = None

        def post(self, url: str, *, headers: Any = None, data: Any = None, timeout: Any = None) -> _FakeResp:
            self.last_post_data = data
            return _FakeResp(
                200,
                json.dumps({"access_token": "tok2", "refresh_token": "ref2", "expires_in": 3600, "scope": "edf_default"}),
            )

        def request(self, method: str, url: str, **kwargs: Any) -> _FakeResp:
            return _FakeResp(403, '{"error":"access_denied","message":"missing_acl"}')

    session = _FakeSession()
    client = edf_api.EdfApiClient(session, access_token="tok1", refresh_token="ref1", token_expires_at=0.0)

    url = client.build_authorize_url("st1", "chal1")
    qs = parse_qs(urlparse(url).query)
    assert "scope" not in qs
    assert qs["client_id"] == ["EDFETMOI_Android"]

    tokens = asyncio.run(client.async_refresh_tokens())
    assert tokens["access_token"] == "tok2"
    assert session.last_post_data is not None
    assert "scope" not in session.last_post_data

    with pytest.raises(edf_api.EdfEndpointUnauthorized) as exc_info:
        asyncio.run(client.async_get_individu_trade_agreements())
    assert "403" in str(exc_info.value)
    assert "missing_acl" in str(exc_info.value)

