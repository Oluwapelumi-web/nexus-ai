"""Read-only Raydium CPMM account resolver (official IDL 0.2.0 layout)."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from config.settings import settings


RAYDIUM_CPMM_PROGRAM = "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
IDL_VERSION = "0.2.0"
IDL_SOURCE = "https://github.com/raydium-io/raydium-idl/blob/master/raydium_cpmm/raydium_cp_swap.json"
RUST_LAYOUT_SOURCE = "https://github.com/raydium-io/raydium-cp-swap/blob/master/programs/cp-swap/src/states/pool.rs"
POOL_STATE_DISCRIMINATOR = bytes((247, 237, 227, 245, 215, 195, 222, 70))
POOL_STATE_SIZE = 637
AUTHORITY_SEED = b"vault_and_lp_mint_auth_seed"
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class RaydiumCPMMError(ValueError):
    """Invalid, incomplete, or unsupported provider/account evidence."""


def _b58decode(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise RaydiumCPMMError("Expected a non-empty Solana public key.")
    number = 0
    for char in value:
        try:
            digit = _B58.index(char)
        except ValueError as exc:
            raise RaydiumCPMMError("Invalid base58 public key.") from exc
        number = number * 58 + digit
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    raw = b"\0" * (len(value) - len(value.lstrip("1"))) + raw
    if len(raw) != 32:
        raise RaydiumCPMMError("Solana public key must decode to 32 bytes.")
    return raw


def _b58encode(raw: bytes) -> str:
    zeros = len(raw) - len(raw.lstrip(b"\0"))
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = _B58[remainder] + encoded
    return "1" * zeros + (encoded or ("" if zeros else "1"))


def _is_ed25519_point(compressed: bytes) -> bool:
    """Match Solana's compressed Edwards-Y decompression check."""
    if len(compressed) != 32:
        return False
    encoded = int.from_bytes(compressed, "little")
    sign = encoded >> 255
    y = encoded & ((1 << 255) - 1)
    p = (1 << 255) - 19
    if y >= p:
        return False
    d = (-121665 * pow(121666, p - 2, p)) % p
    yy = y * y % p
    denominator = (d * yy + 1) % p
    if denominator == 0:
        return False
    x2 = (yy - 1) * pow(denominator, p - 2, p) % p
    x = pow(x2, (p + 3) // 8, p)
    if (x * x - x2) % p:
        x = x * pow(2, (p - 1) // 4, p) % p
    if (x * x - x2) % p or (x == 0 and sign):
        return False
    return True


def _authority_address(bump: int) -> str:
    if not 0 <= bump <= 255:
        raise RaydiumCPMMError("Pool authority bump is outside u8 range.")
    program = _b58decode(RAYDIUM_CPMM_PROGRAM)
    digest = hashlib.sha256(
        AUTHORITY_SEED + bytes((bump,)) + program + b"ProgramDerivedAddress"
    ).digest()
    if _is_ed25519_point(digest):
        raise RaydiumCPMMError("Pool authority bump derives an on-curve address.")
    return _b58encode(digest)


def _canonical_authority() -> tuple[int, str]:
    for bump in range(255, -1, -1):
        try:
            return bump, _authority_address(bump)
        except RaydiumCPMMError:
            continue
    raise RaydiumCPMMError("Could not derive Raydium CPMM authority PDA.")


@dataclass(frozen=True)
class PoolState:
    token_0_vault: str
    token_1_vault: str
    lp_mint: str
    token_0_mint: str
    token_1_mint: str
    token_0_program: str
    token_1_program: str
    auth_bump: int
    lp_mint_decimals: int
    mint_0_decimals: int
    mint_1_decimals: int
    lp_supply: int


def decode_pool_state(data: bytes) -> PoolState:
    """Decode only the exact Raydium CPMM PoolState 0.2.0 packed layout."""
    if not isinstance(data, bytes) or len(data) != POOL_STATE_SIZE:
        raise RaydiumCPMMError(
            f"PoolState 0.2.0 must be exactly {POOL_STATE_SIZE} bytes."
        )
    if data[:8] != POOL_STATE_DISCRIMINATOR:
        raise RaydiumCPMMError("Unknown Raydium CPMM account discriminator.")

    def pubkey(offset: int) -> str:
        return _b58encode(data[offset:offset + 32])

    # 8-byte discriminator followed by ten packed Pubkeys.
    bump = data[328]
    decimals = data[330:333]
    supply = int.from_bytes(data[333:341], "little")
    state = PoolState(
        token_0_vault=pubkey(72),
        token_1_vault=pubkey(104),
        lp_mint=pubkey(136),
        token_0_mint=pubkey(168),
        token_1_mint=pubkey(200),
        token_0_program=pubkey(232),
        token_1_program=pubkey(264),
        auth_bump=bump,
        lp_mint_decimals=decimals[0],
        mint_0_decimals=decimals[1],
        mint_1_decimals=decimals[2],
        lp_supply=supply,
    )
    if state.token_0_program not in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        raise RaydiumCPMMError("Pool state names an unsupported token program.")
    if state.token_1_program not in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        raise RaydiumCPMMError("Pool state names an unsupported token program.")
    if state.token_0_mint == state.token_1_mint:
        raise RaydiumCPMMError("Pool state contains duplicate token mints.")
    return state


class RaydiumCPMMResolver:
    """Resolve one supplied pool address against read-only finalized RPC."""

    def __init__(self, rpc_url: str | None = None, timeout: float = 12.0):
        self.rpc_url = rpc_url or settings.solana_rpc_url
        self.timeout = timeout

    def _rpc(self, method: str, params: list, request_id: int) -> dict:
        request = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        try:
            response = httpx.post(self.rpc_url, json=request, timeout=self.timeout)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RaydiumCPMMError(f"Solana RPC {method} request failed: {exc}") from exc
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
            raise RaydiumCPMMError(f"Solana RPC {method} response is malformed.")
        if type(body.get("id")) is not int or body["id"] != request_id:
            raise RaydiumCPMMError(f"Solana RPC {method} response ID mismatch.")
        if body.get("error") is not None:
            raise RaydiumCPMMError(f"Solana RPC {method} returned an error.")
        result = body.get("result")
        if not isinstance(result, dict):
            raise RaydiumCPMMError(f"Solana RPC {method} result is missing.")
        return result

    @staticmethod
    def _slot(result: dict) -> int:
        context = result.get("context")
        slot = context.get("slot") if isinstance(context, dict) else None
        if isinstance(slot, bool) or not isinstance(slot, int) or slot <= 0:
            raise RaydiumCPMMError("RPC response has no valid context slot.")
        return slot

    @staticmethod
    def _parsed_account(account: dict, expected_owner: str, expected_type: str) -> dict:
        if not isinstance(account, dict) or account.get("owner") != expected_owner:
            raise RaydiumCPMMError("Account owner does not match expected token program.")
        data = account.get("data")
        if not isinstance(data, dict):
            raise RaydiumCPMMError("Parsed token account data is missing.")
        expected_name = "spl-token" if expected_owner == TOKEN_PROGRAM else "spl-token-2022"
        parsed = data.get("parsed")
        if data.get("program") != expected_name or not isinstance(parsed, dict):
            raise RaydiumCPMMError("Parsed token program does not match account owner.")
        if parsed.get("type") != expected_type or not isinstance(parsed.get("info"), dict):
            raise RaydiumCPMMError(f"RPC account is not a parsed {expected_type}.")
        return parsed["info"]

    def resolve(self, pool_address: str, expected_token_pair: tuple[str, str]) -> dict:
        retrieval_started_at = datetime.now(timezone.utc).isoformat()
        parsed_url = urlparse(self.rpc_url)
        evidence = {
            "status": "UNKNOWN", "pool_address": pool_address,
            "program_id": None, "idl_version": IDL_VERSION,
            "idl_source": IDL_SOURCE, "layout_source": RUST_LAYOUT_SOURCE,
            "commitment": "finalized", "provider": parsed_url.hostname or "configured Solana RPC",
            "provider_endpoint": f"{parsed_url.scheme}://{parsed_url.hostname or 'configured Solana RPC'}",
            "retrieval_started_at": retrieval_started_at,
            "context_slots": {},
            "identity_source": "on-chain account owner and decoded CPMM PoolState",
        }
        try:
            _b58decode(pool_address)
            if (not isinstance(expected_token_pair, (tuple, list)) or len(expected_token_pair) != 2
                    or expected_token_pair[0] == expected_token_pair[1]):
                raise RaydiumCPMMError("Expected token pair must contain two distinct mints.")
            for mint in expected_token_pair:
                _b58decode(mint)
            pool_result = self._rpc("getAccountInfo", [pool_address, {
                "encoding": "base64", "commitment": "finalized",
            }], 1)
            pool_slot = self._slot(pool_result)
            account = pool_result.get("value")
            if not isinstance(account, dict):
                raise RaydiumCPMMError("Pool account is missing or unavailable.")
            evidence["context_slots"]["pool"] = pool_slot
            evidence["program_id"] = account.get("owner")
            if account.get("owner") != RAYDIUM_CPMM_PROGRAM:
                raise RaydiumCPMMError("Pool account owner is not the Raydium CPMM program.")
            if account.get("address") is not None and account["address"] != pool_address:
                raise RaydiumCPMMError("Returned pool account address does not match request.")
            raw = account.get("data")
            if (not isinstance(raw, list) or len(raw) != 2 or raw[1] != "base64"
                    or not isinstance(raw[0], str)):
                raise RaydiumCPMMError("Pool account is not a base64 account payload.")
            try:
                decoded = base64.b64decode(raw[0], validate=True)
            except (ValueError, base64.binascii.Error) as exc:
                raise RaydiumCPMMError("Pool account base64 data is malformed.") from exc
            state = decode_pool_state(decoded)
            actual_pair = (state.token_0_mint, state.token_1_mint)
            if set(actual_pair) != set(expected_token_pair):
                raise RaydiumCPMMError("Decoded pool mints do not match expected token pair.")
            canonical_bump, authority = _canonical_authority()
            if state.auth_bump != canonical_bump:
                raise RaydiumCPMMError("Pool authority bump is not the canonical PDA bump.")
            evidence.update({
                "token_0_mint": state.token_0_mint, "token_1_mint": state.token_1_mint,
                "token_0_vault": state.token_0_vault, "token_1_vault": state.token_1_vault,
                "lp_mint": state.lp_mint, "pool_authority": authority,
                "lp_mint_decimals_in_pool": state.lp_mint_decimals,
                "pool_lp_supply_field": str(state.lp_supply),
            })

            addresses = [state.token_0_vault, state.token_1_vault, state.lp_mint]
            token_result = self._rpc("getMultipleAccounts", [addresses, {
                "encoding": "jsonParsed", "commitment": "finalized",
                "minContextSlot": pool_slot,
            }], 2)
            token_slot = self._slot(token_result)
            if token_slot < pool_slot:
                raise RaydiumCPMMError("Token account context predates pool state context.")
            values = token_result.get("value")
            if not isinstance(values, list) or len(values) != 3 or any(v is None for v in values):
                raise RaydiumCPMMError("RPC returned missing or incomplete vault/mint accounts.")
            evidence["context_slots"]["vaults_and_lp_mint"] = token_slot
            vaults = []
            for index, (vault, mint, token_program, decimals) in enumerate((
                (values[0], state.token_0_mint, state.token_0_program, state.mint_0_decimals),
                (values[1], state.token_1_mint, state.token_1_program, state.mint_1_decimals),
            )):
                info = self._parsed_account(vault, token_program, "account")
                if info.get("mint") != mint or info.get("owner") != authority:
                    raise RaydiumCPMMError(f"Token {index} vault mint or authority mismatch.")
                if info.get("state") != "initialized":
                    raise RaydiumCPMMError(f"Token {index} vault is not initialized.")
                amount = info.get("tokenAmount")
                if (not isinstance(amount, dict) or not isinstance(amount.get("amount"), str)
                        or not amount["amount"].isdecimal() or amount.get("decimals") != decimals):
                    raise RaydiumCPMMError(f"Token {index} vault balance data is inconsistent.")
                vaults.append({"address": addresses[index], "mint": mint,
                               "token_program": token_program, "authority": authority,
                               "amount": amount["amount"], "decimals": decimals})

            lp_info = self._parsed_account(values[2], TOKEN_PROGRAM, "mint")
            if lp_info.get("mintAuthority") != authority:
                raise RaydiumCPMMError("LP mint authority does not match CPMM pool authority.")
            supply, decimals = lp_info.get("supply"), lp_info.get("decimals")
            if (not isinstance(supply, str) or not supply.isdecimal()
                    or isinstance(decimals, bool) or not isinstance(decimals, int)
                    or not 0 <= decimals <= 255 or decimals != state.lp_mint_decimals
                    or lp_info.get("isInitialized") is not True
                    or "freezeAuthority" not in lp_info):
                raise RaydiumCPMMError("LP mint supply, decimals, or initialization is inconsistent.")
            if values[2].get("address") is not None and values[2]["address"] != state.lp_mint:
                raise RaydiumCPMMError("Returned LP mint address does not match pool state.")
            evidence.update({
                "status": "RESOLVED", "vaults": vaults,
                "lp_mint_evidence": {
                    "address": state.lp_mint, "account_owner": TOKEN_PROGRAM,
                    "token_program": "spl-token", "decimals": decimals,
                    "current_supply": supply, "mint_authority": lp_info["mintAuthority"],
                    "freeze_authority": lp_info.get("freezeAuthority"),
                },
                "identity_binding": "requested address + matching JSON-RPC id + exact program owner + IDL 0.2.0 PoolState",
            })
        except (RaydiumCPMMError, KeyError, TypeError, IndexError) as exc:
            evidence["reason"] = str(exc)
        evidence["retrieved_at"] = datetime.now(timezone.utc).isoformat()
        return evidence
