"""Constants for DomoLink EDF Électricité & Gaz integration."""
from __future__ import annotations

DOMAIN = "domolink_edf"
VERSION = "1.0.3"
PLATFORMS: list[str] = ["sensor", "binary_sensor", "switch"]

# Frontend Panel & Lovelace Card
FRONTEND_URL_PATH = "/domolink_edf_panel"
PANEL_URL_PATH = "domolink-edf"
PANEL_NAME = "domolink-edf-panel"
PANEL_TITLE = "DomoLink EDF"
PANEL_ICON = "mdi:lightning-bolt-circle"
PANEL_FILE_NAME = "domolink-edf-panel.js"
CARD_FILE_NAME = "domolink-edf-card.js"

# Configuration Keys
CONF_USERNAME = "username"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_ID_TOKEN = "id_token"
CONF_TOKEN_EXPIRES_AT = "token_expires_at"
CONF_REF_BP = "ref_bp"
CONF_COMPTE_CONTRAT = "compte_contrat"
CONF_CODE_POSTAL = "code_postal"
CONF_ID_PERSONNE = "id_personne"
CONF_IMPORT_HISTORY = "import_history"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_BILLING_INTERVAL = "billing_interval"
CONF_SHOW_SIDEBAR_PANEL = "show_sidebar_panel"

# ZLinky_TIC (Zigbee2MQTT / ZHA / deCONZ / TIC) Configuration Keys
CONF_ZLINKY_ENABLED = "zlinky_enabled"
CONF_ZLINKY_DEVICE_PREFIX = "zlinky_device_prefix"
CONF_ZLINKY_POWER_SENSOR = "zlinky_power_sensor"
CONF_ZLINKY_CURRENT_SENSOR = "zlinky_current_sensor"
CONF_ZLINKY_VOLTAGE_SENSOR = "zlinky_voltage_sensor"
CONF_ZLINKY_INDEX_TOTAL_SENSOR = "zlinky_index_total_sensor"
CONF_ZLINKY_INDEX_HC_SENSOR = "zlinky_index_hc_sensor"
CONF_ZLINKY_INDEX_HP_SENSOR = "zlinky_index_hp_sensor"
CONF_ZLINKY_PTEC_SENSOR = "zlinky_ptec_sensor"
CONF_ZLINKY_MAX_POWER_SENSOR = "zlinky_max_power_sensor"
CONF_ZLINKY_PREF_SENSOR = "zlinky_pref_sensor"
CONF_ZLINKY_DAILY_ENERGY_SENSOR = "zlinky_daily_energy_sensor"
CONF_ZLINKY_DEMAIN_SENSOR = "zlinky_demain_sensor"

ZLINKY_SENSOR_KEYS: tuple[str, ...] = (
    CONF_ZLINKY_POWER_SENSOR,
    CONF_ZLINKY_CURRENT_SENSOR,
    CONF_ZLINKY_VOLTAGE_SENSOR,
    CONF_ZLINKY_INDEX_TOTAL_SENSOR,
    CONF_ZLINKY_INDEX_HC_SENSOR,
    CONF_ZLINKY_INDEX_HP_SENSOR,
    CONF_ZLINKY_PTEC_SENSOR,
    CONF_ZLINKY_MAX_POWER_SENSOR,
    CONF_ZLINKY_PREF_SENSOR,
    CONF_ZLINKY_DAILY_ENERGY_SENSOR,
    CONF_ZLINKY_DEMAIN_SENSOR,
)

# Default Polling Intervals
DEFAULT_SCAN_INTERVAL_SECONDS = 7200  # 2 hours for consumption & meter data
BILLING_REFRESH_SECONDS = 21600  # 6 hours for invoices / monthly plan

