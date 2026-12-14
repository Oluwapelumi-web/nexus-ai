from datetime import datetime, timezone
import math
from typing import Callable
from urllib.parse import urlparse

import httpx

from config.settings import settings
from market_data.rugcheck_client import RugCheckAPIError, RugCheckClient
from market_data.raydium_cpmm import RaydiumCPMMResolver
from market_data.solana_lp_holders import SolanaLPHolderVerifier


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
    TOKEN_PROGRAM_BY_PARSED_NAME = {
        "spl-token": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "spl-token-2022": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    }
    # Extensions not on an explicit review list must not inherit a PASS.
    REVIEWED_TOKEN_2022_EXTENSIONS = frozenset()

    def __init__(
        self,
        rpc_url: str | None = None,
        rugcheck_client=None,
        honeypot_provider: Callable | None = None,
        timeout: float = 12.0,
        max_provider_age_seconds: int = 300,
        raydium_cpmm_resolver=None,
        lp_holder_verifier=None,
    ):
        self.rpc_url = rpc_url or settings.solana_rpc_url
        self.rugcheck = rugcheck_client or RugCheckClient(timeout=timeout)
        self.honeypot_provider = honeypot_provider
        self.timeout = timeout
        self.max_provider_age_seconds = max_provider_age_seconds
        self.raydium_cpmm_resolver = (
            raydium_cpmm_resolver or RaydiumCPMMResolver(
                rpc_url=self.rpc_url, timeout=timeout
            )
        )
        self.lp_holder_verifier = lp_holder_verifier or SolanaLPHolderVerifier(
            rpc_url=self.rpc_url, timeout=timeout,
        )

    def _resolve_raydium_inventory(self, mint_address, pool_inventory):
        results = []
        pools = pool_inventory.get("pools") if isinstance(pool_inventory, dict) else None
        if not isinstance(pools, list):
            return results
        for pool in pools:
            if not isinstance(pool, dict) or str(pool.get("dex", "")).lower() != "raydium":
                continue
            pair_address = pool.get("pair_address")
            payload = pool.get("source_payload")
            base = payload.get("baseToken") if isinstance(payload, dict) else None
            quote = payload.get("quoteToken") if isinstance(payload, dict) else None
            base_mint = base.get("address") if isinstance(base, dict) else None
            quote_mint = quote.get("address") if isinstance(quote, dict) else None
            if mint_address not in (base_mint, quote_mint):
                results.append({
                    "status": "UNKNOWN", "pool_address": pair_address,
                    "reason": "DexScreener payload does not establish the expected token pair.",
                    "dex_label_hint": "raydium",
                })
                continue
            try:
                record = self.raydium_cpmm_resolver.resolve(
                    pair_address, (base_mint, quote_mint)
                )
            except Exception as exc:
                record = {
                    "status": "UNKNOWN", "pool_address": pair_address,
                    "reason": f"Raydium CPMM resolver failed: {exc}",
                }
            # The indexed label is provenance only; the resolver must establish
            # identity from the owner and decoded on-chain account.
            record = dict(record) if isinstance(record, dict) else {
                "status": "UNKNOWN", "pool_address": pair_address,
                "reason": "Raydium CPMM resolver returned malformed evidence.",
            }
            if record.get("status") not in ("RESOLVED", "UNKNOWN"):
                record = {
                    "status": "UNKNOWN", "pool_address": pair_address,
                    "reason": "Raydium CPMM resolver returned an unsupported status.",
                }
            lp_mint = record.get("lp_mint_evidence")
            context_slots = record.get("context_slots")
            if record.get("status") == "RESOLVED" and isinstance(lp_mint, dict):
                try:
                    minimum_slot = max(
                        value for value in context_slots.values()
                        if isinstance(value, int) and not isinstance(value, bool)
                    ) if isinstance(context_slots, dict) else 0
                    record["lp_holder_distribution"] = self.lp_holder_verifier.enumerate(
                        lp_mint.get("address"), lp_mint.get("current_supply"),
                        lp_mint.get("decimals"), min_context_slot=minimum_slot,
                        token_program=lp_mint.get("account_owner"),
                        mint_authority=lp_mint.get("mint_authority"),
                    )
                except Exception as exc:
                    record["lp_holder_distribution"] = {
                        "status": "UNKNOWN",
                        "reason": f"LP holder verification failed ({type(exc).__name__}).",
                    }
            record["dex_label_hint"] = "raydium"
            results.append(record)
        return results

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

        if not isinstance(body, dict):
            raise TokenSafetyInspectorError("Solana RPC response is malformed.")
        if type(body.get("id")) is not int or body["id"] != payload["id"]:
            raise TokenSafetyInspectorError(
                "Solana RPC response ID does not match the request."
            )
        if body.get("error") is not None:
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
        expected_owner = self.TOKEN_PROGRAM_BY_PARSED_NAME[program]
        if owner != expected_owner:
            raise TokenSafetyInspectorError(
                "Account owner does not match the parsed token program."
            )

        info = parsed.get("info")
        if not isinstance(info, dict):
            raise TokenSafetyInspectorError("Parsed mint data is incomplete.")

        if "mintAuthority" not in info or "freezeAuthority" not in info:
            raise TokenSafetyInspectorError(
                "Mint authority fields are incomplete."
            )

        # getAccountInfo binds the returned account to the requested pubkey;
        # some RPC implementations also echo it in parsed metadata. If present,
        # reject a conflicting identity rather than trusting it.
        for identity_field in ("mint", "address"):
            identity = info.get(identity_field, account.get(identity_field))
            if identity is not None and identity != mint_address:
                raise TokenSafetyInspectorError(
                    "RPC parsed account identity does not match the requested mint."
                )

        supply = info.get("supply")
        decimals = info.get("decimals")
        initialized = info.get("isInitialized")
        if (
            not isinstance(supply, str)
            or not supply.isdecimal()
            or isinstance(decimals, bool)
            or not isinstance(decimals, int)
            or not 0 <= decimals <= 255
            or not isinstance(initialized, bool)
        ):
            raise TokenSafetyInspectorError(
                "Parsed mint account has invalid supply, decimals, or initialization state."
            )
        if not initialized:
            raise TokenSafetyInspectorError("Mint account is not initialized.")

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
            "mint_address": mint_address,
            "mint_authority": mint_authority,
            "freeze_authority": freeze_authority,
            "program": program,
            "owner": owner,
            "slot": slot,
            "commitment": "finalized",
            "provider": urlparse(self.rpc_url).hostname or "configured Solana RPC",
            # Keep provider provenance without exposing API keys embedded in
            # custom RPC URL paths or query strings.
            "provider_endpoint": (
                f"{urlparse(self.rpc_url).scheme}://"
                f"{urlparse(self.rpc_url).hostname or 'configured Solana RPC'}"
            ),
            "identity_binding": "request pubkey with matching JSON-RPC response ID",
            "response_id": body["id"],
            "supply": supply,
            "decimals": decimals,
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
            elif normalized not in TokenSafetyInspector.REVIEWED_TOKEN_2022_EXTENSIONS:
                if status != "FAIL":
                    status = "UNKNOWN"
                reasons.append(
                    f"Unrecognized Token-2022 extension {name!r} has not been reviewed."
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

        if (
            result.get("mint_address") != mint_address
            or report.get("mint") != mint_address
        ):
            return {
                "check": self._unknown_check(
                    "RugCheck evidence does not identify the requested mint.",
                    "RugCheck",
                ),
                "evidence": None,
            }

        locked_pct = report.get("lpLockedPct")
        evidence = {
            "source": result.get("source"),
            "provider": result.get("provider", result.get("source")),
            "provider_url": result.get("provider_url"),
            "mint_address": result.get("mint_address"),
            "retrieved_at": result.get("retrieved_at", result.get("fetched_at")),
            "report_timestamp": result.get("report_timestamp"),
            "report_timestamp_field": result.get("report_timestamp_field"),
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
            return {"check": self._unknown_check(
                "No independent honeypot verification provider is configured.",
                "none",
            ), "evidence": None}

        try:
            result = self.honeypot_provider(mint_address)
        except Exception as exc:
            return {"check": self._unknown_check(
                f"Honeypot provider failed: {exc}", "configured_provider"
            ), "evidence": None}

        if not isinstance(result, dict):
            return {"check": self._unknown_check(
                "Honeypot provider returned an invalid response.",
                "configured_provider",
            ), "evidence": None}

        passed = result.get("passed")
        source = result.get("source")
        reported_mint = result.get("mint_address")
        simulation = result.get("simulation")
        checked_at = self._parse_timestamp(
            simulation.get("simulated_at") if isinstance(simulation, dict) else None
        )
        evidence = None

        def unknown(reason, evidence_record=evidence):
            return {
                "check": self._unknown_check(reason, source if isinstance(source, str) else "configured_provider"),
                "evidence": evidence_record,
            }

        if reported_mint != mint_address:
            return unknown("Provider evidence does not identify the requested mint.")
        if not isinstance(source, str) or not source.strip():
            return unknown("Provider did not identify its evidence source.")
        if result.get("evidence_type") != "solana_transaction_simulation" or not isinstance(simulation, dict):
            return unknown(
                "Quote availability or an unstructured provider boolean is not sell simulation evidence."
            )
        input_amount = simulation.get("input_amount")
        output_amount = simulation.get("output_amount")
        slot = simulation.get("context_slot")
        impact = simulation.get("price_impact_pct")
        slippage = simulation.get("slippage_pct")
        route = simulation.get("route")
        valid_amounts = all(
            isinstance(value, int) and not isinstance(value, bool) and value > 0
            for value in (input_amount, output_amount)
        )
        valid_slot = isinstance(slot, int) and not isinstance(slot, bool) and slot > 0
        valid_costs = all(
            isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0 <= value <= maximum
            for value, maximum in ((impact, 1.0), (slippage, 3.0))
        )
        route_valid = isinstance(route, list) and bool(route)
        if route_valid:
            route_valid = all(
                isinstance(hop, dict)
                and isinstance(hop.get("input_mint"), str)
                and isinstance(hop.get("output_mint"), str)
                and isinstance(hop.get("input_amount"), int)
                and not isinstance(hop.get("input_amount"), bool)
                and isinstance(hop.get("output_amount"), int)
                and not isinstance(hop.get("output_amount"), bool)
                and hop["input_amount"] > 0 and hop["output_amount"] > 0
                for hop in route
            )
            route_valid = route_valid and route[0].get("input_mint") == mint_address
            route_valid = route_valid and route[0].get("input_amount") == input_amount
            route_valid = route_valid and route[-1].get("output_amount") == output_amount
            route_valid = route_valid and route[-1].get("output_mint") != mint_address
            route_valid = route_valid and all(
                route[index]["output_mint"] == route[index + 1]["input_mint"]
                for index in range(len(route) - 1)
            )
        if (
            simulation.get("provider") != "Solana JSON-RPC simulateTransaction"
            or simulation.get("commitment") not in ("confirmed", "finalized")
            or simulation.get("simulation_status") != "SUCCESS"
            or simulation.get("transaction_signed") is not False
            or simulation.get("transaction_broadcast") is not False
            or simulation.get("err") is not None
            or not valid_slot or not valid_amounts or not valid_costs or not route_valid
            or not isinstance(simulation.get("logs"), list)
        ):
            return unknown("Transaction simulation evidence is missing, malformed, or indicates a failed sell.")

        evidence = {
            "provider": simulation["provider"],
            "source": source,
            "mint_address": mint_address,
            "input_amount": input_amount,
            "output_mint": route[-1]["output_mint"],
            "output_amount": output_amount,
            "price_impact_pct": impact,
            "slippage_pct": slippage,
            "context_slot": slot,
            "commitment": simulation["commitment"],
            "simulated_at": simulation.get("simulated_at"),
            "log_count": len(simulation["logs"]),
            "transaction_broadcast": False,
            "limitation": "A representative successful simulation is not a guarantee of future or universal sellability.",
        }
        if checked_at is None:
            return unknown("Provider did not provide a timezone-aware simulation timestamp.", evidence)

        age = (datetime.now(timezone.utc) - checked_at).total_seconds()
        if age < -30 or age > self.max_provider_age_seconds:
            return unknown("Sell simulation evidence is outside the permitted freshness window.", evidence)

        if passed is True:
            return {"check": self._check(
                True, source,
                f"A representative sell simulated successfully at finalized context slot {slot}; this does not guarantee future or universal sellability.",
            ), "evidence": evidence}
        return unknown("Provider did not establish a successful representative sell simulation.", evidence)

    def inspect(self, mint_address: str, pool_inventory: dict | None = None) -> dict:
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
                "mint_address": mint["mint_address"],
                "provider": mint["provider"],
                "provider_endpoint": mint["provider_endpoint"],
                "identity_binding": mint["identity_binding"],
                "owner": mint["owner"],
                "token_program": mint["program"],
                "slot": mint["slot"],
                "response_id": mint["response_id"],
                "commitment": mint["commitment"],
                "supply": mint["supply"],
                "decimals": mint["decimals"],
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
        honeypot_result = self._get_honeypot_check(mint_address)
        honeypot_check = honeypot_result["check"]
        raydium_pool_evidence = self._resolve_raydium_inventory(
            mint_address, pool_inventory
        )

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
                "pool_inventory": pool_inventory,
                "raydium_cpmm_pools": raydium_pool_evidence,
                "honeypot_simulation": honeypot_result["evidence"],
            },
        }
