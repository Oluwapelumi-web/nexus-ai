from typing import Any

import httpx

from config.settings import settings

TIMEOUT = 15.0
DEFAULT_LIMIT = 100
MAX_LIMIT = 1000

class WalletIntelligenceError(Exception):
    """Raised when wallet intelligence retrieval fails."""

class WalletIntelligenceAgent:
    """Monitors public Solana wallet activity without controlling wallets."""

    @staticmethod
    def is_valid_address(address: str) -> bool:
        if not isinstance(address, str):
            return False

        alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

        if not 32 <= len(address) <= 44:
            return False

        number = 0

        for character in address:
            if character not in alphabet:
                return False
            number = number * 58 + alphabet.index(character)

        decoded = (
            number.to_bytes((number.bit_length() + 7) // 8, "big")
            if number
            else b""
        )

        leading_zeros = len(address) - len(address.lstrip("1"))

        return len(b"\x00" * leading_zeros + decoded) == 32

    def get_transaction_signatures(
        self,
        wallet_address: str,
        limit: int = DEFAULT_LIMIT,
    ) -> list[dict[str, Any]]:
        if not self.is_valid_address(wallet_address):
            raise WalletIntelligenceError(
                "Invalid Solana wallet address."
            )

        if not isinstance(limit, int) or isinstance(limit, bool):
            raise WalletIntelligenceError("Limit must be an integer.")

        if not 1 <= limit <= MAX_LIMIT:
            raise WalletIntelligenceError(
                f"Limit must be between 1 and {MAX_LIMIT}."
            )

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getSignaturesForAddress",
            "params": [
                wallet_address,
                {"limit": limit},
            ],
        }

        try:
            response = httpx.post(
                settings.solana_rpc_url,
                json=payload,
                timeout=TIMEOUT,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            data = response.json()

        except (httpx.HTTPError, ValueError) as exc:
            raise WalletIntelligenceError(
                f"Solana RPC request failed: {exc}"
            ) from exc

        if not isinstance(data, dict):
            raise WalletIntelligenceError(
                "Unexpected Solana RPC response."
            )

        if data.get("error"):
            raise WalletIntelligenceError(
                "Solana RPC returned an error."
            )

        result = data.get("result")

        if not isinstance(result, list):
            raise WalletIntelligenceError(
                "Unexpected transaction history response."
            )

        return [
            item for item in result
            if isinstance(item, dict)
            and isinstance(item.get("signature"), str)
        ]