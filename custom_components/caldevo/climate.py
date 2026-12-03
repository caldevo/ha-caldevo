"""A thermostat per caldevo room."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import CaldevoAuthError, CaldevoError, CaldevoRateLimitError, CaldevoRequestRejectedError, ControlMode
from .const import DOMAIN
from .coordinator import CaldevoConfigEntry, CaldevoCoordinator
from .entity import CaldevoRoomEntity, async_add_room_entities

# Changes are queued for the thermostats' next contact; no need to serialize them in Home Assistant.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: CaldevoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_room_entities(
        entry, async_add_entities, lambda coordinator, room_id: [CaldevoRoomClimate(coordinator, room_id)]
    )


class CaldevoRoomClimate(CaldevoRoomEntity, ClimateEntity):
    """Target and current temperature of a room. caldevo only heats, so the only mode is heat."""

    _attr_name = None
    _attr_hvac_modes = [HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.HEAT
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, coordinator: CaldevoCoordinator, room_id: int) -> None:
        super().__init__(coordinator, room_id, "climate")

    @property
    def current_temperature(self) -> float | None:
        return self.room.current_temperature

    @property
    def target_temperature(self) -> float | None:
        # In valve position mode (commissioning) the stored target temperature is not in effect.
        if self.room.control_mode == ControlMode.VALVE_POSITION:
            return None
        return self.room.target_temperature

    @property
    def hvac_action(self) -> HVACAction:
        return HVACAction.HEATING if self.room.heating_active else HVACAction.IDLE

    @property
    def min_temp(self) -> float:
        return self.coordinator.data.organisation.temperature_range.min

    @property
    def max_temp(self) -> float:
        return self.coordinator.data.organisation.temperature_range.max

    @property
    def target_temperature_step(self) -> float:
        return self.coordinator.data.organisation.temperature_range.step

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Heat is the only mode, and Home Assistant rejects the others before calling this."""

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        if self.room.control_mode == ControlMode.VALVE_POSITION:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="valve_position_mode")

        try:
            await self.coordinator.api.async_set_target_temperature(self.room_id, temperature)
        except CaldevoRequestRejectedError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="set_temperature_rejected",
                translation_placeholders={"message": err.message or str(err.status)},
            ) from err
        except CaldevoRateLimitError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="rate_limited") from err
        except CaldevoAuthError as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="session_invalid") from err
        except CaldevoError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_temperature_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        # Optimistic: the thermostats receive the value within minutes, the API reports it on the next poll.
        self.room.target_temperature = temperature
        self.async_write_ha_state()
