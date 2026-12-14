"""Allowlisted projection for owner-visible cycle reports and exports."""

from __future__ import annotations

import re


_URL_RE = re.compile(r"https?://[^\s)]+", re.IGNORECASE)
_SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|authorization|cookie)=([^&\s,]+)"
)
_AUTH_HEADER_RE = re.compile(r"(?i)\b(authorization|cookie)\s*[:=]\s*[^\s,;]+")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")


def _text(value, limit=500):
    if not isinstance(value, str):
        return value
    value = _URL_RE.sub("[provider URL redacted]", value)
    value = _SECRET_RE.sub(r"\1=[redacted]", value)
    value = _AUTH_HEADER_RE.sub(r"\1: [redacted]", value)
    value = _BEARER_RE.sub("Bearer [redacted]", value)
    return value[:limit]


def _safe_value(value, depth=0):
    if depth > 5:
        return None
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, list):
        return [_safe_value(item, depth + 1) for item in value[:100]]
    if isinstance(value, dict):
        return {
            _text(key, 100): _safe_value(item, depth + 1)
            for key, item in list(value.items())[:100]
            if isinstance(key, str)
            and not any(part in key.lower() for part in (
                "raw", "payload", "secret", "password", "credential", "cookie",
            ))
        }
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return None


def _pick(value, fields):
    if not isinstance(value, dict):
        return None
    return {key: _safe_value(value[key]) for key in fields if key in value}


POOL_FIELDS = (
    "pair_address", "dex", "token_address", "token_name", "token_symbol",
    "token_side", "quote_address", "quote_symbol", "price_usd",
    "base_price_usd", "liquidity_usd", "volume_24h_usd", "market_cap",
    "price_change_1h_pct", "price_change_6h_pct", "price_change_24h_pct",
    "buys_1h", "sells_1h", "received_at", "source_observed_at",
    "source_timestamp_available", "source",
)


def _inventory(value):
    if not isinstance(value, dict):
        return None
    pools = value.get("pools")
    return {
        "source": _text(value.get("source")),
        "coverage": _text(value.get("coverage")),
        "coverage_complete": value.get("coverage_complete") is True,
        "token_address": _text(value.get("token_address")),
        "pools": [_pick(pool, POOL_FIELDS) for pool in pools[:100] if isinstance(pool, dict)]
        if isinstance(pools, list) else [],
    }


