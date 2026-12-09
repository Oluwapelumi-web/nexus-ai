from datetime import datetime, timezone
import math

import httpx


class RugCheckAPIError(Exception):
    """Raised when RugCheck cannot provide a valid response."""


class RugCheckClient:
    BASE_URL = "https://api.rugcheck.xyz/v1"
    ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

    def __init__(self, timeout: float = 12.0):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("Timeout must be a positive number.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be a positive finite number.")
        self.timeout = float(timeout)

    @classmethod
    def _validate_mint(cls, mint_address: str) -> None:
        if not isinstance(mint_address, str) or not mint_address:
            raise RugCheckAPIError("Invalid Solana mint address.")

        number = 0
        for char in mint_address:
            if char not in cls.ALPHABET:
                raise RugCheckAPIError("Invalid Solana mint address.")
            number = number * 58 + cls.ALPHABET.index(char)

        decoded = (
            number.to_bytes((number.bit_length() + 7) // 8, "big")
            if number else b""
        )
        leading_zeroes = len(mint_address) - len(mint_address.lstrip("1"))
        if len(decoded) + leading_zeroes != 32:
            raise RugCheckAPIError(
                "Mint address does not decode to a 32-byte Solana public key."
            )

    def get_token_report_summary(self, mint_address: str) -> dict:
        self._validate_mint(mint_address)
        url = f"{self.BASE_URL}/tokens/{mint_address}/report/summary"

        try:
            response = httpx.get(
                url,
                headers={"accept": "application/json"},
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RugCheckAPIError(
                f"RugCheck request failed: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise RugCheckAPIError("RugCheck returned an invalid report.")

        risks = payload.get("risks")
        if risks is not None and not isinstance(risks, list):
            raise RugCheckAPIError("RugCheck returned an invalid risks field.")

        locked_pct = payload.get("lpLockedPct")
        if locked_pct is not None:
            if (
                isinstance(locked_pct, bool)
                or not isinstance(locked_pct, (int, float))
                or not math.isfinite(locked_pct)
                or not 0 <= locked_pct <= 100
            ):
                raise RugCheckAPIError(
                    "RugCheck returned an invalid lpLockedPct value."
                )

        return {
            "source": "RugCheck",
            "mint_address": mint_address,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "report": payload,
        }
