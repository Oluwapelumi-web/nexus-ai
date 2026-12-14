from datetime import datetime, timezone
import math
from urllib.parse import urlparse

import httpx


class RugCheckAPIError(Exception):
    """Raised when RugCheck cannot provide a valid response."""


class RugCheckClient:
    BASE_URL = "https://api.rugcheck.xyz/v1"
    ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    REPORT_TIMESTAMP_FIELDS = (
        "createdAt",
        "updatedAt",
        "lastUpdated",
        "reportTimestamp",
        "timestamp",
    )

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
        # The full report includes its mint identifier. The summary endpoint
        # does not consistently echo one, so it cannot be identity-verified.
        url = f"{self.BASE_URL}/tokens/{mint_address}/report"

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

        reported_mint = payload.get("mint")
        if reported_mint != mint_address:
            raise RugCheckAPIError(
                "RugCheck report does not identify the requested mint."
            )

        risks = payload.get("risks")
        if not isinstance(risks, list) or any(
            not isinstance(risk, dict)
            or not isinstance(risk.get("name"), str)
            or not risk["name"].strip()
            for risk in risks
        ):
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

        for field in ("score", "score_normalised"):
            value = payload.get(field)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise RugCheckAPIError(
                    f"RugCheck returned an invalid {field} value."
                )

        report_timestamp_field = next(
            (field for field in self.REPORT_TIMESTAMP_FIELDS if field in payload),
            None,
        )
        report_timestamp = (
            payload[report_timestamp_field]
            if report_timestamp_field is not None
            else None
        )
        provider = urlparse(self.BASE_URL).hostname
        retrieved_at = datetime.now(timezone.utc).isoformat()

        return {
            "source": "RugCheck",
            "provider": provider,
            "provider_url": self.BASE_URL,
            "mint_address": mint_address,
            "retrieved_at": retrieved_at,
            # Retain the old key for callers while making its meaning explicit.
            "fetched_at": retrieved_at,
            "report_timestamp": report_timestamp,
            "report_timestamp_field": report_timestamp_field,
            "report": payload,
        }
