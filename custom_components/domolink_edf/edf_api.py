"""Async API Client for EDF Particuliers (OAuth2 PKCE + Edelia JSON + PSC XML + AROM)."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import hashlib
import json
import logging
import re
import secrets
import ssl
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

import aiohttp

from .const import (
    EDF_AROM_BASE_URL,
    EDF_CLIENT_BASIC_AUTH,
    EDF_CLIENT_ID,
    EDF_EDELIA_BASE_URL,
    EDF_HTTP_HEADER_LIMIT,
    EDF_OAUTH_AUTHORIZE_URL,
    EDF_OAUTH_TOKEN_URL,
    EDF_PSC_BASE_URL,
    EDF_REDIRECT_URI,
    EDF_SCOPES,
    EDF_SITECP_BASE_URL,
    EDF_USER_AGENT,
    PATH_AROM_EFFACEMENT,
    PATH_AROM_SAISONS,
    PATH_AROM_TARIFS_OFFRES,
    PATH_EDELIA_CONSUMPTIONS_V2,
    PATH_EDELIA_DAILY_STICKERS,
    PATH_EDELIA_DAILY_WEATHERS,
    PATH_EDELIA_GAS_INDEXES,
    PATH_EDELIA_LAST_LOAD_CURVE,
    PATH_EDELIA_MONTHLY_GAS,
    PATH_EDELIA_PROFILE,
    PATH_EDELIA_SUBSCRIPTIONS_STATUS,
    PATH_EDELIA_TARIFF_BREAKDOWNS,
    PATH_EDELIA_USAGE_BREAKDOWNS,
    PATH_EDELIA_YEARLY_ELEC_CMP,
    PATH_EDELIA_YEARLY_GAS_CMP,
    PATH_INDIVIDU_TRADE_AGREEMENTS,
    PATH_PSC_LIRE_COMPTES_TP,
    PATH_PSC_RECUPERER_DOCS_LISTX,
    PATH_PSC_VISUALISER_ACCORD,
    PATH_PSC_VISUALISER_CALENDRIER_PAIEMENT,
    PATH_PSC_VISUALISER_COMPTE_CLIENT,
    PATH_PSC_VISUALISER_MENS_SANS_SURPRISE,
    PATH_SITECP_ECOGAZ,
    PATH_SITECP_ECOWATT,
)

_LOGGER = logging.getLogger(__name__)


class EdfApiError(Exception):
    """Generic EDF API error."""


class EdfAuthError(EdfApiError):
    """Authentication or authorization failure."""


class EdfEndpointUnauthorized(EdfApiError):
    """Endpoint-specific 403 Unauthorized (gateway/ACL restriction, token still valid)."""


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a compliant OAuth2 PKCE (code_verifier, code_challenge) pair."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def parse_oauth_callback(raw_input: str) -> tuple[str, str | None]:
    """Extract (code, state) from an EDF OAuth callback URL, browser console log line, or raw code."""
    text = (raw_input or "").strip()
    if not text:
        raise EdfAuthError("Empty OAuth callback input")

    # Handle full browser console messages, e.g.:
    # "Failed to launch 'edfetmoiauth:/oauthcallback?code=...&state=...' because the scheme..."
    match_url = re.search(r"edfetmoiauth:/+oauthcallback\?([^\s'\"<>]+)", text, re.IGNORECASE)
    if match_url:
        qs = parse_qs(match_url.group(1))
        code = (qs.get("code") or [""])[0].strip()
        state = (qs.get("state") or [None])[0]
        if not code:
            raise EdfAuthError("Authorization code missing in callback URL")
        return code, state

    if "code=" in text or "://" in text or ":/" in text:
        query = text.split("?", 1)[1] if "?" in text else text
        # Strip trailing browser log text after quotes or whitespace if pasted
        query = re.split(r"[\s'\"<>]", query, maxsplit=1)[0]
        qs = parse_qs(query)
        code = (qs.get("code") or [""])[0].strip()
        state = (qs.get("state") or [None])[0]
        if not code:
            raise EdfAuthError("Authorization code missing in callback URL")
        return code, state

    return text, None


def safe_float(val: Any) -> float | None:
    """Safely convert French/English numeric strings or numbers to float."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val).strip().replace(" ", "").replace(",", "."))
    except (ValueError, TypeError):
        return None


