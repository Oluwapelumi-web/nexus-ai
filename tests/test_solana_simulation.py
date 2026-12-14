import base64

import pytest

from market_data.solana_simulation import (
    SolanaSimulationError,
    SolanaTransactionSimulator,
)


def unsigned_transaction(signatures=1):
    return base64.b64encode(bytes([signatures]) + bytes(64 * signatures) + b"message").decode()


def test_simulates_unsigned_transaction_without_broadcast(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"jsonrpc": "2.0", "id": 71, "result": {
                "context": {"slot": 555},
                "value": {"err": None, "logs": ["Program success"],
                          "unitsConsumed": 12000, "fee": 5000},
            }}

    def post(url, *, json, timeout):
        calls.append(json)
        return Response()

    simulator = SolanaTransactionSimulator("https://rpc.example.invalid", http_post=post)
    evidence = simulator.simulate_unsigned(unsigned_transaction(), min_context_slot=550)

    assert evidence["simulation_status"] == "SUCCESS"
    assert evidence["context_slot"] == 555
    assert evidence["transaction_signed"] is False
    assert evidence["transaction_broadcast"] is False
    assert calls[0]["method"] == "simulateTransaction"
    assert "sendTransaction" not in calls[0]["method"]
    assert calls[0]["params"][1]["sigVerify"] is False
    assert calls[0]["params"][1]["replaceRecentBlockhash"] is True
    assert calls[0]["params"][1]["minContextSlot"] == 550


@pytest.mark.parametrize("transaction", [
    "not-base64", base64.b64encode(bytes([1]) + bytes([1]) * 64 + b"message").decode(),
    base64.b64encode(bytes([1]) + bytes(64)).decode(),
])
def test_rejects_malformed_or_signed_transaction_bytes(transaction):
    simulator = SolanaTransactionSimulator("https://rpc.example.invalid", http_post=lambda *_a, **_k: None)
    with pytest.raises(SolanaSimulationError):
        simulator.simulate_unsigned(transaction)


def test_simulation_provider_error_bad_identity_and_old_context_fail_closed():
    def post_with(body):
        return lambda *_args, **_kwargs: type("Response", (), {
            "raise_for_status": lambda self: None,
            "json": lambda self: body,
        })()

    wrong_id = SolanaTransactionSimulator(
        "https://rpc.example.invalid",
        http_post=post_with({"jsonrpc": "2.0", "id": 72, "result": {}}),
    )
    with pytest.raises(SolanaSimulationError, match="invalid"):
        wrong_id.simulate_unsigned(unsigned_transaction())

    old_context = SolanaTransactionSimulator(
        "https://rpc.example.invalid",
        http_post=post_with({"jsonrpc": "2.0", "id": 71, "result": {
            "context": {"slot": 9}, "value": {"err": None, "logs": []},
        }}),
    )
    with pytest.raises(SolanaSimulationError, match="predates"):
        old_context.simulate_unsigned(unsigned_transaction(), min_context_slot=10)
