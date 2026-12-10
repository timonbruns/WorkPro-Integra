"""DSP-Parameter als Entitäten: Kompressor (Eingänge), Hoch-/Tiefpass und Delay (Ausgänge).

Die Werte werden über das binäre DSP-Protokoll gesendet. Das Gerät meldet
eigene Sendungen nicht zurück und hält Kompressor/Filter/Delay nicht lesbar im
Abbild vor. Deshalb gilt:

* Wert aus HA gesendet  -> sofort übernommen (optimistisch)
* Änderung aus WorkPro DSP / anderem Client -> per Push übernommen
* Preset-Abruf -> Kompressor aus dem Abbild des geladenen Presets
* Neustart von HA -> letzter bekannter Wert wird wiederhergestellt

So bleiben die Regler bidirektional, ohne Helfer und Automationen.
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .coordinator import IntegraCoordinator
from .integra_bin import IntegraDspError


@dataclass(frozen=True)
class DspParam:
    key: str            # eindeutiger Schlüssel (unique_id)
    side: str           # input/output
    kind: str           # compressor/hpf/lpf/delay (wie in decode_set)
    param: str          # threshold/ratio/attack/release/frequency/slope/delay
    label: str
    unit: str | None
    min_value: float
    max_value: float
    step: float
    mode: NumberMode
    icon: str


NUMBER_PARAMS: tuple[DspParam, ...] = (
    DspParam("comp_threshold", "input", "compressor", "threshold", "Kompressor Threshold",
             "dB", -60, 0, 0.5, NumberMode.SLIDER, "mdi:arrow-collapse-vertical"),
    DspParam("comp_ratio", "input", "compressor", "ratio", "Kompressor Ratio",
             None, 1, 20, 0.1, NumberMode.SLIDER, "mdi:division"),
    DspParam("comp_attack", "input", "compressor", "attack", "Kompressor Attack",
             "ms", 1, 500, 1, NumberMode.SLIDER, "mdi:timer-play-outline"),
    DspParam("comp_release", "input", "compressor", "release", "Kompressor Release",
             "ms", 10, 5000, 10, NumberMode.SLIDER, "mdi:timer-stop-outline"),
    DspParam("hpf_frequency", "output", "hpf", "frequency", "Hochpass Frequenz",
             "Hz", 20, 20000, 1, NumberMode.BOX, "mdi:filter"),
    DspParam("lpf_frequency", "output", "lpf", "frequency", "Tiefpass Frequenz",
             "Hz", 20, 20000, 1, NumberMode.BOX, "mdi:filter-outline"),
    DspParam("delay", "output", "delay", "delay", "Delay",
             "ms", 1, 1000, 1, NumberMode.BOX, "mdi:timer-sand"),
)

# Defaults wie in WorkPro DSP 1.5 (werden nur ohne bekannten Wert angezeigt)
DEFAULTS = {
    "comp_threshold": 0.0, "comp_ratio": 1.0, "comp_attack": 15.0, "comp_release": 1000.0,
    "hpf_frequency": 20.0, "lpf_frequency": 20000.0, "delay": 1.0,
}

SLOPE_OPTIONS = ["6", "12", "18", "24", "36", "48"]


def _device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Work Pro",
        model="Integra",
    )


def build_dsp_numbers(coordinator: IntegraCoordinator, entry: ConfigEntry) -> list:
    entities = []
    for p in NUMBER_PARAMS:
        count = coordinator.inputs if p.side == "input" else coordinator.outputs
        for ch in range(1, count + 1):
            entities.append(IntegraDspNumber(coordinator, entry, p, ch))
    return entities


def build_dsp_selects(coordinator: IntegraCoordinator, entry: ConfigEntry) -> list:
    return [
        IntegraSlopeSelect(coordinator, entry, filt, ch)
        for filt in ("hpf", "lpf")
        for ch in range(1, coordinator.outputs + 1)
    ]


class _DspBase(RestoreEntity):
    """Gemeinsame Logik: Push-Listener, Verfügbarkeit, Geräteinfo."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: IntegraCoordinator, entry: ConfigEntry,
                 side: str, channel: int) -> None:
        self._coordinator = coordinator
        self._side = side
        self._channel = channel
        self._attr_device_info = _device_info(entry)
        self._base = coordinator.channel_name(side, channel - 1, entry.options)
        self._attr_extra_state_attributes = {"side": side, "channel": channel}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        dsp = self._coordinator.dsp
        if dsp is not None:
            self.async_on_remove(dsp.add_push_listener(self._on_push))
            self.async_on_remove(dsp.add_availability_listener(self._on_availability))

    @callback
    def _on_availability(self, _available: bool) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        dsp = self._coordinator.dsp
        return dsp is not None and dsp.available

    def _matches(self, change: dict, kind: str, param: str) -> bool:
        return (
            change.get("kind") == kind
            and change.get("param") == param
            and change.get("channel") == self._channel
            and change.get("side", self._side) == self._side
            and not change.get("local")
        )

    @callback
    def _on_push(self, change: dict) -> None:  # pragma: no cover - überschrieben
        raise NotImplementedError


