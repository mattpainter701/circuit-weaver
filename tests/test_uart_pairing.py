from circuit_weaver.component_db import ComponentDef, PinDef
from circuit_weaver.validator import _validate_bus_completeness


def _part(
    ref: str,
    pins: list[PinDef],
    pin_nets: dict[str, str] | None = None,
    *,
    description: str = "",
    category: str = "digital",
    explicit_no_connects: set[str] | None = None,
) -> ComponentDef:
    return ComponentDef(
        mpn=ref,
        ref_prefix="U",
        source_ref=ref,
        description=description,
        category=category,
        pins=pins,
        pin_nets=pin_nets or {},
        explicit_no_connects=explicit_no_connects or set(),
    )


def _uart_issues(parts: list[ComponentDef]):
    return [issue for issue in _validate_bus_completeness(parts) if issue.code == "uart-unpaired"]


def test_reports_real_unpaired_uart_tx_and_plain_tx() -> None:
    for name, net in (("TXD", "UART0_TX"), ("TX", "TX")):
        part = _part("U1", [PinDef("1", name, "output", "R")], {"1": net})
        issues = _uart_issues([part])
        assert len(issues) == 1
        assert net in issues[0].message


def test_matching_plain_tx_rx_and_multiplexed_uart_pin_pass() -> None:
    tx = _part("U1", [PinDef("1", "GPIO17/TXD", "output", "R")], {"1": "UART0_TX"})
    rx = _part("U2", [PinDef("1", "RXD", "input", "L")], {"1": "UART0_RX"})
    assert not _uart_issues([tx, rx])

    plain_tx = _part("U3", [PinDef("1", "TX", "output", "R")], {"1": "TX"})
    plain_rx = _part("U4", [PinDef("1", "RX", "input", "L")], {"1": "RX"})
    assert not _uart_issues([plain_tx, plain_rx])


def test_explicit_unused_companion_uart_rx_allows_one_way_tx() -> None:
    transmitter = _part("U1", [PinDef("1", "TXD0", "output", "R")], {"1": "UART0_TX"})
    unused_receiver = _part("U2", [PinDef("1", "RXD0", "input", "L")], explicit_no_connects={"1"})
    assert len(_uart_issues([transmitter, unused_receiver])) == 1
    unused_receiver.pin_nets["2"] = "UART0_TX"
    unused_receiver.pins.append(PinDef("2", "DIN", "input", "L"))
    assert not _uart_issues([transmitter, unused_receiver])

    unrelated_receiver = _part("U3", [PinDef("1", "RXD1", "input", "L")], explicit_no_connects={"1"})
    unrelated_receiver.pin_nets["2"] = "UART0_TX"
    unrelated_receiver.pins.append(PinDef("2", "DIN", "input", "L"))
    assert len(_uart_issues([transmitter, unrelated_receiver])) == 1


def test_rmii_can_and_sfp_transmit_names_are_not_uart() -> None:
    rmii = _part("U1", [PinDef("1", "RMII_TXD0", "output", "R")], {"1": "RMII_TXD0"})
    can = _part(
        "U2",
        [PinDef("1", "TXD", "output", "R")],
        {"1": "CAN_TXD"},
        category="interface",
    )
    sfp = _part("J1", [PinDef("1", "TX_DISABLE", "input", "L")], {"1": "SFP_TX_DISABLE"}, category="connector")
    assert not _uart_issues([rmii, can, sfp])


def test_net_candidate_replacement_must_change_the_tx_label() -> None:
    part = _part("U1", [PinDef("1", "TXD", "output", "R")], {"1": "TXD"})
    assert len(_uart_issues([part])) == 1


def test_local_nc_does_not_mask_missing_companion_on_mixed_protocol_mcu():
    mcu = _part(
        "U1",
        [PinDef("1", "USART2_TX", "output", "R"), PinDef("2", "USART2_RX", "input", "L")],
        {"1": "USART2_TX"},
        description="MCU with CAN and Ethernet",
        explicit_no_connects={"2"},
    )
    assert len(_uart_issues([mcu])) == 1
