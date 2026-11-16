"""Binary Sensor platform for DomoLink EDF Électricité & Gaz."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import EdfDataUpdateCoordinator


@dataclass(frozen=True, kw_only=True)
class EdfBinarySensorDescription(BinarySensorEntityDescription):
    """Describe an EDF binary sensor."""

    value_fn: Callable[[dict[str, Any]], bool]
    condition_fn: Callable[[dict[str, Any]], bool] | None = None


BINARY_DESCRIPTIONS: tuple[EdfBinarySensorDescription, ...] = (
    EdfBinarySensorDescription(
        key="elec_communicant",
        name="Compteur Linky Communicant",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        condition_fn=lambda d: bool((d.get("summary") or {}).get("has_elec", True)),
        value_fn=lambda d: bool(
            (d.get("edelia_status") or {}).get("elecSubscribed")
            or (d.get("edelia_status") or {}).get("linkyCommunicating")
            or (d.get("edelia_status") or {}).get("elecActive")
        ),
    ),
    EdfBinarySensorDescription(
        key="gaz_communicant",
        name="Compteur Gazpar Communicant",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        condition_fn=lambda d: bool((d.get("summary") or {}).get("has_gaz")),
        value_fn=lambda d: bool(
            (d.get("edelia_status") or {}).get("gasSubscribed")
            or (d.get("edelia_status") or {}).get("gazparCommunicating")
            or (d.get("edelia_status") or {}).get("gasActive")
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EDF binary sensors."""
    coordinator: EdfDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data or {}

    entities = [
        EdfBinarySensor(coordinator, desc)
        for desc in BINARY_DESCRIPTIONS
        if desc.condition_fn is None or desc.condition_fn(data)
    ]
    async_add_entities(entities)


class EdfBinarySensor(CoordinatorEntity[EdfDataUpdateCoordinator], BinarySensorEntity):
    """Representation of an EDF diagnostic binary sensor."""

    entity_description: EdfBinarySensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EdfDataUpdateCoordinator,
        description: EdfBinarySensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        cc = coordinator.compte_contrat
        self._attr_unique_id = f"edf_{cc}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{cc}_account")},
            name=f"EDF Compte ({cc})",
            manufacturer="EDF",
            model="Accord Commercial Particuliers",
        )

    @property
    def is_on(self) -> bool | None:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)