# EDF SSO / OAuth2 PKCE Endpoints (from com.edf.edfetmoi v16.14)
EDF_AUTH_BASE_URL = "https://espace-client.edf.fr"
EDF_OAUTH_AUTHORIZE_URL = "https://espace-client.edf.fr/sso/oauth2/INTERNET/authorize"
EDF_OAUTH_TOKEN_URL = "https://espace-client.edf.fr/sso/oauth2/INTERNET/access_token"
EDF_CLIENT_ID = "EDFETMOI_Android"
EDF_CLIENT_BASIC_AUTH = "Basic RURGRVRNT0lfQW5kcm9pZDo="  # Base64("EDFETMOI_Android:")
EDF_REDIRECT_URI = "edfetmoiauth:/oauthcallback"
# EDF SSO rejects standard OIDC scopes (invalid_scope) and assigns default scopes when omitted.
EDF_SCOPES = ""
EDF_USER_AGENT = "EDF & Moi/16.14 (Linux; Android 14; Pixel 7 Build/UP1A)"
EDF_HTTP_HEADER_LIMIT = 32768

# EDF API Base URLs (from assets/config.json & *WsConfig)
EDF_PSC_BASE_URL = "https://api-particuliers.edf.com"
EDF_EDELIA_BASE_URL = "https://api-edf.edelia.fr/api"
EDF_AROM_BASE_URL = "https://services.arom.edf.fr"
EDF_SITECP_BASE_URL = "https://particulier.edf.fr"

# Trade Agreements / Individu Discovery (Digital/PSC)
PATH_INDIVIDU_TRADE_AGREEMENTS = "/edfetmoi-digit-exp/rest/v1/espaces-client/individu"

# Edelia Paths (JSON)
PATH_EDELIA_PROFILE = "/v1/sites/-/profiles/simple"
PATH_EDELIA_SUBSCRIPTIONS_STATUS = "/v1/sites/-/subscriptions-status"
PATH_EDELIA_DAILY_STICKERS = "/v1/sites/-/daily-stickers"
PATH_EDELIA_CONSUMPTIONS_V2 = "/v2/sites/-/consumptions"
PATH_EDELIA_LAST_LOAD_CURVE = "/v2/sites/-/last-load-curve"
PATH_EDELIA_TARIFF_BREAKDOWNS = "/v1/sites/-/elec-tariff-heading-group-breakdowns"
PATH_EDELIA_USAGE_BREAKDOWNS = "/v1/sites/-/usage-breakdowns"
PATH_EDELIA_DAILY_WEATHERS = "/v1/sites/-/daily-weathers"
PATH_EDELIA_GAS_INDEXES = "/v1/sites/-/compositions/gas-indexes"
PATH_EDELIA_MONTHLY_GAS = "/v2/sites/-/compositions/monthly-gas-consumptions"
PATH_EDELIA_YEARLY_ELEC_CMP = "/v1/sites/-/yearly-elec-energies-comparisons"
PATH_EDELIA_YEARLY_GAS_CMP = "/v1/sites/-/yearly-gas-energies-comparisons"

# PSC Paths (XML)
PATH_PSC_LIRE_COMPTES_TP = "/ws/lireComptesTPparBP_rest_V2-1/invoke"
PATH_PSC_VISUALISER_ACCORD = "/ws/visualiserAccordCommercial_rest_V4-0/invoke"
PATH_PSC_VISUALISER_COMPTE_CLIENT = "/ws/visualiserCompteClient_rest_V2-0/invoke"
PATH_PSC_VISUALISER_MENS_SANS_SURPRISE = "/ws/visualiserInformationsMensSansSurprise_rest_V2-0/invoke"
PATH_PSC_VISUALISER_CALENDRIER_PAIEMENT = "/ws/visualiserCalendrierPaiement_rest_V1-0/invoke"
PATH_PSC_RECUPERER_DOCS_LISTX = "/ws/recupererDocumentContractuel_rest_V3-0/listx"
PATH_PSC_VISUALISER_HISTO_CONSO = "/ws/visualiserHistoConso_rest_V3-1/invoke"

# AROM & SiteCP Paths (JSON)
PATH_AROM_EFFACEMENT = "/commerce-activet/api/v1/calendrier-jours-effacement"
PATH_AROM_SAISONS = "/commerce-activet/api/v1/saisons/search"
PATH_AROM_TARIFS_OFFRES = "/gestion-offres/v1/tarifs-offres"
PATH_SITECP_ECOWATT = "/content/dam/2-Actifs/Scripts/ecowattSignal.json"
PATH_SITECP_ECOGAZ = "/content/dam/2-Actifs/Scripts/ecogazSignal.json"

# Services
SERVICE_IMPORT_HISTORY = "import_history"
