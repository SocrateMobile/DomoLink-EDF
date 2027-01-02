"""Config Flow for DomoLink EDF Électricité & Gaz."""
from __future__ import annotations

import logging
import secrets
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import (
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
    CONF_SHOW_SIDEBAR_PANEL,
    CONF_TOKEN_EXPIRES_AT,
    CONF_USERNAME,
    CONF_ZLINKY_DEVICE_PREFIX,
    CONF_ZLINKY_ENABLED,
    DOMAIN,
    ZLINKY_SENSOR_KEYS,
)
from .edf_api import (
    EdfApiClient,
    EdfApiError,
    EdfAuthError,
    EdfEndpointUnauthorized,
    create_edf_aiohttp_session,
    extract_id_token_claims,
    generate_pkce_pair,
    parse_oauth_callback,
)
from .zlinky import detect_and_resolve_zlinky

_LOGGER = logging.getLogger(__name__)


class EdfConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for DomoLink EDF Électricité & Gaz."""

    VERSION = 1

    def __init__(self) -> None:
        self._state: str = secrets.token_urlsafe(24)
        self._code_verifier: str = ""
        self._code_challenge: str = ""
        self._auth_url: str = ""
        self._import_history: bool = True
        self._tokens: dict[str, Any] = {}
        self._contracts_choices: dict[str, dict[str, Any]] = {}
        self._manual_username: str = "client@edf.fr"
        self._manual_hints: dict[str, str] = {}
        self._client: EdfApiClient | None = None
        self._session: aiohttp.ClientSession | None = None
        self._reauth_entry: config_entries.ConfigEntry | None = None

    def _get_client(self) -> EdfApiClient:
        if self._session is None or self._session.closed:
            self._session = create_edf_aiohttp_session()
            self._client = EdfApiClient(self._session)
        elif self._client is None:
            self._client = EdfApiClient(self._session)
        return self._client

    def _ensure_pkce(self) -> str:
        if not self._code_verifier:
            self._code_verifier, self._code_challenge = generate_pkce_pair()
            self._auth_url = self._get_client().build_authorize_url(
                self._state, self._code_challenge
            )
        return self._auth_url

    async def _async_close_session(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
        self._client = None

    @callback
    def async_remove(self) -> None:
        """Close temporary HTTP session if the config flow is abandoned."""
        if self._session is not None and not self._session.closed:
            if getattr(self, "hass", None) is not None:
                self.hass.async_create_task(self._async_close_session())

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 1: OAuth2 PKCE login via EDF authorize URL and callback paste."""
        errors: dict[str, str] = {}
        auth_url = self._ensure_pkce()

        if user_input is not None:
            self._import_history = bool(user_input.get(CONF_IMPORT_HISTORY, True))
            raw_callback = str(user_input.get("callback_url") or "")
            client = self._get_client()

            try:
                code, ret_state = parse_oauth_callback(raw_callback)
                if ret_state and ret_state != self._state:
                    raise EdfAuthError("OAuth state mismatch")
                self._tokens = await client.async_exchange_code(code, self._code_verifier)
            except EdfAuthError as err:
                _LOGGER.warning("EDF OAuth authentication failed: %s", err)
                errors["base"] = "invalid_auth"
            except EdfApiError as err:
                _LOGGER.warning("EDF OAuth API error: %s", err)
                errors["base"] = "cannot_connect"
            except Exception as err:
                _LOGGER.exception("Unexpected EDF OAuth error: %s", err)
                errors["base"] = "unknown"
            else:
                return await self._async_after_tokens()

        schema = vol.Schema(
            {
                vol.Required("callback_url"): str,
                vol.Optional(CONF_IMPORT_HISTORY, default=True): bool,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            description_placeholders={"auth_url": auth_url},
            errors=errors,
        )

    async def _async_after_tokens(self) -> FlowResult:
        """Fetch EDF individu trade agreements and either finish or prompt contract selection."""
        client = self._get_client()
        claims = extract_id_token_claims(self._tokens.get("id_token"))
        username = str(claims.get("email") or claims.get("sub") or "client@edf.fr")

        if self._reauth_entry is not None:
            new_data = dict(self._reauth_entry.data)
            new_data.update(
                {
                    CONF_USERNAME: username,
                    CONF_ACCESS_TOKEN: self._tokens.get("access_token"),
                    CONF_REFRESH_TOKEN: self._tokens.get("refresh_token"),
                    CONF_ID_TOKEN: self._tokens.get("id_token"),
                    CONF_TOKEN_EXPIRES_AT: self._tokens.get("token_expires_at", 0.0),
                }
            )
            self.hass.config_entries.async_update_entry(self._reauth_entry, data=new_data)
            await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
            await self._async_close_session()
            return self.async_abort(reason="reauth_successful")

        try:
            individu = await client.async_get_individu_trade_agreements()
        except (EdfEndpointUnauthorized, EdfApiError) as err:
            _LOGGER.warning(
                "EDF automatic contract discovery unavailable (%s): %s — falling back to manual contract entry",
                type(err).__name__,
                err,
            )
            self._manual_username = username
            self._manual_hints = {
                CONF_REF_BP: str(
                    claims.get("bp")
                    or claims.get("ref_bp")
                    or claims.get("idBp")
                    or claims.get("id_personne")
                    or ""
                ).strip(),
                CONF_COMPTE_CONTRAT: str(
                    claims.get("compte_contrat")
                    or claims.get("accordCommercial")
                    or ""
                ).strip(),
                CONF_CODE_POSTAL: str(claims.get("postal_code") or claims.get("codePostal") or "").strip(),
            }
            return await self.async_step_manual_contract()

        root = individu.get("donneesRetour") or individu
        accords = (
            root.get("listeAccordCommercial")
            or root.get("accordsCommerciaux")
            or root.get("accordsCo")
            or []
        )
        if isinstance(accords, dict):
            accords = [accords]

        choices: dict[str, dict[str, Any]] = {}
        for acc in accords:
            if not isinstance(acc, dict):
                continue
            acc_id = str(acc.get("id") or acc.get("numeroAccordCommercial") or acc.get("numAcc") or "")
            if not acc_id:
                continue
            bp_obj = acc.get("bp") or acc.get("businessPartner") or {}
            bp_id = str(bp_obj.get("id") or bp_obj.get("numeroBp") or root.get("idBp") or "")
            addr = acc.get("adresse") or acc.get("address") or {}
            cp = str(addr.get("codePostal") or addr.get("cp") or "")
            ville = str(addr.get("ville") or addr.get("commune") or "")
            contrats = acc.get("contrats") or acc.get("contractList") or []
            energies = [
                str(c.get("energie") or c.get("typeEnergie") or c.get("type") or "").upper()
                for c in contrats
                if isinstance(c, dict)
            ]
            label = f"{acc_id} — {ville} ({cp}) [{' / '.join(energies) or 'EDF'}]"
            choices[acc_id] = {
                "label": label,
                "ref_bp": bp_id,
                "id_personne": bp_id,
                "compte_contrat": acc_id,
                "code_postal": cp,
                "ville": ville,
                "username": username,
            }

        if not choices:
            await self._async_close_session()
            return self.async_abort(reason="no_contracts")

        self._contracts_choices = choices
        if len(choices) == 1:
            only_cc = next(iter(choices))
            return await self._async_create_entry_for_contract(choices[only_cc])

        return await self.async_step_contract()

    async def async_step_contract(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 2: Select commercial agreement when multiple accounts exist."""
        if user_input is not None:
            selected_cc = user_input[CONF_COMPTE_CONTRAT]
            return await self._async_create_entry_for_contract(
                self._contracts_choices[selected_cc]
            )

        options_map = {cc: info["label"] for cc, info in self._contracts_choices.items()}
        schema = vol.Schema({vol.Required(CONF_COMPTE_CONTRAT): vol.In(options_map)})
        return self.async_show_form(step_id="contract", data_schema=schema)

    async def async_step_manual_contract(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Fallback step when api-particuliers.edf.com blocks auto-discovery with HTTP 403."""
        errors: dict[str, str] = {}

        if user_input is not None:
            ref_bp = str(user_input.get(CONF_REF_BP) or "").strip().replace(" ", "")
            cc = str(user_input.get(CONF_COMPTE_CONTRAT) or "").strip().replace(" ", "")
            cp = str(user_input.get(CONF_CODE_POSTAL) or "").strip()
            ville = str(user_input.get("ville") or "").strip()

            if not ref_bp or not cc:
                errors["base"] = "invalid_contract_ids"
            else:
                # Best-effort enrichment from Edelia profile (independent from api-particuliers.edf.com)
                try:
                    profile = await self._get_client().async_get_edelia_profile(ref_bp, cc)
                    if isinstance(profile, dict):
                        addr = profile.get("address") or profile.get("adresse") or {}
                        if isinstance(addr, dict):
                            cp = cp or str(addr.get("postalCode") or addr.get("codePostal") or "")
                            ville = ville or str(addr.get("city") or addr.get("ville") or "")
                except Exception as err:
                    _LOGGER.debug("Optional Edelia profile enrichment skipped during manual setup: %s", err)

                return await self._async_create_entry_for_contract(
                    {
                        "ref_bp": ref_bp,
                        "id_personne": ref_bp,
                        "compte_contrat": cc,
                        "code_postal": cp,
                        "ville": ville,
                        "username": self._manual_username,
                    }
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_REF_BP, default=self._manual_hints.get(CONF_REF_BP, "")): str,
                vol.Required(
                    CONF_COMPTE_CONTRAT,
                    default=self._manual_hints.get(CONF_COMPTE_CONTRAT, ""),
                ): str,
                vol.Optional(
                    CONF_CODE_POSTAL, default=self._manual_hints.get(CONF_CODE_POSTAL, "")
                ): str,
                vol.Optional("ville", default=""): str,
            }
        )
        return self.async_show_form(
            step_id="manual_contract",
            data_schema=schema,
            errors=errors,
        )

    async def _async_create_entry_for_contract(self, info: dict[str, Any]) -> FlowResult:
        """Create the ConfigEntry for the chosen EDF agreement."""
        cc = info["compte_contrat"]
        await self.async_set_unique_id(f"edf_{cc}")
        self._abort_if_unique_id_configured()

        data = {
            CONF_USERNAME: info.get("username") or "client@edf.fr",
            CONF_ACCESS_TOKEN: self._tokens.get("access_token"),
            CONF_REFRESH_TOKEN: self._tokens.get("refresh_token"),
            CONF_ID_TOKEN: self._tokens.get("id_token"),
            CONF_TOKEN_EXPIRES_AT: self._tokens.get("token_expires_at", 0.0),
            CONF_REF_BP: info["ref_bp"],
            CONF_ID_PERSONNE: info["id_personne"],
            CONF_COMPTE_CONTRAT: cc,
            CONF_CODE_POSTAL: info["code_postal"],
            CONF_IMPORT_HISTORY: self._import_history,
        }
        title = f"EDF {info['ville'] or cc} ({cc})"
        await self._async_close_session()
        return self.async_create_entry(title=title, data=data)

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Handle re-authentication when EDF refresh_token expires."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm re-authentication via OAuth2 PKCE."""
        errors: dict[str, str] = {}
        auth_url = self._ensure_pkce()

        if user_input is not None:
            raw_callback = str(user_input.get("callback_url") or "")
            client = self._get_client()
            try:
                code, ret_state = parse_oauth_callback(raw_callback)
                if ret_state and ret_state != self._state:
                    raise EdfAuthError("OAuth state mismatch")
                self._tokens = await client.async_exchange_code(code, self._code_verifier)
            except EdfAuthError as err:
                _LOGGER.warning("EDF OAuth reauth failed: %s", err)
                errors["base"] = "invalid_auth"
            except EdfApiError as err:
                _LOGGER.warning("EDF OAuth reauth API error: %s", err)
                errors["base"] = "cannot_connect"
            except Exception as err:
                _LOGGER.exception("Unexpected EDF OAuth reauth error: %s", err)
                errors["base"] = "unknown"
            else:
                return await self._async_after_tokens()

        schema = vol.Schema({vol.Required("callback_url"): str})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            description_placeholders={"auth_url": auth_url},
            errors=errors,
        )

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the options flow handler."""
        return EdfOptionsFlowHandler(config_entry)


class EdfOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle DomoLink EDF options (polling intervals & ZLinky_TIC sensors)."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage polling and ZLinky_TIC options."""
        if user_input is not None:
            cleaned: dict[str, Any] = {
                CONF_SHOW_SIDEBAR_PANEL: bool(user_input.get(CONF_SHOW_SIDEBAR_PANEL, True)),
                CONF_SCAN_INTERVAL: int(user_input.get(CONF_SCAN_INTERVAL, 120)),
                CONF_BILLING_INTERVAL: int(user_input.get(CONF_BILLING_INTERVAL, 6)),
                CONF_ZLINKY_ENABLED: bool(user_input.get(CONF_ZLINKY_ENABLED, True)),
                CONF_ZLINKY_DEVICE_PREFIX: str(user_input.get(CONF_ZLINKY_DEVICE_PREFIX) or "").strip(),
            }
            for k in ZLINKY_SENSOR_KEYS:
                val = str(user_input.get(k) or "").strip()
                if val:
                    cleaned[k] = val
            return self.async_create_entry(title="", data=cleaned)

        opts = dict(self._config_entry.options or {})
        resolved = detect_and_resolve_zlinky(self.hass, options=opts)
        sensors_map = resolved.get("sensors") or {}

        schema_dict: dict[Any, Any] = {
            vol.Optional(
                CONF_SHOW_SIDEBAR_PANEL,
                default=bool(opts.get(CONF_SHOW_SIDEBAR_PANEL, True)),
            ): bool,
            vol.Optional(
                CONF_SCAN_INTERVAL, default=int(opts.get(CONF_SCAN_INTERVAL, 120))
            ): vol.All(int, vol.Range(min=5, max=1440)),
            vol.Optional(
                CONF_BILLING_INTERVAL, default=int(opts.get(CONF_BILLING_INTERVAL, 6))
            ): vol.All(int, vol.Range(min=1, max=72)),
            vol.Optional(
                CONF_ZLINKY_ENABLED, default=bool(opts.get(CONF_ZLINKY_ENABLED, True))
            ): bool,
            vol.Optional(
                CONF_ZLINKY_DEVICE_PREFIX,
                default=str(opts.get(CONF_ZLINKY_DEVICE_PREFIX) or resolved.get("prefix") or ""),
            ): str,
        }
        for k in ZLINKY_SENSOR_KEYS:
            default_val = str(opts.get(k) or sensors_map.get(k) or "")
            schema_dict[vol.Optional(k, default=default_val)] = str

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema_dict))
