"""A motor that stops answering is reported once, not on every poll.

DataUpdateCoordinator already owns this: an `UpdateFailed` makes it log the
outage once ("Error fetching ..."), mark every CoordinatorEntity unavailable,
and log "... recovered" when a poll succeeds again. Anything the integration
logs on top of that repeats every 30 s for as long as the motor is off.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.woow_tech_somfy_cover.api.models import (
    Direction,
    MovementState,
    PositionStatus,
)
from custom_components.woow_tech_somfy_cover.coordinator import (
    SomfyDataUpdateCoordinator,
)
from custom_components.woow_tech_somfy_cover.errors import SomfyTimeoutError

ENTRY_DATA = {
    "name": "Test Somfy",
    "host": "192.0.2.10",
    "target_id": "A1B2C3",
    "key": "00112233445566778899aabbccddeeff",
}
STOPPED_AT_40 = PositionStatus(
    position=40, status=MovementState.STOPPED, direction=Direction.UNKNOWN
)
COORDINATOR_LOGGER = "custom_components.woow_tech_somfy_cover.coordinator"


def _coordinator(
    hass: HomeAssistant, client: MagicMock
) -> SomfyDataUpdateCoordinator:
    entry = MockConfigEntry(domain="woow_tech_somfy_cover", data=ENTRY_DATA)
    entry.add_to_hass(hass)
    coordinator = SomfyDataUpdateCoordinator(hass, client, dict(ENTRY_DATA))
    coordinator.config_entry = entry
    return coordinator


async def test_an_outage_is_logged_once_and_recovery_is_logged(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    client = MagicMock()
    client.get_position = AsyncMock(return_value=STOPPED_AT_40)
    coordinator = _coordinator(hass, client)

    await coordinator.async_refresh()
    assert coordinator.last_update_success

    caplog.clear()
    caplog.set_level(logging.DEBUG)
    client.get_position.side_effect = SomfyTimeoutError(
        "Request timed out after 5.0s"
    )
    for _ in range(3):
        await coordinator.async_refresh()

    assert not coordinator.last_update_success  # entities read this: unavailable
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1, [r.getMessage() for r in errors]
    assert errors[0].name == COORDINATOR_LOGGER
    assert "Error fetching" in errors[0].getMessage()
    assert "Request timed out" in errors[0].getMessage()
    assert not any(r.exc_info for r in errors), "no traceback for a motor off"

    caplog.clear()
    client.get_position.side_effect = None
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.data == STOPPED_AT_40
    assert any("recovered" in r.getMessage() for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_motor_that_is_off_at_startup_is_not_ready_without_an_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    client = MagicMock()
    client.get_position = AsyncMock(side_effect=SomfyTimeoutError("timed out"))
    coordinator = _coordinator(hass, client)
    # The coordinator picks up the entry being set up; first_refresh is only
    # allowed while that entry is in SETUP_IN_PROGRESS.
    coordinator.config_entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)

    caplog.set_level(logging.DEBUG)
    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_config_entry_first_refresh()

    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
