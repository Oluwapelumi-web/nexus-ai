from datetime import datetime, timezone
import math
from typing import Callable

import httpx

from config.settings import settings
from market_data.rugcheck_client import RugCheckAPIError, RugCheckClient


class TokenSafetyInspectorError(Exception):
    """Raised when token safety inspection cannot be performed."""


class TokenSafetyInspector:
    """
    Collects sourced token-safety evidence.

    A reported LP percentage is not treated as independent proof of a lock
    or burn. Missing or unverified evidence remains UNKNOWN.
    """

    TOKEN_PROGRAMS = {
        "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    }
    TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

    def __init__(
        self,
        rpc_url: str | None = None,
        rugcheck_client=None,
        honeypot_provider: Callable | None = None,
        timeout: float = 12.0,
        max_provider_age_seconds: int = 300,
    ):
        self.rpc_url = rpc_url or settings.solana_rpc_url
        self.rugcheck = rugcheck_client or RugCheckClient(timeout=timeout)
        self.honeypot_provider = honeypot_provider
        self.timeout = timeout
        self.max_provider_age_seconds = max_provider_age_seconds

    @staticmethod
    def _unknown_check(reason: str, source: str) -> dict:
        return {
            "value": None,
            "status": "UNKNOWN",
            "source": source,
            "reason": reason,
        }

    @staticmethod
    def _check(value: bool, source: str, reason: str) -> dict:
        return {
            "value": value,
            "status": "PASS" if value else "FAIL",
            "source": source,
            "reason": reason,
        }

    @staticmethod
    def _parse_timestamp(value):
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
        return parsed

    def _get_mint_authorities(self, mint_address: str) -> dict:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [
                mint_address,
                {"encoding": "jsonParsed", "commitment": "finalized"},
            ],
        }

        try:
            response = httpx.post(
                self.rpc_url, json=payload, timeout=self.timeout
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TokenSafetyInspectorError(
                f"Solana RPC request failed: {exc}"
            ) from exc

        if not isinstance(body, dict) or body.get("error"):
            raise TokenSafetyInspectorError("Solana RPC returned an error.")

        result = body.get("result")
        if not isinstance(result, dict):
            raise TokenSafetyInspectorError("Solana RPC response has no result.")

        context = result.get("context")
        slot = context.get("slot") if isinstance(context, dict) else None
        if isinstance(slot, bool) or not isinstance(slot, int) or slot <= 0:
            raise TokenSafetyInspectorError(
                "Solana RPC did not provide a valid context slot."
            )

        account = result.get("value")
        if not isinstance(account, dict):
            raise TokenSafetyInspectorError(
                "Mint account does not exist or is unavailable."
            )

        owner = account.get("owner")
        if owner not in self.TOKEN_PROGRAMS:
            raise TokenSafetyInspectorError(
                "Account is not owned by a recognized Solana token program."
            )

        data = account.get("data")
        if not isinstance(data, dict):
            raise TokenSafetyInspectorError(
                "RPC did not return parsed mint-account data."
            )

        program = data.get("program")
        parsed = data.get("parsed")
        if (
            program not in ("spl-token", "spl-token-2022")
            or not isinstance(parsed, dict)
            or parsed.get("type") != "mint"
        ):
            raise TokenSafetyInspectorError(
                "RPC response is not a parsed SPL mint account."
            )

        info = parsed.get("info")
        if not isinstance(info, dict):
            raise TokenSafetyInspectorError("Parsed mint data is incomplete.")

        if "mintAuthority" not in info or "freezeAuthority" not in info:
            raise TokenSafetyInspectorError(
                "Mint authority fields are incomplete."
            )

        mint_authority = info["mintAuthority"]
        freeze_authority = info["freezeAuthority"]
        for field, value in (
            ("mintAuthority", mint_authority),
            ("freezeAuthority", freeze_authority),
        ):
            if value is not None and (
                not isinstance(value, str) or not value.strip()
            ):
                raise TokenSafetyInspectorError(
                    f"{field} has an invalid format."
                )

        extensions = info.get("extensions")
        if program == "spl-token-2022":
            if not isinstance(extensions, list):
                extensions = None
        else:
            extensions = []

        return {
            "mint_authority": mint_authority,
            "freeze_authority": freeze_authority,
            "program": program,
            "owner": owner,
            "slot": slot,
            "commitment": "finalized",
            "extensions": extensions,
        }

    @staticmethod
    def _assess_extensions(mint: dict) -> dict:
        if mint["program"] != "spl-token-2022":
            return {
                "status": "PASS",
                "extensions": [],
                "reasons": ["Legacy SPL Token mint; Token-2022 extensions do not apply."],
            }

        extensions = mint.get("extensions")
        if not isinstance(extensions, list):
            return {
                "status": "UNKNOWN",
                "extensions": None,
                "reasons": [
                    "RPC did not provide parsed Token-2022 extension metadata."
                ],
            }

        names = []
        reasons = []
        status = "PASS"

        for item in extensions:
            if not isinstance(item, dict):
                status = "UNKNOWN"
                reasons.append("An extension entry had an invalid structure.")
                continue

            name = item.get("extension")
            if not isinstance(name, str) or not name.strip():
                status = "UNKNOWN"
                reasons.append("An extension had no recognized name.")
                continue

            names.append(name)
            normalized = "".join(
                char.lower() for char in name if char.isalnum()
            )
            state = item.get("state")
            state = state if isinstance(state, dict) else {}

            if normalized == "nontransferable":
                status = "FAIL"
                reasons.append(
                    "Non-transferable extension detected; ordinary token selling may be impossible."
                )
            elif normalized == "defaultaccountstate":
                account_state = str(state.get("state", "")).lower()
                if account_state == "frozen":
                    status = "FAIL"
                    reasons.append(
                        "Default account state is frozen; transferability is restricted."
                    )
                elif status != "FAIL":
                    status = "UNKNOWN"
                    reasons.append(
                        "Default account-state extension requires further review."
                    )
            elif normalized in {
                "permanentdelegate",
                "transferhook",
                "transferfeeconfig",
                "confidentialtransfermint",
                "confidentialtransferfeeconfig",
            }:
                if status != "FAIL":
                    status = "UNKNOWN"
                reasons.append(
                    f"{name} extension requires additional authority and sellability review."
                )

        if not reasons:
            reasons.append("No recognized high-risk Token-2022 extensions were reported.")

        return {
            "status": status,
            "extensions": names,
            "reasons": reasons,
        }

    def _get_lp_evidence(self, mint_address: str) -> dict:
        try:
            result = self.rugcheck.get_token_report_summary(mint_address)
        except Exception as exc:
            return {
                "check": self._unknown_check(str(exc), "RugCheck"),
                "evidence": None,
            }

        if not isinstance(result, dict):
            return {
                "check": self._unknown_check(
                    "RugCheck response was not a dictionary.", "RugCheck"
                ),
                "evidence": None,
            }

        report = result.get("report")
        if not isinstance(report, dict):
            return {
                "check": self._unknown_check(
                    "RugCheck report body is unavailable.", "RugCheck"
                ),
                "evidence": result,
            }

        locked_pct = report.get("lpLockedPct")
        evidence = {
            "source": result.get("source"),
            "mint_address": result.get("mint_address"),
            "fetched_at": result.get("fetched_at"),
            "reported_lp_locked_pct": locked_pct,
            "risks": report.get("risks"),
            "score": report.get("score"),
            "score_normalised": report.get("score_normalised"),
            "verification_status": "NOT_INDEPENDENTLY_VERIFIED",
        }

        return {
            "check": self._unknown_check(
                "RugCheck's reported LP percentage is not independent proof "
                "that all relevant liquidity is locked or burned.",
                "RugCheck report summary",
            ),
            "evidence": evidence,
        }

    def _get_honeypot_check(self, mint_address: str) -> dict:
        if self.honeypot_provider is None:
            return self._unknown_check(
                "No independent honeypot verification provider is configured.",
                "none",
            )

        try:
            result = self.honeypot_provider(mint_address)
        except Exception as exc:
            return self._unknown_check(
                f"Honeypot provider failed: {exc}", "configured_provider"
            )

        if not isinstance(result, dict):
            return self._unknown_check(
                "Honeypot provider returned an invalid response.",
                "configured_provider",
            )

        passed = result.get("passed")
        source = result.get("source")
        reported_mint = result.get("mint_address")
        checked_at = self._parse_timestamp(result.get("checked_at"))

        if reported_mint != mint_address:
            return self._unknown_check(
                "Provider evidence does not identify the requested mint.",
                "configured_provider",
            )
        if not isinstance(source, str) or not source.strip():
            return self._unknown_check(
                "Provider did not identify its evidence source.",
                "configured_provider",
            )
        if checked_at is None:
            return self._unknown_check(
                "Provider did not provide a timezone-aware check timestamp.",
                source,
            )

        age = (datetime.now(timezone.utc) - checked_at).total_seconds()
        if age < -30 or age > self.max_provider_age_seconds:
            return self._unknown_check(
                "Honeypot evidence is outside the permitted freshness window.",
                source,
            )

        if passed is True:
            return self._check(
                True, source, "Provider explicitly passed the requested mint."
            )
        if passed is False:
            return self._check(
                False, source, "Provider explicitly failed the requested mint."
            )

        return self._unknown_check(
            "Provider did not return a literal boolean result.", source
        )

    def inspect(self, mint_address: str) -> dict:
        RugCheckClient._validate_mint(mint_address)
        checked_at = datetime.now(timezone.utc).isoformat()

        try:
            mint = self._get_mint_authorities(mint_address)
            mint_check = self._check(
                mint["mint_authority"] is None,
                "Solana RPC getAccountInfo",
                "Mint authority is revoked."
                if mint["mint_authority"] is None
                else "Mint authority is still assigned.",
            )
            freeze_check = self._check(
                mint["freeze_authority"] is None,
                "Solana RPC getAccountInfo",
                "Freeze authority is revoked."
                if mint["freeze_authority"] is None
                else "Freeze authority is still assigned.",
            )
            extension_result = self._assess_extensions(mint)
            rpc_evidence = {
                "owner": mint["owner"],
                "token_program": mint["program"],
                "slot": mint["slot"],
                "commitment": mint["commitment"],
                "mint_authority": mint["mint_authority"],
                "freeze_authority": mint["freeze_authority"],
                "extensions": mint["extensions"],
            }
        except TokenSafetyInspectorError as exc:
            mint_check = self._unknown_check(
                str(exc), "Solana RPC getAccountInfo"
            )
            freeze_check = self._unknown_check(
                str(exc), "Solana RPC getAccountInfo"
            )
            extension_result = {
                "status": "UNKNOWN",
                "extensions": None,
                "reasons": [str(exc)],
            }
            rpc_evidence = None

        lp_result = self._get_lp_evidence(mint_address)
        honeypot_check = self._get_honeypot_check(mint_address)

        checks = {
            "mint_authority_revoked": mint_check,
            "freeze_authority_revoked": freeze_check,
            "lp_locked_or_burned": lp_result["check"],
            "honeypot_check_passed": honeypot_check,
            "token2022_extensions": {
                "value": extension_result["status"] == "PASS",
                "status": extension_result["status"],
                "source": "Solana RPC parsed mint account",
                "reason": "; ".join(extension_result["reasons"]),
            },
        }

        values = [
            mint_check["value"],
            freeze_check["value"],
            lp_result["check"]["value"],
            honeypot_check["value"],
        ]
        statuses = [item["status"] for item in checks.values()]

        if any(value is False for value in values) or "FAIL" in statuses:
            status = "FAIL"
        elif any(value is None for value in values) or "UNKNOWN" in statuses:
            status = "UNKNOWN"
        else:
            status = "PASS"

        return {
            "token_address": mint_address,
            "checked_at": checked_at,
            "status": status,
            "execution_safety_verified": status == "PASS",
            "mint_authority_revoked": mint_check["value"],
            "freeze_authority_revoked": freeze_check["value"],
            "lp_locked_or_burned": lp_result["check"]["value"],
            "honeypot_check_passed": honeypot_check["value"],
            "checks": checks,
            "evidence": {
                "solana_rpc": rpc_evidence,
                "rugcheck": lp_result["evidence"],
                "token2022_extensions": extension_result,
            },
        }
