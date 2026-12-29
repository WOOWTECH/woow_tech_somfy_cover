"""A motor that is off does not flood the log from the transport either.

These tests go through the real client, transport and encryption. Only the
socket round trip (`SomfyTransport._send_receive_sync`) is replaced, by a
fake motor that answers or times out.
"""

from __future__ import annotations

import json
import logging
import socket
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.woow_tech_somfy_cover.api.client import SomfyClient
from custom_components.woow_tech_somfy_cover.api.transport import SomfyTransport
from custom_components.woow_tech_somfy_cover.coordinator import (
    SomfyDataUpdateCoordinator,
)

ENTRY_DATA = {
    "name": "Test Somfy",
    "host": "192.0.2.10",
    "target_id": "A1B2C3",
    "key": "00112233445566778899aabbccddeeff",
}
POSITION_REPLY = json.dumps(
    {"id": 1, "result": {}, "position": {"value": 40, "status": "stopped"}}
)
OUTAGE_POLLS = 5


class FakeMotor:
    """Stands in for the UDP round trip to the motor."""

    def __init__(self, client: SomfyClient) -> None:
        self.on = True
        self._encryption = client._encryption
        self.requests = 0

    def send_receive(self, data: bytes, timeout: float) -> bytes:
        self.requests += 1
        if not self.on:
            raise socket.timeout("timed out")
        return self._encryption.encrypt(POSITION_REPLY)


@pytest.fixture
def no_pauses():
    """Skip the transport's 0.2 s / 0.3 s pauses between attempts."""

    async def _no_sleep(_seconds):
        return None

    with patch(
        "custom_components.woow_tech_somfy_cover.api.transport.asyncio.sleep",
        _no_sleep,
    ):
        yield


async def _setup(hass: HomeAssistant):
    entry = MockConfigEntry(domain="woow_tech_somfy_cover", data=ENTRY_DATA)
    entry.add_to_hass(hass)
    client = SomfyClient(
        host=ENTRY_DATA["host"],
        target_id=ENTRY_DATA["target_id"],
        key=ENTRY_DATA["key"],
    )
    coordinator = SomfyDataUpdateCoordinator(hass, client, dict(ENTRY_DATA))
    coordinator.config_entry = entry
    return coordinator, FakeMotor(client)


def _at_or_above(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [
        f"{r.levelname} {r.name}: {r.getMessage()}"
        for r in caplog.records
        if r.levelno >= level
    ]


async def test_an_outage_logs_one_warning_and_one_error_in_total(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, no_pauses
) -> None:
    coordinator, motor = await _setup(hass)
    with patch.object(
        SomfyTransport, "_send_receive_sync", side_effect=motor.send_receive
    ):
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        assert coordinator.data.position == 40

        caplog.clear()
        caplog.set_level(logging.DEBUG)
        motor.on = False
        for _ in range(OUTAGE_POLLS):
            await coordinator.async_refresh()

        assert not coordinator.last_update_success
        assert motor.requests > OUTAGE_POLLS, "the retry path really ran"
        warnings = [
            r for r in caplog.records if r.levelno == logging.WARNING
        ]
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        # The first timeout after a healthy poll may warn; the rest of the
        # outage is the coordinator's single "Error fetching" line.
        assert len(warnings) <= 1, _at_or_above(caplog, logging.WARNING)
        assert len(errors) == 1, _at_or_above(caplog, logging.WARNING)
        assert any(
            "will retry" in r.getMessage() and r.levelno == logging.DEBUG
            for r in caplog.records
        ), "retries during the outage are still visible at debug level"

        caplog.clear()
        motor.on = True
        await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert any("recovered" in r.getMessage() for r in caplog.records)
    assert not _at_or_above(caplog, logging.WARNING)


async def test_a_motor_off_from_the_start_warns_at_most_once(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, no_pauses
) -> None:
    coordinator, motor = await _setup(hass)
    motor.on = False
    caplog.set_level(logging.DEBUG)
    with patch.object(
        SomfyTransport, "_send_receive_sync", side_effect=motor.send_receive
    ):
        for _ in range(OUTAGE_POLLS):
            await coordinator.async_refresh()

    assert not coordinator.last_update_success
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) <= 1, _at_or_above(caplog, logging.WARNING)
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1
