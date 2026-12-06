"""Config flow for SmartAgent: thin-host add-on connection setup and options."""
from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
    CONF_ACTIVE_AI_MODE,
    CONF_ADDON_AUTH_TOKEN,
    CONF_ADDON_BASE_URL,
    CONF_CLEANUP_LEGACY_PAIR_TOKENS,
    CONF_CLOUD_FALLBACK,
    CONF_CONFIDENCE_AUTO,
    CONF_CONFIDENCE_NOTIFY,
    CONF_COOLDOWN,
    CONF_ENGINE,
    CONF_FRIGATE_ENABLED,
    CONF_MODE,
    CONF_OLLAMA_MODEL,
    CONF_OLLAMA_URL,
    CONF_ONLINE_API_KEY,
    CONF_ONLINE_BASE_URL,
    CONF_ONLINE_MODEL,
    CONF_PRESENCE_FUSION,
    CONF_QWEATHER_API_KEY,
    CONF_SEARXNG_URL,
    CONF_SHOWROOM_AREA_NAME,
    CONF_SHOWROOM_BIZ_END,
    CONF_SHOWROOM_BIZ_START,
    CONF_SHOWROOM_EXCLUDED_SUBAREAS,
    CONF_SHOWROOM_ZONE_MAP,
    CONF_TTS_LEVEL,
    CONF_TTS_SERVICE,
    CONF_TTS_TARGET,
    CONF_VISION_ENABLED,
    CONF_VISION_ENGINE,
    CONF_VISION_MODEL,
    DEFAULT_ACTIVE_AI_MODE,
    DEFAULT_CONFIDENCE_AUTO,
    DEFAULT_CONFIDENCE_NOTIFY,
    DEFAULT_COOLDOWN,
    DEFAULT_ENGINE,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    DEFAULT_ONLINE_BASE_URL,
    DEFAULT_ONLINE_MODEL,
    DEFAULT_PRESENCE_FUSION,
    DEFAULT_SHOWROOM_AREA_NAME,
    DEFAULT_SHOWROOM_BIZ_END,
    DEFAULT_SHOWROOM_BIZ_START,
    DEFAULT_SHOWROOM_EXCLUDED_SUBAREAS,
    DEFAULT_SHOWROOM_ZONE_MAP,
    DOMAIN,
    ENGINE_ONLINE,
    MODE_HOME,
    TTS_LEVEL_OFF,
)
from .addon_client import derive_addon_gateway_base_url
from .security_channel_secrets import security_channel_secret_mapping_is_valid

# Sensitive tokens use password input to avoid plaintext exposure in HA UI.
_PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _build_initial_entry_data(connection_data: dict) -> dict:
    """Build a complete first-install config entry with safe thin-host defaults."""
    data = dict(connection_data)
    data.setdefault(CONF_ENGINE, DEFAULT_ENGINE)
    data.setdefault(CONF_OLLAMA_URL, DEFAULT_OLLAMA_URL)
    data.setdefault(CONF_OLLAMA_MODEL, DEFAULT_OLLAMA_MODEL)
    data.setdefault(CONF_ONLINE_API_KEY, "")
    data.setdefault(CONF_ONLINE_BASE_URL, DEFAULT_ONLINE_BASE_URL)
    data.setdefault(CONF_ONLINE_MODEL, DEFAULT_ONLINE_MODEL)
    data.setdefault(CONF_ACTIVE_AI_MODE, DEFAULT_ACTIVE_AI_MODE)
    data.setdefault(CONF_CONFIDENCE_AUTO, DEFAULT_CONFIDENCE_AUTO)
    data.setdefault(CONF_CONFIDENCE_NOTIFY, DEFAULT_CONFIDENCE_NOTIFY)
    data.setdefault(CONF_COOLDOWN, DEFAULT_COOLDOWN)
    data.setdefault(CONF_TTS_SERVICE, "")
    data.setdefault(CONF_TTS_TARGET, "")
    data.setdefault(CONF_TTS_LEVEL, TTS_LEVEL_OFF)
    data.setdefault(CONF_FRIGATE_ENABLED, False)
    data.setdefault(CONF_PRESENCE_FUSION, DEFAULT_PRESENCE_FUSION)
    data.setdefault(CONF_QWEATHER_API_KEY, "")
    data.setdefault(CONF_SEARXNG_URL, "")
    data.setdefault(CONF_CLOUD_FALLBACK, False)
    data.setdefault(CONF_VISION_ENABLED, False)
    data.setdefault(CONF_VISION_ENGINE, ENGINE_ONLINE)
    data.setdefault(CONF_VISION_MODEL, "qwen-vl-max")
    data.setdefault(CONF_MODE, MODE_HOME)
    data.setdefault(CONF_SHOWROOM_BIZ_START, DEFAULT_SHOWROOM_BIZ_START)
    data.setdefault(CONF_SHOWROOM_BIZ_END, DEFAULT_SHOWROOM_BIZ_END)
    data.setdefault(CONF_SHOWROOM_AREA_NAME, DEFAULT_SHOWROOM_AREA_NAME)
    data.setdefault(CONF_SHOWROOM_EXCLUDED_SUBAREAS, DEFAULT_SHOWROOM_EXCLUDED_SUBAREAS)
    data.setdefault(CONF_SHOWROOM_ZONE_MAP, DEFAULT_SHOWROOM_ZONE_MAP)
    return data


