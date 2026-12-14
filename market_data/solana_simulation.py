"""Unsigned, non-broadcast Solana transaction simulation over JSON-RPC."""

from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from config.settings import settings


class SolanaSimulationError(ValueError):
    """The simulation request or provider result is invalid or unavailable."""


def _shortvec(data: bytes) -> tuple[int, int]:
    value = 0
    shift = 0
    for offset, byte in enumerate(data[:3]):
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset + 1
        shift += 7
    raise SolanaSimulationError("Transaction signature vector is malformed.")


def _validate_unsigned_transaction(encoded: str) -> bytes:
    if not isinstance(encoded, str) or not encoded:
        raise SolanaSimulationError("Unsigned transaction is missing.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SolanaSimulationError("Unsigned transaction is not valid base64.") from exc
    if not raw or len(raw) > 1232:
        raise SolanaSimulationError("Unsigned transaction size is outside Solana limits.")
    count, prefix = _shortvec(raw)
    if count < 1 or count > 32:
        raise SolanaSimulationError("Transaction signer count is outside supported limits.")
    signature_end = prefix + count * 64
    if signature_end >= len(raw):
        raise SolanaSimulationError("Transaction message is truncated.")
    if any(raw[prefix:signature_end]):
        raise SolanaSimulationError("Signed transaction input is rejected; simulation accepts unsigned bytes only.")
    return raw


class SolanaTransactionSimulator:
    """Submit only unsigned bytes to simulateTransaction; never sendTransaction."""

    def __init__(self, rpc_url: str | None = None, timeout: float = 12.0,
                 http_post=None):
        self.rpc_url = rpc_url or settings.solana_rpc_url
        self.timeout = timeout
        self._http_post = http_post or httpx.post

    def simulate_unsigned(self, encoded_transaction: str, *, min_context_slot: int | None = None,
                          commitment: str = "confirmed") -> dict:
        raw = _validate_unsigned_transaction(encoded_transaction)
        if commitment not in ("confirmed", "finalized"):
            raise SolanaSimulationError("Simulation commitment must be confirmed or finalized.")
        config = {
            "encoding": "base64", "commitment": commitment,
            "replaceRecentBlockhash": True, "sigVerify": False,
            "innerInstructions": True,
        }
        if min_context_slot is not None:
            if isinstance(min_context_slot, bool) or not isinstance(min_context_slot, int) or min_context_slot <= 0:
                raise SolanaSimulationError("Minimum context slot is invalid.")
            config["minContextSlot"] = min_context_slot
        request = {
            "jsonrpc": "2.0", "id": 71, "method": "simulateTransaction",
            "params": [base64.b64encode(raw).decode("ascii"), config],
        }
        try:
            response = self._http_post(self.rpc_url, json=request, timeout=self.timeout)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise SolanaSimulationError(
                f"Solana transaction simulation request failed ({type(exc).__name__})."
            ) from exc
        if (not isinstance(body, dict) or body.get("jsonrpc") != "2.0"
                or type(body.get("id")) is not int or body["id"] != request["id"]
                or body.get("error") is not None):
            raise SolanaSimulationError("Solana transaction simulation response is invalid.")
        result = body.get("result")
        context = result.get("context") if isinstance(result, dict) else None
        value = result.get("value") if isinstance(result, dict) else None
        slot = context.get("slot") if isinstance(context, dict) else None
        if (isinstance(slot, bool) or not isinstance(slot, int) or slot <= 0
                or not isinstance(value, dict) or not isinstance(value.get("logs"), list)):
            raise SolanaSimulationError("Solana simulation result is incomplete.")
        if min_context_slot is not None and slot < min_context_slot:
            raise SolanaSimulationError("Solana simulation result predates the required context slot.")
        units = value.get("unitsConsumed")
        fee = value.get("fee")
        if units is not None and (isinstance(units, bool) or not isinstance(units, int) or units < 0):
            raise SolanaSimulationError("Solana simulation compute units are malformed.")
        if fee is not None and (isinstance(fee, bool) or not isinstance(fee, int) or fee < 0):
            raise SolanaSimulationError("Solana simulation fee is malformed.")
        hostname = urlparse(self.rpc_url).hostname
        return {
            "provider": "Solana JSON-RPC simulateTransaction",
            "provider_endpoint": f"{urlparse(self.rpc_url).scheme}://{hostname or 'configured Solana RPC'}",
            "commitment": commitment, "context_slot": slot,
            "simulated_at": datetime.now(timezone.utc).isoformat(),
            "err": value.get("err"),
            "logs": [line[:500] for line in value["logs"][:100] if isinstance(line, str)],
            "units_consumed": units, "fee_lamports": fee,
            "replacement_blockhash": value.get("replacementBlockhash"),
            "simulation_status": "SUCCESS" if value.get("err") is None else "FAILED",
            "transaction_signed": False, "transaction_broadcast": False,
        }
