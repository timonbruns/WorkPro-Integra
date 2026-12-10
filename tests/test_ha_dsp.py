"""HA-Tests für die DSP-Funktionen gegen ein simuliertes Gerät (UDP auf localhost).

Benötigt: pip install pytest-homeassistant-custom-component
"""
import asyncio
import pathlib
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events  # noqa: E402

from custom_components.work_integra import integra_bin as ib  # noqa: E402
from custom_components.work_integra.const import DOMAIN, EVENT_DSP_CHANGED  # noqa: E402

from .test_integra_bin import _start_fake  # noqa: E402


@pytest.fixture
async def fake_device():
    t, fake, port = await _start_fake()
    yield fake, port
    t.close()


def _ascii_mocks():
    """ASCII-Client (Gain/Mute) wird gemockt – getestet wird hier nur der DSP-Teil."""
    def vals(*_a):
        return {i: 0.0 for i in range(2)}

    def mutes(*_a):
        return {i: False for i in range(2)}

    return {
        "connect": AsyncMock(),
        "get_output_gains": AsyncMock(side_effect=vals),
        "get_input_gains": AsyncMock(side_effect=vals),
        "get_output_mutes": AsyncMock(side_effect=mutes),
        "get_input_mutes": AsyncMock(side_effect=mutes),
        "get_input_names": AsyncMock(return_value={0: "Funk Hand", 1: "Funk Headset"}),
        "get_matrix_output": AsyncMock(side_effect=lambda out, n: {i: i == out for i in range(n)}),
        "get_scene_names": AsyncMock(return_value=[f"Preset {n}" for n in range(1, 16)] + ["Gottesdienst"]),
        "get_output_names": AsyncMock(return_value={0: "LS Vorne", 1: "LS Mitte"}),
    }


async def _setup(hass, port):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Integra (127.0.0.1)",
        data={"host": "127.0.0.1", "port": 50000, "dsp_port": port, "outputs": 2, "inputs": 2},
    )
    entry.add_to_hass(hass)
    mocks = _ascii_mocks()
    with patch.multiple("custom_components.work_integra.integra.IntegraClient", **mocks):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await asyncio.sleep(0.6)  # Anmeldung + erstes Keepalive
        await hass.async_block_till_done()
    return entry, mocks


def _sets(fake):
    return [f.payload for f in fake.received if f.cmd == ib.CMD_SET]


