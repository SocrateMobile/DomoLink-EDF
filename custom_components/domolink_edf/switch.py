"""Switch platform for DomoLink EDF Électricité & Gaz."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import async_sync_sidebar_panel
from .const import CONF_SHOW_SIDEBAR_PANEL, DOMAIN
from .coordinator import EdfDataUpdateCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up DomoLink EDF switch entities."""
    coordinator: EdfDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([EdfSidebarPanelSwitch(coordinator, entry)])


class EdfSidebarPanelSwitch(SwitchEntity):
    """Switch to toggle the DomoLink EDF sidebar panel."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:dock-left"
    _attr_name = "Panneau Barre Latérale"

    def __init__(
        self,
        coordinator: EdfDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        self._coordinator = coordinator
        self._entry = entry
        cc = coordinator.compte_contrat
        self._attr_unique_id = f"edf_{cc}_show_sidebar_panel"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{cc}_account")},
            name=f"EDF Compte ({cc})",
            manufacturer="EDF",
            model="Accord Commercial Particuliers",
        )

    @property
    def is_on(self) -> bool:
        """Return True if the sidebar panel is enabled."""
        return bool(self._entry.options.get(CONF_SHOW_SIDEBAR_PANEL, True))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the sidebar panel."""
        await self._async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the sidebar panel."""
        await self._async_set_enabled(False)

    async def _async_set_enabled(self, enabled: bool) -> None:
        new_options = {**self._entry.options, CONF_SHOW_SIDEBAR_PANEL: enabled}
        self.hass.config_entries.async_update_entry(self._entry, options=new_options)
        await async_sync_sidebar_panel(self.hass, self._entry)
        self.async_write_ha_state()
