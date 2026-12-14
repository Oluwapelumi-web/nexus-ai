"""Read-only, finalized RPC evidence for fungible SPL LP-token holders.

This module measures accounts that hold LP tokens at a single context slot.
It deliberately does not decide that a pool is safe: pool inventory can be
incomplete and a pool program may retain the ability to mint more LP tokens.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from config.settings import settings
from market_data.raydium_cpmm import TOKEN_PROGRAM, _b58decode


UNSPENDABLE_TOKEN_AUTHORITIES = frozenset({
    "11111111111111111111111111111111",  # Solana System Program address
    "1nc1nerator11111111111111111111111111111111",  # canonical Solana incinerator
})


class LPHolderEvidenceError(ValueError):
    """LP holder enumeration is unavailable, mismatched, or inconsistent."""


class SolanaLPHolderVerifier:
    """Enumerate standard token accounts for a mint using finalized RPC."""

    def __init__(self, rpc_url: str | None = None, timeout: float = 12.0, http_post=None):
        self.rpc_url = rpc_url or settings.solana_rpc_url
        self.timeout = timeout
        self._http_post = http_post or httpx.post

    @staticmethod
    def _integer(value, name):
        if isinstance(value, bool):
            raise LPHolderEvidenceError(f"{name} is invalid.")
        if isinstance(value, int):
            result = value
        elif isinstance(value, str) and value.isdecimal():
            result = int(value)
        else:
            raise LPHolderEvidenceError(f"{name} is malformed.")
        if result < 0:
            raise LPHolderEvidenceError(f"{name} is negative.")
        return result

    def _request(self, program, mint, min_context_slot, request_id):
        request = {
            "jsonrpc": "2.0", "id": request_id,
            "method": "getProgramAccounts",
            "params": [program, {
                "commitment": "finalized", "encoding": "jsonParsed",
                "withContext": True, "minContextSlot": min_context_slot,
                "filters": [
                    {"dataSize": 165},
                    {"memcmp": {"offset": 0, "bytes": mint}},
                ],
            }],
        }
        response = self._http_post(self.rpc_url, json=request, timeout=self.timeout)
        response.raise_for_status()
        body = response.json()
        if (not isinstance(body, dict) or body.get("jsonrpc") != "2.0"
                or type(body.get("id")) is not int or body["id"] != request_id
                or body.get("error") is not None):
            raise LPHolderEvidenceError("RPC holder enumeration response is invalid.")
        result = body.get("result")
        if not isinstance(result, dict):
            raise LPHolderEvidenceError("RPC holder enumeration omitted context.")
        context = result.get("context")
        slot = context.get("slot") if isinstance(context, dict) else None
        if isinstance(slot, bool) or not isinstance(slot, int) or slot < min_context_slot:
            raise LPHolderEvidenceError("RPC holder enumeration context is invalid or stale.")
        accounts = result.get("value")
        if not isinstance(accounts, list):
            raise LPHolderEvidenceError("RPC holder enumeration value is malformed.")
        return slot, accounts

    def _read_mint_supply(self, mint, min_context_slot, request_id):
        request = {
            "jsonrpc": "2.0", "id": request_id,
            "method": "getMultipleAccounts",
            "params": [[mint], {
                "commitment": "finalized", "encoding": "jsonParsed",
                "minContextSlot": min_context_slot,
            }],
        }
        response = self._http_post(self.rpc_url, json=request, timeout=self.timeout)
        response.raise_for_status()
        body = response.json()
        if (not isinstance(body, dict) or body.get("jsonrpc") != "2.0"
                or type(body.get("id")) is not int or body["id"] != request_id
                or body.get("error") is not None):
            raise LPHolderEvidenceError("RPC mint supply response is invalid.")
        result = body.get("result")
        context = result.get("context") if isinstance(result, dict) else None
        slot = context.get("slot") if isinstance(context, dict) else None
        values = result.get("value") if isinstance(result, dict) else None
        if (isinstance(slot, bool) or not isinstance(slot, int) or slot < min_context_slot
                or not isinstance(values, list) or len(values) != 1
                or not isinstance(values[0], dict)):
            raise LPHolderEvidenceError("RPC mint supply read is incomplete or stale.")
        account = values[0]
        data = account.get("data")
        parsed = data.get("parsed") if isinstance(data, dict) else None
        info = parsed.get("info") if isinstance(parsed, dict) else None
        if (account.get("owner") != TOKEN_PROGRAM or not isinstance(info, dict)
                or data.get("program") != "spl-token" or parsed.get("type") != "mint"):
            raise LPHolderEvidenceError("RPC did not return the expected standard SPL mint.")
        decimals = info.get("decimals")
        if isinstance(decimals, bool) or not isinstance(decimals, int):
            raise LPHolderEvidenceError("RPC mint decimals are malformed.")
        return slot, self._integer(info.get("supply"), "current LP mint supply"), decimals

    def enumerate(self, mint: str, supply: str | int, decimals: int,
                  *, min_context_slot: int, token_program: str = TOKEN_PROGRAM,
                  mint_authority: str | None = None) -> dict:
        retrieved_at = datetime.now(timezone.utc).isoformat()
        endpoint = urlparse(self.rpc_url)
        evidence = {
            "status": "UNKNOWN", "mint_address": mint, "token_program": token_program,
            "provider": endpoint.hostname or "configured Solana RPC",
            "provider_endpoint": f"{endpoint.scheme}://{endpoint.hostname or 'configured Solana RPC'}",
            "commitment": "finalized", "retrieved_at": retrieved_at,
            "minimum_context_slot": min_context_slot,
            "unspendable_authorities": sorted(UNSPENDABLE_TOKEN_AUTHORITIES),
            "limitation": (
                "This is a single-slot fungible token-account snapshot. It does not prove "
                "all token pools are indexed, a mint authority is revoked, or a pool is locked."
            ),
        }
        try:
            _b58decode(mint)
            if token_program != TOKEN_PROGRAM:
                raise LPHolderEvidenceError(
                    "Complete holder enumeration is only implemented for standard SPL Token accounts."
                )
            expected_supply = self._integer(supply, "LP mint supply")
            if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 255:
                raise LPHolderEvidenceError("LP mint decimals are invalid.")
            slot, accounts = self._request(token_program, mint, min_context_slot, 40)
            total = 0
            burned = 0
            burn_accounts = 0
            seen = set()
            for record in accounts:
                if not isinstance(record, dict):
                    raise LPHolderEvidenceError("RPC returned a malformed token account record.")
                address = record.get("pubkey")
                account = record.get("account")
                if not isinstance(address, str) or address in seen:
                    raise LPHolderEvidenceError("RPC token account identity is missing or duplicated.")
                _b58decode(address)
                seen.add(address)
                if not isinstance(account, dict) or account.get("owner") != token_program:
                    raise LPHolderEvidenceError("LP token account program ownership is inconsistent.")
                data = account.get("data")
                parsed = data.get("parsed") if isinstance(data, dict) else None
                info = parsed.get("info") if isinstance(parsed, dict) else None
                expected_name = "spl-token" if token_program == TOKEN_PROGRAM else "spl-token-2022"
                if (not isinstance(info, dict) or data.get("program") != expected_name
                        or parsed.get("type") != "account" or info.get("mint") != mint):
                    raise LPHolderEvidenceError("RPC token account mint or parsed type is inconsistent.")
                amount_data = info.get("tokenAmount")
                if (not isinstance(amount_data, dict)
                        or amount_data.get("decimals") != decimals):
                    raise LPHolderEvidenceError("LP account amount decimals are inconsistent.")
                amount = self._integer(amount_data.get("amount"), "LP account amount")
                if info.get("state") not in ("initialized", "frozen"):
                    raise LPHolderEvidenceError("LP token account state is unsupported.")
                holder = info.get("owner")
                if not isinstance(holder, str) or "delegate" not in info:
                    raise LPHolderEvidenceError("LP account authority is missing.")
                _b58decode(holder)
                delegate = info.get("delegate")
                if holder in UNSPENDABLE_TOKEN_AUTHORITIES and delegate in (None, ""):
                    burned += amount
                    burn_accounts += 1
                total += amount
            mint_slot, latest_supply, latest_decimals = self._read_mint_supply(
                mint, slot, 41,
            )
            if latest_decimals != decimals:
                raise LPHolderEvidenceError("LP mint decimals changed during holder enumeration.")
            evidence.update({
                "status": "VERIFIED" if total == latest_supply == expected_supply else (
                    "INCOMPLETE" if total != latest_supply else "INCONSISTENT"
                ),
                "context_slot": slot,
                "mint_context_slot": mint_slot,
                "account_count": len(accounts),
                "enumerated_total_raw": str(total),
                "mint_supply_raw": str(expected_supply),
                "latest_mint_supply_raw": str(latest_supply),
                "supply_matches_enumeration": total == latest_supply,
                "supply_matches_pool_resolution": expected_supply == latest_supply,
                "unspendable_authority_amount_raw": str(burned),
                "unspendable_authority_account_count": burn_accounts,
                "unspendable_authority_share_pct": (100.0 * burned / total) if total else None,
                "all_current_supply_at_unspendable_authorities": total > 0 and burned == total,
                "future_minting_possible": mint_authority is not None,
                "permanent_burn_proven": (
                    total > 0 and burned == total and mint_authority is None
                ),
            })
            if total != latest_supply:
                evidence["reason"] = "Enumerated account balances do not equal the mint supply."
            elif expected_supply != latest_supply:
                evidence["reason"] = "LP mint supply changed since pool resolution."
        except (LPHolderEvidenceError, ValueError, TypeError, KeyError, IndexError,
                httpx.HTTPError) as exc:
            evidence["reason"] = str(exc) if isinstance(exc, LPHolderEvidenceError) else (
                f"Finalized RPC holder enumeration failed ({type(exc).__name__})."
            )
        evidence["observed_at"] = datetime.now(timezone.utc).isoformat()
        return evidence