class IntegraDspNumber(_DspBase, RestoreNumber):
    """Ein DSP-Parameter eines Kanals als Zahl."""

    def __init__(self, coordinator: IntegraCoordinator, entry: ConfigEntry,
                 p: DspParam, channel: int) -> None:
        super().__init__(coordinator, entry, p.side, channel)
        self._p = p
        self._attr_unique_id = f"{entry.entry_id}_{p.side}{channel}_{p.key}"
        self._attr_name = f"{self._base} {p.label}"
        self._attr_native_unit_of_measurement = p.unit
        self._attr_native_min_value = p.min_value
        self._attr_native_max_value = p.max_value
        self._attr_native_step = p.step
        self._attr_mode = p.mode
        self._attr_icon = p.icon
        self._attr_native_value = DEFAULTS[p.key]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._attr_native_value = last.native_value

    @callback
    def _on_push(self, change: dict) -> None:
        if not self._matches(change, self._p.kind, self._p.param):
            return
        try:
            value = float(change["value"])
        except (KeyError, TypeError, ValueError):
            return
        self._attr_native_value = max(self._p.min_value, min(self._p.max_value, value))
        self.async_write_ha_state()

    async def async_set_native_value(self, value: float) -> None:
        dsp = self._coordinator.dsp
        if dsp is None:
            return
        ch, p = self._channel, self._p
        try:
            if p.kind == "compressor":
                getattr(dsp, f"set_comp_{p.param}")(ch, value)
            elif p.kind == "hpf":
                dsp.set_hpf(ch, hz=value)
            elif p.kind == "lpf":
                dsp.set_lpf(ch, hz=value)
            elif p.kind == "delay":
                dsp.set_delay(ch, value)
        except IntegraDspError:
            return
        self._attr_native_value = value
        self.async_write_ha_state()


class IntegraSlopeSelect(_DspBase, SelectEntity):
    """Flankensteilheit von Hoch-/Tiefpass eines Ausgangs (dB/Okt.)."""

    _attr_options = SLOPE_OPTIONS
    _attr_icon = "mdi:slope-uphill"

    def __init__(self, coordinator: IntegraCoordinator, entry: ConfigEntry,
                 filt: str, channel: int) -> None:
        super().__init__(coordinator, entry, "output", channel)
        self._filt = filt
        label = "Hochpass" if filt == "hpf" else "Tiefpass"
        self._attr_unique_id = f"{entry.entry_id}_output{channel}_{filt}_slope"
        self._attr_name = f"{self._base} {label} Steilheit dB/Okt"
        self._attr_current_option = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in SLOPE_OPTIONS:
            self._attr_current_option = last.state

    @callback
    def _on_push(self, change: dict) -> None:
        if not self._matches(change, self._filt, "slope"):
            return
        option = str(int(change.get("value", 0)))
        if option in SLOPE_OPTIONS:
            self._attr_current_option = option
            self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        dsp = self._coordinator.dsp
        if dsp is None:
            return
        setter = dsp.set_hpf if self._filt == "hpf" else dsp.set_lpf
        try:
            setter(self._channel, slope=int(option))
        except IntegraDspError:
            return
        self._attr_current_option = option
        self.async_write_ha_state()