def _safety(value):
    if not isinstance(value, dict):
        return None
    check_fields = ("status", "value", "source", "reason", "checked_at", "provider")
    checks = value.get("checks")
    checks = {
        _text(name, 100): _pick(item, check_fields)
        for name, item in checks.items() if isinstance(item, dict)
    } if isinstance(checks, dict) else {}
    evidence = value.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    rpc = _pick(evidence.get("solana_rpc"), (
        "mint_address", "provider", "provider_endpoint", "identity_binding",
        "owner", "token_program", "slot", "response_id", "commitment",
        "retrieved_at", "supply", "decimals", "mint_authority", "freeze_authority",
        "extensions",
    ))
    rugcheck = _pick(evidence.get("rugcheck"), (
        "source", "provider", "mint_address", "retrieved_at", "report_timestamp",
        "report_timestamp_field", "verification_status", "status", "available",
        "error_type", "reported_lp_locked_pct",
    ))
    extensions = evidence.get("token2022_extensions")
    extensions = _pick(extensions, ("status", "extensions", "reasons", "provider", "checked_at"))
    honeypot_simulation = _pick(evidence.get("honeypot_simulation"), (
        "provider", "source", "mint_address", "input_amount", "output_mint",
        "output_amount", "price_impact_pct", "slippage_pct", "context_slot",
        "commitment", "simulated_at", "log_count", "transaction_broadcast",
        "limitation",
    ))
    raydium = evidence.get("raydium_cpmm_pools")
    raydium_fields = (
        "status", "pool_address", "program_id", "idl_version", "commitment",
        "provider", "provider_endpoint", "retrieved_at", "context_slots",
        "reason", "lp_mint", "identity_binding", "token_0_mint", "token_1_mint",
    )
    honeypot_check = checks.get("honeypot_check_passed", {})
    return {
        **_pick(value, (
            "token_address", "checked_at", "status", "execution_safety_verified",
            "mint_authority_revoked", "freeze_authority_revoked",
            "lp_locked_or_burned", "honeypot_check_passed",
        )),
        "checks": checks,
        "evidence": {
            "solana_rpc": rpc,
            "rugcheck": rugcheck,
            "token2022_extensions": extensions,
            "honeypot_simulation": honeypot_simulation,
            "pool_inventory": _inventory(evidence.get("pool_inventory")),
            "raydium_cpmm_pools": [
                {
                    **(_pick(item, raydium_fields) or {}),
                    "lp_mint_evidence": _pick(item.get("lp_mint_evidence"), (
                        "address", "account_owner", "token_program", "decimals",
                        "current_supply", "mint_authority", "freeze_authority",
                    )),
                    "lp_holder_distribution": _pick(item.get("lp_holder_distribution"), (
                        "status", "mint_address", "token_program", "provider",
                        "provider_endpoint", "commitment", "retrieved_at",
                        "minimum_context_slot", "context_slot", "account_count",
                        "mint_context_slot", "enumerated_total_raw", "mint_supply_raw",
                        "latest_mint_supply_raw", "supply_matches_enumeration",
                        "supply_matches_pool_resolution", "unspendable_authorities",
                        "unspendable_authority_amount_raw",
                        "unspendable_authority_account_count",
                        "unspendable_authority_share_pct",
                        "all_current_supply_at_unspendable_authorities",
                        "future_minting_possible", "permanent_burn_proven",
                        "limitation", "reason",
                    )),
                }
                for item in raydium[:100] if isinstance(item, dict)
            ] if isinstance(raydium, list) else [],
        },
        "provider_availability": {
            "solana_rpc": {
                "provider": rpc.get("provider") if isinstance(rpc, dict) else None,
                "retrieval": "response_retained" if isinstance(rpc, dict) else "no_response_retained",
            },
            "rugcheck": {
                "provider": rugcheck.get("provider") if isinstance(rugcheck, dict) else None,
                "retrieval": "response_retained" if isinstance(rugcheck, dict) else "no_response_retained",
            },
            "honeypot": {
                "provider": honeypot_check.get("source") if isinstance(honeypot_check, dict) else None,
                "status": honeypot_check.get("status", "UNKNOWN") if isinstance(honeypot_check, dict) else "UNKNOWN",
            },
        },
    }


def _stage_projection(name, value):
    if name == "market_analysis" and isinstance(value, dict):
        return {
            "status": _text(value.get("status")),
            "reason": _text(value.get("reason")),
            "provider": _text(value.get("provider")),
            "primary_pool": _pick(value.get("primary_pool"), POOL_FIELDS),
            "analysis": _pick(value.get("analysis"), (
                "token_address", "token_symbol", "price_usd", "liquidity_usd",
                "volume_24h_usd", "volume_to_liquidity", "liquidity_assessment",
                "activity_assessment", "source", "received_at", "source_observed_at",
                "source_timestamp_available", "market_status", "trading_authorized",
            )),
        }
    if name == "token_safety":
        return _safety(value)
    if name == "strategy":
        return _pick(value, (
            "signal", "score", "strategy_id", "token_address", "chain",
            "reference_price_usd", "reasons", "warnings", "exit_plan",
            "created_at", "market_status",
        ))
    if name == "risk":
        return _pick(value, (
            "decision", "approved", "execution_authorized", "reasons",
            "token_address", "strategy_signal", "strategy_score", "checked_at",
            "market_age_seconds", "safety_age_seconds",
        ))
    if name == "execution":
        order = value.get("order") if isinstance(value.get("order"), dict) else value
        position = value.get("position") if isinstance(value.get("position"), dict) else {}
        projected = _pick(order, (
            "status", "mode", "live_execution_enabled", "cycle_id",
            "originating_cycle_id", "order_id", "position_id", "token_address",
            "side", "filled_at", "fill_price_usd", "notional_usd",
            "slippage_pct", "trading_fee_usd", "network_fee_usd", "total_cost_usd",
        )) or {}
        projected.setdefault("position_id", position.get("position_id"))
        projected.setdefault("originating_cycle_id", position.get("cycle_id"))
        return projected
    if name in {"execution_quote", "risk_market_snapshot"}:
        return _pick(value, (
            "status", "mode", "live_execution_enabled", "cycle_id",
            "token_address", "observed_at", "retrieved_at", "source",
            "price_usd", "price_impact_pct", "slippage_pct", "fee_pct",
            "network_fee_usd", "fee_bps", "quote_id", "quote_route",
            "input_amount", "output_amount", "input_usd_value", "output_usd_value",
            "pool_address", "pool_identity_status", "liquidity_source",
            "liquidity_retrieved_at", "liquidity_source_observed_at",
            "market_observation_type", "quote_execution_guaranteed",
            "decision", "approved", "execution_authorized", "reasons",
        ))
    return _pick(value, ("status", "reason"))