def _suggest_addon_base_url(hass: HomeAssistant | None) -> str:
    """Suggest the LAN add-on gateway URL from the HA URL when available."""
    if hass is None:
        return ""
    try:
        from homeassistant.helpers.network import get_url

        return derive_addon_gateway_base_url(get_url(hass))
    except Exception:
        return ""


class SmartAgentConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Single-step first-install flow for connecting to the SmartAgent Add-on."""

    VERSION = 1

    async def async_step_user(self, user_input: dict | None = None) -> FlowResult:
        """Collect only the Add-on gateway URL and optional SA_AUTH_TOKEN."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")

        if user_input is not None:
            addon_base_url = (user_input.get(CONF_ADDON_BASE_URL) or "").strip()
            addon_auth_token = (user_input.get(CONF_ADDON_AUTH_TOKEN) or "").strip()
            initial_data = _build_initial_entry_data({
                CONF_ADDON_BASE_URL: addon_base_url,
                CONF_ADDON_AUTH_TOKEN: addon_auth_token,
            })
            return self.async_create_entry(title="AI SmartAgent", data=initial_data)

        addon_base_default = _suggest_addon_base_url(self.hass)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Optional(CONF_ADDON_BASE_URL, default=addon_base_default): str,
                vol.Optional(CONF_ADDON_AUTH_TOKEN, default=""): _PASSWORD_SELECTOR,
            }),
        )

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> "SmartAgentOptionsFlowHandler":
        """Return options flow handler."""
        return SmartAgentOptionsFlowHandler()


def _resolve_options_flow_entry(
    flow: "SmartAgentOptionsFlowHandler",
) -> config_entries.ConfigEntry:
    entry = getattr(flow, "_config_entry", None)
    return entry if entry is not None else flow.config_entry


def _options_flow_combined_config(
    flow: "SmartAgentOptionsFlowHandler",
) -> dict[str, object]:
    entry = _resolve_options_flow_entry(flow)
    return {**(entry.data or {}), **(entry.options or {})}


def _merge_options_entry_payload(
    flow: "SmartAgentOptionsFlowHandler",
    saved: dict[str, object],
) -> dict[str, object]:
    entry = _resolve_options_flow_entry(flow)
    return {**dict(entry.options or {}), **saved}


class SmartAgentOptionsFlowHandler(config_entries.OptionsFlow):
    """Options flow: maintain only the minimal HA -> Add-on connection settings."""

    def __init__(self) -> None:
        """Initialize options flow."""
        super().__init__()

    async def async_step_init(self, user_input: dict | None = None) -> FlowResult:
        """Edit the Add-on gateway URL, auth token, and legacy token cleanup switch."""
        d = _options_flow_combined_config(self)
        errors: dict = {}

        if user_input is not None:
            if not security_channel_secret_mapping_is_valid({**d, **user_input}):
                errors["base"] = "invalid_security_channel_secret_separation"
                return self.async_show_form(
                    step_id="init",
                    data_schema=self._options_schema(d),
                    errors=errors,
                )
            saved = {
                CONF_ADDON_BASE_URL: (user_input.get(CONF_ADDON_BASE_URL) or "").strip(),
                CONF_ADDON_AUTH_TOKEN: (user_input.get(CONF_ADDON_AUTH_TOKEN) or "").strip(),
                CONF_CLEANUP_LEGACY_PAIR_TOKENS: bool(user_input.get(CONF_CLEANUP_LEGACY_PAIR_TOKENS, False)),
            }
            return self.async_create_entry(title="", data=_merge_options_entry_payload(self, saved))

        addon_base_default = (d.get(CONF_ADDON_BASE_URL) or "").strip() or _suggest_addon_base_url(self.hass)

        return self.async_show_form(
            step_id="init",
            data_schema=self._options_schema(d, addon_base_default=addon_base_default),
            errors=errors,
        )

    def _options_schema(
        self, d: dict, *, addon_base_default: str | None = None
    ) -> vol.Schema:
        if addon_base_default is None:
            addon_base_default = (
                (d.get(CONF_ADDON_BASE_URL) or "").strip()
                or _suggest_addon_base_url(self.hass)
            )
        return vol.Schema({
            vol.Optional(CONF_ADDON_BASE_URL, default=addon_base_default): str,
            vol.Optional(CONF_ADDON_AUTH_TOKEN, default=d.get(CONF_ADDON_AUTH_TOKEN, "")): _PASSWORD_SELECTOR,
            vol.Optional(CONF_CLEANUP_LEGACY_PAIR_TOKENS, default=d.get(CONF_CLEANUP_LEGACY_PAIR_TOKENS, False)): bool,
        })