def extract_id_token_claims(id_token: str | None) -> dict[str, Any]:
    """Decode JWT payload claims without signature verification (local metadata extraction)."""
    if not id_token or "." not in id_token:
        return {}
    try:
        payload_b64 = id_token.split(".")[1]
        payload_b64 += "=" * ((4 - len(payload_b64) % 4) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        return claims if isinstance(claims, dict) else {}
    except Exception:
        return {}


def _build_ssl_context() -> ssl.SSLContext | bool:
    """Build SSL context using certifi CA bundle (safe to run in executor)."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return True


def create_edf_aiohttp_session(
    ssl_ctx: ssl.SSLContext | bool | None = None,
) -> aiohttp.ClientSession:
    """Create an aiohttp session supporting EDF's oversized HTTP headers."""
    if ssl_ctx is None:
        try:
            from homeassistant.util.ssl import get_default_context

            ssl_ctx = get_default_context()
        except Exception:
            ssl_ctx = _build_ssl_context()

    connector = aiohttp.TCPConnector(ssl=ssl_ctx)
    return aiohttp.ClientSession(
        connector=connector,
        cookie_jar=aiohttp.DummyCookieJar(),
        max_line_size=EDF_HTTP_HEADER_LIMIT,
        max_field_size=EDF_HTTP_HEADER_LIMIT,
    )


async def async_create_edf_aiohttp_session(hass: Any = None) -> aiohttp.ClientSession:
    """Asynchronously create an aiohttp session without blocking the HA event loop."""
    ssl_ctx: ssl.SSLContext | bool | None = None
    try:
        from homeassistant.util.ssl import get_default_context

        ssl_ctx = get_default_context()
    except Exception:
        if hass is not None and hasattr(hass, "async_add_executor_job"):
            ssl_ctx = await hass.async_add_executor_job(_build_ssl_context)
        else:
            ssl_ctx = _build_ssl_context()
    return create_edf_aiohttp_session(ssl_ctx=ssl_ctx)


def _strip_ns(tag: str) -> str:
    """Return local XML tag name without namespace URI."""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _xml_find_text(root: ET.Element, *names: str) -> str | None:
    """Find the first matching XML element text regardless of namespace."""
    targets = set(names)
    for elem in root.iter():
        if _strip_ns(elem.tag) in targets and elem.text is not None:
            text = elem.text.strip()
            if text != "":
                return text
    return None


def _xml_find_all(root: ET.Element, local_name: str) -> list[ET.Element]:
    """Find all XML elements matching local tag name regardless of namespace."""
    return [elem for elem in root.iter() if _strip_ns(elem.tag) == local_name]


def parse_psc_lire_comptes_tp(xml_text: str) -> dict[str, Any]:
    """Parse PostLireComptesTpParBpResponse XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise EdfApiError(f"Invalid PSC lireComptesTP XML: {err}") from err

    code_retour = _xml_find_text(root, "codeRetour")
    comptes: list[dict[str, Any]] = []
    for node in _xml_find_all(root, "compteTP"):
        montant = safe_float(_xml_find_text(node, "montant"))
        comptes.append({"montant": montant})

    balance = comptes[0]["montant"] if comptes else safe_float(_xml_find_text(root, "montant"))
    return {
        "statusCode": code_retour or "",
        "balance": balance,
        "comptes": comptes,
    }


def parse_psc_visualiser_accord_commercial(xml_text: str) -> dict[str, Any]:
    """Parse PostNewVisualiserAccordCommercialResponse XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise EdfApiError(f"Invalid PSC visualiserAccordCommercial XML: {err}") from err

    solde_reel = safe_float(_xml_find_text(root, "soldeReel", "solde"))
    next_bill_date = _xml_find_text(root, "nextBillDate", "dateProchaineFacture")
    billing_periodicity = _xml_find_text(root, "billingPeriodicity", "periodiciteFacturation")
    extended_num = _xml_find_text(root, "extendedNum", "numeroAccordCommercial")
    status_code = _xml_find_text(root, "codeRetour", "statusCode")

    return {
        "statusCode": status_code or "",
        "soldeReel": solde_reel,
        "nextBillDate": next_bill_date,
        "billingPeriodicity": billing_periodicity,
        "extendedNum": extended_num,
    }


def parse_psc_visualiser_compte_client(xml_text: str) -> dict[str, Any]:
    """Parse PostVisualiserCompteClientResponse XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise EdfApiError(f"Invalid PSC visualiserCompteClient XML: {err}") from err

    payments: list[dict[str, Any]] = []
    for node in _xml_find_all(root, "historiquePaiement",):
        payments.append(
            {
                "datePiece": _xml_find_text(node, "datePiece"),
                "montant": safe_float(_xml_find_text(node, "montant")),
                "typePiece": _xml_find_text(node, "typePiece"),
            }
        )
    if not payments:
        for node in _xml_find_all(root, "piece"):
            payments.append(
                {
                    "datePiece": _xml_find_text(node, "datePiece"),
                    "montant": safe_float(_xml_find_text(node, "montant")),
                    "typePiece": _xml_find_text(node, "typePiece"),
                }
            )

    return {
        "codeEtatService": _xml_find_text(root, "codeEtatService") or "",
        "paymentsHistory": payments,
    }


def parse_psc_mens_sans_surprise(xml_text: str) -> dict[str, Any]:
    """Parse PostVisualiserInformationsMensSansSurpriseResponse XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise EdfApiError(f"Invalid PSC mensSansSurprise XML: {err}") from err

    elec_amount = safe_float(_xml_find_text(root, "elecAmount", "montantElec"))
    gaz_amount = safe_float(_xml_find_text(root, "gazAmount", "montantGaz"))
    estimated_amount = safe_float(_xml_find_text(root, "estimatedAmount", "montantEstime"))
    estimate_impact = safe_float(_xml_find_text(root, "estimateImpact", "impactEstime"))
    previous_amount = safe_float(_xml_find_text(root, "previousAmount", "montantPrecedent"))
    amount_adjust = safe_float(_xml_find_text(root, "amountAdjust", "montantAjustement"))
    next_bill_date = _xml_find_text(root, "nextBillDate", "dateProchaineFacture")
    nb_echeances = _xml_find_text(root, "nbEcheanciesChangeables", "nbEcheancesRestantes")

    return {
        "statusCode": _xml_find_text(root, "statusCode", "codeRetour") or "",
        "elecAmount": elec_amount,
        "gazAmount": gaz_amount,
        "estimatedAmount": estimated_amount,
        "estimateImpact": estimate_impact,
        "previousAmount": previous_amount,
        "amountAdjust": amount_adjust,
        "nextBillDate": next_bill_date,
        "nbEcheanciesChangeables": nb_echeances,
    }


def parse_psc_calendrier_paiement(xml_text: str) -> dict[str, Any]:
    """Parse PostVisualiserCalendrierPaiementResponse XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise EdfApiError(f"Invalid PSC calendrierPaiement XML: {err}") from err

    echeances: list[dict[str, Any]] = []
    for node in _xml_find_all(root, "echeance"):
        echeances.append(
            {
                "date": _xml_find_text(node, "dateEcheance", "date"),
                "montant": safe_float(_xml_find_text(node, "montant", "montantEcheance")),
                "statut": _xml_find_text(node, "statut", "etat"),
            }
        )
    return {"echeances": echeances}


class EdfApiClient:
    """Asynchronous client for EDF Particuliers mobile APIs."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        access_token: str | None = None,
        refresh_token: str | None = None,
        id_token: str | None = None,
        token_expires_at: float = 0.0,
        on_tokens_refreshed: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._session = session
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.id_token = id_token
        self.token_expires_at = float(token_expires_at or 0.0)
        self._on_token_refresh = on_tokens_refreshed
        self._refresh_lock = asyncio.Lock()

    def build_authorize_url(self, state: str, code_challenge: str) -> str:
        """Build the EDF OAuth2 PKCE authorization URL."""
        params = {
            "response_type": "code",
            "client_id": EDF_CLIENT_ID,
            "redirect_uri": EDF_REDIRECT_URI,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if EDF_SCOPES:
            params["scope"] = EDF_SCOPES
        return f"{EDF_OAUTH_AUTHORIZE_URL}?{urlencode(params)}"

    def _apply_token_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Store returned OAuth2 tokens and compute expiry timestamp."""
        access = payload.get("access_token")
        if not access:
            raise EdfAuthError("Missing access_token in EDF OAuth response")
        self.access_token = str(access)
        if payload.get("refresh_token"):
            self.refresh_token = str(payload["refresh_token"])
        if payload.get("id_token"):
            self.id_token = str(payload["id_token"])
        if payload.get("scope"):
            _LOGGER.debug("EDF OAuth granted scopes: %s", payload["scope"])
        expires_in = int(payload.get("expires_in") or 3600)
        self.token_expires_at = time.time() + max(60, expires_in - 60)
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "id_token": self.id_token,
            "token_expires_at": self.token_expires_at,
        }

    async def async_exchange_code(self, code: str, code_verifier: str) -> dict[str, Any]:
        """Exchange an OAuth2 authorization code + PKCE verifier for tokens."""
        headers = {
            "Authorization": EDF_CLIENT_BASIC_AUTH,
            "User-Agent": EDF_USER_AGENT,
            "Accept-Language": "fr-FR",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": EDF_REDIRECT_URI,
            "client_id": EDF_CLIENT_ID,
            "code_verifier": code_verifier,
        }
        try:
            async with self._session.post(
                EDF_OAUTH_TOKEN_URL,
                headers=headers,
                data=data,
                timeout=aiohttp.ClientTimeout(total=25),
            ) as resp:
                text = await resp.text()
                if resp.status in (400, 401, 403):
                    raise EdfAuthError(f"OAuth code exchange failed ({resp.status}): {text[:300]}")
                if resp.status >= 400:
                    raise EdfApiError(f"OAuth token endpoint error {resp.status}: {text[:300]}")
                payload = json.loads(text)
        except aiohttp.ClientError as err:
            raise EdfApiError(f"Network error during EDF OAuth code exchange: {err}") from err

        return self._apply_token_payload(payload)

    async def async_refresh_tokens(self) -> dict[str, Any]:
        """Silently refresh OAuth2 tokens using refresh_token (serialized with lock)."""
        if not self.refresh_token:
            raise EdfAuthError("No EDF refresh_token available")

        async with self._refresh_lock:
            if self.access_token and time.time() < self.token_expires_at - 30:
                return {
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "id_token": self.id_token,
                    "token_expires_at": self.token_expires_at,
                }

            headers = {
                "Authorization": EDF_CLIENT_BASIC_AUTH,
                "User-Agent": EDF_USER_AGENT,
                "Accept-Language": "fr-FR",
                "Content-Type": "application/x-www-form-urlencoded",
            }
            data = {
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
            }
            try:
                async with self._session.post(
                    EDF_OAUTH_TOKEN_URL,
                    headers=headers,
                    data=data,
                    timeout=aiohttp.ClientTimeout(total=25),
                ) as resp:
                    text = await resp.text()
                    if resp.status in (400, 401, 403):
                        raise EdfAuthError(f"EDF token refresh failed ({resp.status}): {text[:300]}")
                    if resp.status >= 400:
                        raise EdfApiError(f"EDF token refresh error {resp.status}: {text[:300]}")
                    payload = json.loads(text)
            except aiohttp.ClientError as err:
                raise EdfApiError(f"Network error during EDF token refresh: {err}") from err

            tokens = self._apply_token_payload(payload)
            if self._on_token_refresh is not None:
                await self._on_token_refresh(tokens)
            return tokens

    async def async_ensure_valid_token(self) -> None:
        """Refresh access_token proactively if expired or near expiry."""
        if not self.access_token or time.time() >= self.token_expires_at:
            await self.async_refresh_tokens()

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        data: Any = None,
        authenticated: bool = True,
        retry_on_401: bool = True,
    ) -> tuple[int, str]:
        """Execute an HTTP request with automatic 401 token refresh."""
        if authenticated:
            await self.async_ensure_valid_token()

        req_headers: dict[str, str] = {
            "User-Agent": EDF_USER_AGENT,
            "Accept-Language": "fr-FR",
        }
        if authenticated and self.access_token:
            req_headers["Authorization"] = f"Bearer {self.access_token}"
        if headers:
            req_headers.update(headers)

        try:
            async with self._session.request(
                method,
                url,
                headers=req_headers,
                params=params,
                json=json_body,
                data=data,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                text = await resp.text()
                if resp.status == 401 and authenticated and retry_on_401 and self.refresh_token:
                    await self.async_refresh_tokens()
                    return await self._request(
                        method,
                        url,
                        headers=headers,
                        params=params,
                        json_body=json_body,
                        data=data,
                        authenticated=authenticated,
                        retry_on_401=False,
                    )
                if resp.status == 401:
                    raise EdfAuthError(f"EDF unauthorized (401) on {url}")
                if resp.status == 403:
                    detail = f": {text[:250]}" if text.strip() else ""
                    raise EdfEndpointUnauthorized(f"EDF forbidden (403) on {url}{detail}")
                if resp.status >= 400:
                    raise EdfApiError(f"EDF HTTP {resp.status} on {url}: {text[:250]}")
                return resp.status, text
        except aiohttp.ClientError as err:
            raise EdfApiError(f"Network error calling {url}: {err}") from err

    async def _get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        authenticated: bool = True,
    ) -> Any:
        _, text = await self._request(
            "GET",
            url,
            headers={"Accept": "application/json", **(headers or {})},
            params=params,
            authenticated=authenticated,
        )
        if not text.strip():
            return {}
        return json.loads(text)

    async def _post_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        authenticated: bool = True,
    ) -> Any:
        _, text = await self._request(
            "POST",
            url,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                **(headers or {}),
            },
            json_body=json_body,
            authenticated=authenticated,
        )
        if not text.strip():
            return {}
        return json.loads(text)

    # -------------------------------------------------------------------------
    # 1. Trade Agreements / Individu Discovery (Digital/PSC JSON)
    # -------------------------------------------------------------------------
    async def async_get_individu_trade_agreements(self) -> dict[str, Any]:
        """Fetch customer Business Partners and Trade Agreements."""
        url = f"{EDF_PSC_BASE_URL}{PATH_INDIVIDU_TRADE_AGREEMENTS}"
        res = await self._get_json(url)
        return res if isinstance(res, dict) else {}

    # -------------------------------------------------------------------------
    # 2. Edelia Endpoints (JSON — Consumption, Load Curve, Weather, Breakdowns)
    # -------------------------------------------------------------------------
    def _edelia_headers(self, bp: str, acc_co: str) -> dict[str, str]:
        return {
            "person-ext-id": str(bp),
            "site-ext-id": str(acc_co),
            "Connection": "close",
        }

    async def async_get_edelia_profile(self, bp: str, acc_co: str) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_PROFILE}"
        res = await self._get_json(url, headers=self._edelia_headers(bp, acc_co))
        return res if isinstance(res, dict) else {}

    async def async_get_edelia_subscriptions_status(self, bp: str, acc_co: str) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_SUBSCRIPTIONS_STATUS}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={"timeStamp": int(time.time() * 1000)},
        )
        return res if isinstance(res, dict) else {}

    async def async_get_daily_stickers(
        self, bp: str, acc_co: str, fluid: str, begin_date: str, end_date: str
    ) -> list[dict[str, Any]]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_DAILY_STICKERS}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={"fluid": fluid, "beginDate": begin_date, "endDate": end_date},
        )
        if isinstance(res, list):
            return res
        if isinstance(res, dict):
            return res.get("items") or res.get("dailyStickers") or []
        return []

    async def async_get_daily_consumptions_v2(
        self, bp: str, acc_co: str, begin_date: str, end_date: str, fluid: str = "ELEC"
    ) -> dict[str, Any]:
        """Fetch detailed daily consumptions & costs (incl. subscription/Tempo) from Edelia v2."""
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_CONSUMPTIONS_V2}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={
                "fluid": fluid,
                "step": "DAY",
                "beginDate": begin_date,
                "endDate": end_date,
            },
        )
        if isinstance(res, list):
            return {"items": res}
        return res if isinstance(res, dict) else {}

    async def async_post_last_load_curve(
        self, bp: str, acc_co: str, begin_date: str, end_date: str
    ) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_LAST_LOAD_CURVE}"
        res = await self._post_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            json_body={"beginDate": begin_date, "endDate": end_date},
        )
        return res if isinstance(res, dict) else {}

    async def async_get_elec_tariff_breakdowns(
        self, bp: str, acc_co: str, begin_date: str, end_date: str
    ) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_TARIFF_BREAKDOWNS}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={"beginDate": begin_date, "endDate": end_date},
        )
        return res if isinstance(res, dict) else {"items": res} if isinstance(res, list) else {}

    async def async_get_usage_breakdowns(
        self, bp: str, acc_co: str, energy: str = "ELEC"
    ) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_USAGE_BREAKDOWNS}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={"energy": energy},
        )
        return res if isinstance(res, dict) else {}

    async def async_get_daily_weathers(
        self, bp: str, acc_co: str, begin_day: str, end_day: str
    ) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_DAILY_WEATHERS}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={"beginDay": begin_day, "endDay": end_day, "accordContractId": acc_co},
        )
        return res if isinstance(res, dict) else {"items": res} if isinstance(res, list) else {}

    async def async_get_gas_indexes(
        self, bp: str, acc_co: str, begin_date: str, end_date: str
    ) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_GAS_INDEXES}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={"beginDate": begin_date, "endDate": end_date, "types": "RELEVE,ESTIME"},
        )
        return res if isinstance(res, dict) else {"items": res} if isinstance(res, list) else {}

    async def async_get_monthly_gas_consumptions(
        self, bp: str, acc_co: str, begin_month: str, end_month: str
    ) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_MONTHLY_GAS}"
        res = await self._get_json(
            url,
            headers=self._edelia_headers(bp, acc_co),
            params={"beginMonth": begin_month, "endMonth": end_month, "accordContractId": acc_co},
        )
        return res if isinstance(res, dict) else {"items": res} if isinstance(res, list) else {}

    async def async_get_yearly_elec_comparisons(self, bp: str, acc_co: str) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_YEARLY_ELEC_CMP}"
        res = await self._get_json(url, headers=self._edelia_headers(bp, acc_co))
        return res if isinstance(res, dict) else {}

    async def async_get_yearly_gas_comparisons(self, bp: str, acc_co: str) -> dict[str, Any]:
        url = f"{EDF_EDELIA_BASE_URL}{PATH_EDELIA_YEARLY_GAS_CMP}"
        res = await self._get_json(url, headers=self._edelia_headers(bp, acc_co))
        return res if isinstance(res, dict) else {}

    # -------------------------------------------------------------------------
    # 3. PSC Endpoints (XML — Billing, Balance, Mensualisation Sans Surprise)
    # -------------------------------------------------------------------------
    async def _post_psc_xml(self, path: str, xml_body: str) -> str:
        url = f"{EDF_PSC_BASE_URL}{path}"
        _, text = await self._request(
            "POST",
            url,
            headers={"Accept": "*/*", "Content-Type": "text/xml; charset=utf-8"},
            data=xml_body.encode("utf-8"),
        )
        return text

    async def async_psc_lire_comptes_tp(self, bp: str) -> dict[str, Any]:
        token = xml_escape(self.access_token or "")
        bp_esc = xml_escape(str(bp))
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<msgRequete xmlns="http://www.edf.fr/commerce/passerelle/internaute/lireComptesTPparBP/service/v2">'
            f"<enteteEntree><jeton>{token}</jeton></enteteEntree>"
            f"<corpsEntree><NumeroBP>{bp_esc}</NumeroBP></corpsEntree>"
            "</msgRequete>"
        )
        text = await self._post_psc_xml(PATH_PSC_LIRE_COMPTES_TP, xml_body)
        return parse_psc_lire_comptes_tp(text)

    async def async_psc_visualiser_accord_commercial(self, bp: str, acc_co: str) -> dict[str, Any]:
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<tns:visualiserAccordCommercial_Request xmlns:tns="http://www.edf.fr/commerce/psc/0122/visualiserAccordCommercial/v4">'
            f"<applicationAppelante>{EDF_CLIENT_ID}</applicationAppelante>"
            f"<numeroAcc>{xml_escape(str(acc_co))}</numeroAcc>"
            f"<numeroBp>{xml_escape(str(bp))}</numeroBp>"
            "</tns:visualiserAccordCommercial_Request>"
        )
        text = await self._post_psc_xml(PATH_PSC_VISUALISER_ACCORD, xml_body)
        return parse_psc_visualiser_accord_commercial(text)

    async def async_psc_visualiser_compte_client(self, bp: str, acc_co: str) -> dict[str, Any]:
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<tns:visualiserCompteClient_Request xmlns:tns="http://www.edf.fr/commerce/psc/0208/visualiserCompteClient/v2">'
            "<applicationAppelante>EDFETMOI</applicationAppelante>"
            f"<situationUsage>{EDF_CLIENT_ID}</situationUsage>"
            f"<numeroBp>{xml_escape(str(bp))}</numeroBp>"
            f"<numeroCc>{xml_escape(str(acc_co))}</numeroCc>"
            "<anciennete>6</anciennete>"
            "<typePiece>ALL_RES</typePiece>"
            "</tns:visualiserCompteClient_Request>"
        )
        text = await self._post_psc_xml(PATH_PSC_VISUALISER_COMPTE_CLIENT, xml_body)
        return parse_psc_visualiser_compte_client(text)

    async def async_psc_visualiser_mens_sans_surprise(self, bp: str, acc_co: str) -> dict[str, Any]:
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ns1:visualiserInformationsMensSansSurprise_Request xmlns:ns1="http://www.edf.fr/psc/0270/visualiserInformationsMensSansSurprise/v2">'
            "<applicationAppelante>EDFETMOI</applicationAppelante>"
            f"<situationUsage>{EDF_CLIENT_ID}</situationUsage>"
            f"<numeroAcc>{xml_escape(str(acc_co))}</numeroAcc>"
            f"<numeroBP>{xml_escape(str(bp))}</numeroBP>"
            "</ns1:visualiserInformationsMensSansSurprise_Request>"
        )
        text = await self._post_psc_xml(PATH_PSC_VISUALISER_MENS_SANS_SURPRISE, xml_body)
        return parse_psc_mens_sans_surprise(text)

    async def async_psc_visualiser_calendrier_paiement(self, bp: str, acc_co: str) -> dict[str, Any]:
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<tns:visualiserCalendrierPaiement_Request xmlns:tns="http://www.edf.fr/commerce/psc/0140/visualiserCalendrierPaiement/v1">'
            "<visualiserCalendrierPaiement>"
            f"<numeroBp>{xml_escape(str(bp))}</numeroBp>"
            f"<numeroAcc>{xml_escape(str(acc_co))}</numeroAcc>"
            "</visualiserCalendrierPaiement>"
            "</tns:visualiserCalendrierPaiement_Request>"
        )
        text = await self._post_psc_xml(PATH_PSC_VISUALISER_CALENDRIER_PAIEMENT, xml_body)
        return parse_psc_calendrier_paiement(text)

    async def async_psc_get_bills_list(self, acc_co: str) -> list[dict[str, Any]]:
        url = f"{EDF_PSC_BASE_URL}{PATH_PSC_RECUPERER_DOCS_LISTX}"
        res = await self._get_json(
            url,
            params={
                "id": "pscedfmoi",
                "Filter": "D5ANS",
                "accordco": str(acc_co),
                "DMin": "2",
                "DN": "160",
                "TypeDocument": "Facture",
            },
        )
        if isinstance(res, list):
            return res
        if isinstance(res, dict):
            return res.get("documents") or res.get("items") or res.get("factures") or []
        return []

    # -------------------------------------------------------------------------
    # 4. AROM & SiteCP Endpoints (JSON — Tempo, EJP, Tarifs, Ecowatt, Ecogaz)
    # -------------------------------------------------------------------------
    async def async_get_effacement_calendar(
        self, option: str = "EFFACEMENT_TEMPO"
    ) -> dict[str, Any]:
        url = f"{EDF_AROM_BASE_URL}{PATH_AROM_EFFACEMENT}"
        res = await self._get_json(url, params={"option": option}, authenticated=False)
        return res if isinstance(res, dict) else {"items": res} if isinstance(res, list) else {}

    async def async_get_arom_saisons(self) -> dict[str, Any]:
        url = f"{EDF_AROM_BASE_URL}{PATH_AROM_SAISONS}"
        res = await self._get_json(url, authenticated=False)
        return res if isinstance(res, dict) else {"items": res} if isinstance(res, list) else {}

    async def async_get_arom_tarifs_offres(self) -> dict[str, Any]:
        url = f"{EDF_AROM_BASE_URL}{PATH_AROM_TARIFS_OFFRES}"
        res = await self._get_json(
            url,
            headers={
                "Content-Type": "application/json",
                "Situation-Usage": "EDF_ET_MOI_MONOFFRE",
            },
            authenticated=True,
        )
        return res if isinstance(res, dict) else {}

    async def async_get_ecowatt_signals(self) -> dict[str, Any]:
        url = f"{EDF_SITECP_BASE_URL}{PATH_SITECP_ECOWATT}"
        res = await self._get_json(url, authenticated=False)
        return res if isinstance(res, dict) else {"signals": res} if isinstance(res, list) else {}

    async def async_get_ecogaz_signals(self) -> dict[str, Any]:
        url = f"{EDF_SITECP_BASE_URL}{PATH_SITECP_ECOGAZ}"
        res = await self._get_json(url, authenticated=False)
        return res if isinstance(res, dict) else {"signals": res} if isinstance(res, list) else {}