async def test_setup_and_connectivity(hass, fake_device):
    fake, port = fake_device
    entry, _ = await _setup(hass, port)
    assert hass.states.get("binary_sensor.integra_127_0_0_1_dsp_verbindung").state == "on"
    sel = hass.states.get("select.integra_127_0_0_1_preset")
    assert sel is not None and sel.attributes["options"][0] == "Preset 1"
    # bestehende ASCII-Entities unverändert vorhanden
    assert hass.states.get("number.integra_127_0_0_1_ls_vorne_lautstarke") is not None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_services_send_expected_frames(hass, fake_device):
    fake, port = fake_device
    entry, _ = await _setup(hass, port)

    await hass.services.async_call(DOMAIN, "set_peq", {
        "side": "output", "channel": 2, "band": 1, "gain": 3, "frequency": 100, "q": 0.7}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_compressor", {
        "channel": 1, "threshold": -20, "ratio": 2}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_filter", {
        "channel": 5, "filter": "lpf", "frequency": 120}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_filter", {
        "channel": 1, "filter": "hpf", "frequency": 80, "slope": "18"}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_delay", {"channel": 1, "delay": 12}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_matrix", {"input": 1, "output": 2, "enabled": True}, blocking=True)
    await asyncio.sleep(0.1)

    H = bytes.fromhex
    assert _sets(fake) == [
        H("c8000300000064 00".replace(" ", "")),   # OUT2 Band1 100 Hz
        H("c80004000000 2c01".replace(" ", "")),   # +3 dB
        H("c80005000000 4600".replace(" ", "")),   # Q 0.7
        H("21000200 30f8 0000".replace(" ", "")),  # IN1 Threshold -20
        H("21000300 c800 0000".replace(" ", "")),  # Ratio 2
        H("ab001400 7800 0000".replace(" ", "")),  # OUT5 LPF 120 Hz
        H("a7000400 5000 0000".replace(" ", "")),  # OUT1 HPF 80 Hz
        H("a7000300 1200 0000".replace(" ", "")),  # Flanke 18
        H("e7000200 0c00 0000".replace(" ", "")),  # Delay 12 ms
        H("a6000100 0001 0100".replace(" ", "")),  # IN1 -> OUT2 an
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_preset_select_recalls_and_refreshes(hass, fake_device):
    fake, port = fake_device
    entry, mocks = await _setup(hass, port)
    calls_before = mocks["get_output_gains"].await_count
    with patch.multiple("custom_components.work_integra.integra.IntegraClient", **mocks), \
         patch("custom_components.work_integra.services.asyncio.sleep", AsyncMock()):
        await hass.services.async_call("select", "select_option", {
            "entity_id": "select.integra_127_0_0_1_preset", "option": "Preset 3"}, blocking=True)
        await hass.async_block_till_done()
    recalls = [f for f in fake.received if f.cmd == ib.CMD_RECALL]
    assert recalls and recalls[-1].payload == bytes.fromhex("02000000")
    assert hass.states.get("select.integra_127_0_0_1_preset").state == "Preset 3"
    assert mocks["get_output_gains"].await_count > calls_before
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_push_from_other_client_fires_event(hass, fake_device):
    fake, port = fake_device
    entry, _ = await _setup(hass, port)
    events = async_capture_events(hass, EVENT_DSP_CHANGED)

    other = ib.IntegraDspClient("127.0.0.1", port)   # z. B. WorkPro DSP 1.5
    await other.connect(keepalive=False)
    other.set_peq_gain("input", 1, 2, -4.5)
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    other.close()

    assert len(events) == 1
    ev = events[0].data
    assert (ev["kind"], ev["side"], ev["channel"], ev["band"], ev["param"], ev["value"]) == (
        "peq", "input", 1, 2, "gain", -4.5)
    assert ev["config_entry_id"] == entry.entry_id
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_connectivity_goes_off_when_device_silent(hass, fake_device):
    fake, port = fake_device
    entry, _ = await _setup(hass, port)
    coord = hass.data[DOMAIN][entry.entry_id]
    coord.dsp._last_session -= 60       # Funkstille simulieren
    fake.drop_next = 10**6              # Gerät antwortet nicht mehr
    await asyncio.sleep(2.2)            # ein Keepalive-Zyklus
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.integra_127_0_0_1_dsp_verbindung").state == "off"
    assert hass.states.get("select.integra_127_0_0_1_preset").state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_eq_card_is_served_and_registered(hass):
    """Die EQ-Karte wird als statische Datei bereitgestellt und im Frontend geladen."""
    from unittest.mock import MagicMock

    import custom_components.work_integra as wi

    assert wi.EQ_CARD_FILE.is_file()
    http = MagicMock()
    http.async_register_static_paths = AsyncMock()
    hass.http = http
    hass.config.components.add("frontend")
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
        await wi._async_register_frontend(hass)
    cfgs = [c.args[0][0] for c in http.async_register_static_paths.await_args_list]
    assert {c.url_path for c in cfgs} == {
        "/work_integra/work-integra-eq-card.js", "/work_integra/work-integra-comp-card.js",
        "/work_integra/work-integra-matrix-card.js", "/work_integra/work-integra-meter-card.js",
        "/work_integra/work-integra-strip-card.js"}
    assert all(pathlib.Path(c.path).is_file() for c in cfgs)

    urls = [c.args[1] for c in add_js.call_args_list]
    assert any(u.startswith("/work_integra/work-integra-eq-card.js?v=") for u in urls)
    assert any(u.startswith("/work_integra/work-integra-matrix-card.js?v=") for u in urls)


async def test_eq_card_skipped_without_frontend(hass):
    import custom_components.work_integra as wi

    if "frontend" in hass.config.components:
        hass.config.components.remove("frontend")
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
        await wi._async_register_frontend(hass)
    add_js.assert_not_called()


async def test_matrix_switches(hass, fake_device):
    fake, port = fake_device
    entry, mocks = await _setup(hass, port)
    coord = hass.data[DOMAIN][entry.entry_id]
    eid = "switch.integra_127_0_0_1_matrix_funk_hand_ls_mitte"
    st = hass.states.get(eid)
    assert st is not None and st.attributes["matrix_input"] == 1 and st.attributes["matrix_output"] == 2
    assert st.state == "off"   # vom Gerät gelesen: Diagonale
    assert hass.states.get("switch.integra_127_0_0_1_matrix_funk_hand_ls_vorne").state == "on"

    with patch.multiple("custom_components.work_integra.integra.IntegraClient", **mocks):
        await hass.services.async_call("switch", "turn_on", {"entity_id": eid}, blocking=True)
        await asyncio.sleep(0.1)
        assert _sets(fake)[-1] == bytes.fromhex("a600010000010100")
        assert hass.states.get(eid).state == "on"
        await coord.async_refresh()          # Gerät meldet noch den alten Stand -> Haltezeit
        await hass.async_block_till_done()
        assert hass.states.get(eid).state == "on"

        # Preset-Wechsel o. Ä.: Gerät meldet neue Matrix -> Schalter folgt nach Haltezeit
        for k in list(coord._hold):
            coord._hold[k] = (0, coord._hold[k][1])
        mocks["get_matrix_output"].side_effect = lambda out, n: {i: True for i in range(n)}
        await coord.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(eid).state == "on"
        mocks["get_matrix_output"].side_effect = lambda out, n: {i: False for i in range(n)}
        await coord.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(eid).state == "off"
        assert hass.states.get("switch.integra_127_0_0_1_matrix_funk_hand_ls_vorne").state == "off"

        # Änderung aus der Work-Software (anderer Client) -> sofort sichtbar
        other = ib.IntegraDspClient("127.0.0.1", port)
        await other.connect(keepalive=False)
        other.send_set(ib.MOD_MATRIX, ib.MATRIX_POINT, 0x0100, 1)
        await asyncio.sleep(0.2)
        await hass.async_block_till_done()
        other.close()
        assert hass.states.get(eid).state == "on"

    matrix = [s for s in hass.states.async_all("switch") if "matrix_input" in s.attributes]
    assert len(matrix) == 4
    assert await hass.config_entries.async_unload(entry.entry_id)

async def test_read_dsp_reports_eq_from_device(hass, fake_device):
    from .test_integra_bin import make_image

    fake, port = fake_device
    fake.image = make_image({(1, 2): (642, 13.0, 6.89), (1, 0): 0})
    entry, _ = await _setup(hass, port)
    events = async_capture_events(hass, EVENT_DSP_CHANGED)
    await hass.services.async_call(DOMAIN, "read_dsp", {}, blocking=True)
    await hass.async_block_till_done()
    got = {(e.data["channel"], e.data.get("band", 0), e.data["param"]): e.data["value"]
           for e in events if e.data.get("source") == "image" and e.data["side"] == "input"}
    assert got[(1, 2, "frequency")] == 642 and got[(1, 2, "gain")] == 13.0 and got[(1, 2, "q")] == 6.89
    assert got[(1, 0, "bypass")] is False
    assert len(got) == 2 * 25          # 2 Eingänge im Test
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_fader_holds_value_against_stale_poll(hass, fake_device):
    """Echtzeit-Fader: ein älterer Poll-Wert darf den gerade gesetzten Wert nicht überschreiben."""
    fake, port = fake_device
    entry, mocks = await _setup(hass, port)
    eid = "number.integra_127_0_0_1_ls_vorne_lautstarke"
    coord = hass.data[DOMAIN][entry.entry_id]
    with patch.multiple("custom_components.work_integra.integra.IntegraClient", **mocks), \
         patch("custom_components.work_integra.integra.IntegraClient.set_output_gain", AsyncMock()) as setg:
        await hass.services.async_call("number", "set_value", {"entity_id": eid, "value": -12.5}, blocking=True)
        assert hass.states.get(eid).state == "-12.5"
        await coord.async_refresh()           # Gerät meldet noch den alten Wert 0.0
        await hass.async_block_till_done()
        assert hass.states.get(eid).state == "-12.5"
        setg.assert_awaited_once_with(0, -12.5)
        # Nach Ablauf der Haltezeit gilt wieder der Gerätewert
        for k in list(coord._hold):
            coord._hold[k] = (0, coord._hold[k][1])
        await coord.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(eid).state == "0.0"
    assert await hass.config_entries.async_unload(entry.entry_id)



async def test_preset_names_and_compressor_after_recall(hass, fake_device):
    from .test_integra_bin import make_image

    fake, port = fake_device
    preset2 = make_image()
    import struct as _st
    _st.pack_into("<hHHH", preset2, ib.IMG_IN_COMP_BASE + 6, -2146, 120, 30, 1500)
    fake.presets[15] = preset2
    entry, mocks = await _setup(hass, port)
    sel = hass.states.get("select.integra_127_0_0_1_preset")
    assert sel.attributes["options"][15] == "Gottesdienst"
    events = async_capture_events(hass, EVENT_DSP_CHANGED)
    with patch.multiple("custom_components.work_integra.integra.IntegraClient", **mocks), \
         patch("custom_components.work_integra.services.asyncio.sleep", AsyncMock()):
        await hass.services.async_call("select", "select_option", {
            "entity_id": "select.integra_127_0_0_1_preset", "option": "Gottesdienst"}, blocking=True)
        await hass.async_block_till_done()
    comp = {e.data["param"]: e.data["value"] for e in events
            if e.data.get("kind") == "compressor" and e.data["channel"] == 1}
    assert comp == {"threshold": -21.46, "ratio": 1.2, "attack": 30, "release": 1500}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_meter_stream_via_websocket(hass, hass_ws_client, fake_device):
    fake, port = fake_device
    entry, mocks = await _setup(hass, port)
    coord = hass.data[DOMAIN][entry.entry_id]
    lv_in = AsyncMock(return_value={0: -12.5, 1: -60.0})
    lv_out = AsyncMock(return_value={0: -3.0, 1: -100.0})
    with patch.object(coord.client, "get_input_levels", lv_in), \
         patch.object(coord.client, "get_output_levels", lv_out):
        ws = await hass_ws_client(hass)
        await ws.send_json({"id": 5, "type": "work_integra/subscribe_meters", "interval": 0.05})
        res = await ws.receive_json()
        assert res.get("success") is True, res
        ev = await ws.receive_json()
        assert ev["type"] == "event"
        assert ev["event"]["in"] == [-12.5, -60.0] and ev["event"]["out"] == [-3.0, -100.0]
        assert ev["event"]["names"]["in"] == ["Funk Hand", "Funk Headset"]
        ev2 = await ws.receive_json()
        assert "names" not in ev2["event"]                # Namen nur einmal
        assert lv_in.await_args.kwargs.get("fast") is True
        await ws.send_json({"id": 6, "type": "unsubscribe_events", "subscription": 5})
        await ws.receive_json()
        await asyncio.sleep(0.15)
        assert coord.meters._task is None                 # Abfrage stoppt ohne Zuschauer
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reconfigure_changes_host_keeps_entities(hass, fake_device):
    _fake, port = fake_device
    entry, _mocks = await _setup(hass, port)
    eid = "number.integra_127_0_0_1_ls_vorne_lautstarke"
    from homeassistant.helpers import entity_registry as er
    ent_reg = er.async_get(hass)
    uid_before = ent_reg.async_get(eid).unique_id

    with patch.multiple("custom_components.work_integra.integra.IntegraClient", **_ascii_mocks()):
        result = await entry.start_reconfigure_flow(hass)
        assert result["step_id"] == "reconfigure"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": " 127.0.0.2 ", "port": 50000, "dsp_port": port}
        )
        await hass.async_block_till_done()
    assert result["type"] == "abort" and result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == "127.0.0.2"
    assert entry.unique_id == "127.0.0.2"
    assert entry.title == "Integra (127.0.0.2)"
    # gleiche Entität (gleiche ID und unique_id) – Dashboards bleiben gültig
    assert ent_reg.async_get(eid).unique_id == uid_before
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reconfigure_rejects_unreachable_host(hass, fake_device):
    _fake, port = fake_device
    entry, _ = await _setup(hass, port)
    from custom_components.work_integra.integra import IntegraError
    with patch.multiple("custom_components.work_integra.integra.IntegraClient",
                        connect=AsyncMock(side_effect=IntegraError("x"))):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "10.0.0.9", "port": 50000, "dsp_port": port}
        )
    assert result["type"] == "form" and result["errors"] == {"base": "cannot_connect"}
    assert entry.data["host"] == "127.0.0.1"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_eq_stream_snapshot_and_changes(hass, hass_ws_client, fake_device):
    fake, port = fake_device
    from .test_integra_bin import make_image
    fake.image = make_image(eq={(1, 2): (150, 3.0, 1.0)}, out_eq={(2, 5): (2500, -6.0, 1.4), (2, 0): 0})
    entry, _mocks = await _setup(hass, port)
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 7, "type": "work_integra/subscribe_eq"})
    assert (await ws.receive_json())["success"] is True
    snap = (await ws.receive_json())["event"]
    assert snap["available"] is True
    assert snap["names"]["out"] == ["LS Vorne", "LS Mitte"]
    out2 = snap["snapshot"]["output"]["2"]
    assert out2["bypass"] is False
    assert out2["bands"]["5"] == {"frequency": 2500, "gain": -6.0, "q": 1.4}
    assert snap["snapshot"]["input"]["1"]["bands"]["2"]["gain"] == 3.0

    # eigene Sendung über den Dienst -> sofort im Stream (für weitere Tablets)
    await hass.services.async_call(DOMAIN, "set_peq", {"side": "output", "channel": 2, "band": 5, "gain": -3.5},
                                   blocking=True)
    ev = (await ws.receive_json())["event"]
    assert ev == {"side": "output", "channel": 2, "band": 5, "param": "gain", "value": -3.5}
    await asyncio.sleep(0.1)
    assert any(ib.decode_set(p)["kind"] == "peq" and ib.decode_set(p)["side"] == "output" for p in _sets(fake))
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_dsp_entities_send_and_follow_push(hass, fake_device):
    """1.9.0: Kompressor/Filter/Delay als Entitäten – senden und folgen anderen Clients."""
    fake, port = fake_device
    entry, _ = await _setup(hass, port)

    thr = "number.integra_127_0_0_1_funk_hand_kompressor_threshold"
    hpf = "number.integra_127_0_0_1_ls_vorne_hochpass_frequenz"
    dly = "number.integra_127_0_0_1_ls_mitte_delay"
    slope = "select.integra_127_0_0_1_ls_vorne_hochpass_steilheit_db_okt"
    for eid in (thr, hpf, dly, slope):
        assert hass.states.get(eid) is not None, eid

    fake.received.clear()
    await hass.services.async_call("number", "set_value", {"entity_id": thr, "value": -12}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": hpf, "value": 80}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": dly, "value": 12}, blocking=True)
    await hass.services.async_call("select", "select_option", {"entity_id": slope, "option": "24"}, blocking=True)
    await asyncio.sleep(0.2)
    sets = [ib.decode_set(p) for p in _sets(fake)]
    got = {(d["kind"], d["channel"], d["param"], d["value"]) for d in sets}
    assert ("compressor", 1, "threshold", -12) in got
    assert ("hpf", 1, "frequency", 80) in got
    assert ("delay", 2, "delay", 12) in got
    assert ("hpf", 1, "slope", 24) in got
    assert float(hass.states.get(thr).state) == -12

    other = ib.IntegraDspClient("127.0.0.1", port)
    await other.connect(keepalive=False)
    other.set_comp_threshold(1, -30)
    other.set_hpf(1, hz=120, slope=12)
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    other.close()
    assert float(hass.states.get(thr).state) == -30
    assert float(hass.states.get(hpf).state) == 120
    assert hass.states.get(slope).state == "12"
    assert await hass.config_entries.async_unload(entry.entry_id)