def project_cycle_report(report: dict, *, include_results: bool = True) -> dict:
    """Return an allowlisted readable view; raw provider payloads are omitted."""
    if not isinstance(report, dict):
        raise ValueError("Cycle report must be an object.")
    result = _pick(report, (
        "cycle_id", "cycle_type", "mode", "status", "started_at", "finished_at",
        "coverage", "coverage_complete", "discovery_scope", "discovered_count",
        "candidate_count", "processed_count", "analysed_count",
        "safety_inspected_count", "blocked_count", "executed_count",
        "trading_executed", "live_execution_enabled", "paper_execution_requested",
        "last_successful_data_refresh_at",
    )) or {}
    errors = report.get("errors")
    result["errors"] = [
        {"stage": _text(item.get("stage")), "error": _text(item.get("error"))}
        for item in errors[:100] if isinstance(item, dict)
    ] if isinstance(errors, list) else []
    activity = report.get("agent_activity")
    result["agent_activity"] = {
        _text(name, 100): _pick(item, (
            "agent", "state", "last_execution_at", "cycle_id", "reason", "result",
        ))
        for name, item in activity.items() if isinstance(item, dict)
    } if isinstance(activity, dict) else {}
    if isinstance(report.get("audit"), dict):
        audit = report["audit"]
        result["audit"] = _pick(audit, (
            "status", "mode", "generated_at", "live_execution_enabled",
        )) or {}
        integrity = audit.get("data_integrity")
        result["audit"]["data_integrity"] = _pick(integrity, ("passed",))
    if include_results:
        entries = report.get("results")
        safe_entries = []
        for item in entries[:500] if isinstance(entries, list) else []:
            if not isinstance(item, dict):
                continue
            entry = _pick(item, ("token_address", "status", "blocked_at", "reason")) or {}
            discovered = item.get("discovery_record")
            if isinstance(discovered, dict):
                inventory = discovered.get("pool_inventory")
                pools = inventory.get("pools") if isinstance(inventory, dict) else None
                first_pool = next(
                    (
                        pool for pool in pools
                        if isinstance(pool, dict) and (pool.get("token_name") or pool.get("token_symbol"))
                    ),
                    {},
                ) if isinstance(pools, list) else {}
                entry["discovery_record"] = {
                    "token_address": _text(discovered.get("token_address")),
                    "token_name": _text(discovered.get("token_name") or first_pool.get("token_name")),
                    "token_symbol": _text(discovered.get("token_symbol") or first_pool.get("token_symbol")),
                    "pool_inventory": _inventory(inventory),
                }
            stages = item.get("stages")
            entry["stages"] = {
                _text(name, 100): _stage_projection(name, stage)
                for name, stage in stages.items() if isinstance(stage, dict)
            } if isinstance(stages, dict) else {}
            safe_entries.append(entry)
        result["results"] = safe_entries
    return result


def cycle_history_summary(report: dict) -> dict:
    return project_cycle_report(report, include_results=False)
