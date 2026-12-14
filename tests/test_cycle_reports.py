from api.cycle_reports import project_cycle_report


def test_cycle_report_projection_keeps_audit_fields_and_removes_raw_secrets():
    report = {
        "cycle_id": "cycle-1", "cycle_type": "intelligence_only",
        "status": "COMPLETED_WITH_ERRORS", "started_at": "start",
        "finished_at": "finish", "coverage": "dexscreener_indexed_pools_only",
        "discovered_count": 1, "blocked_count": 1,
        "discovery_scope": {"requested_token_count": 1},
        "audit": {
            "status": "COMPLETE", "realized_pnl_usd": 999.0,
            "summary": {"cash_balance_usd": 12345.0},
            "data_integrity": {"passed": True, "errors": ["private detail"]},
        },
        "agent_activity": {
            "token_discovery": {
                "agent": "token_discovery", "state": "COMPLETED",
                "result": {"records": 1, "source_payload": {"secret": "hidden"}},
            },
        },
        "errors": [{"stage": "discovery", "error": "Failed https://provider.test/?api_key=private"}],
        "results": [{
            "token_address": "Mint111", "status": "BLOCKED",
            "discovery_record": {
                "token_address": "Mint111",
                "pool_inventory": {
                    "source": "DexScreener", "coverage": "indexed-only",
                    "coverage_complete": False,
                    "pools": [{
                        "pair_address": "Pool111", "price_usd": 1.25,
                        "liquidity_usd": 500.0, "volume_24h_usd": 20.0,
                        "received_at": "received", "source_observed_at": None,
                        "source_payload": {"api_key": "hidden"},
                    }],
                },
            },
            "stages": {
                "market_analysis": {"status": "COMPLETED", "primary_pool": {
                    "pair_address": "Pool111", "price_usd": 1.25,
                    "received_at": "received", "source_payload": {"raw": "hidden"},
                }},
                "token_safety": {
                    "token_address": "Mint111", "status": "UNKNOWN",
                    "checks": {"lp_locked_or_burned": {
                        "status": "UNKNOWN", "value": None,
                        "source": "RugCheck", "reason": "Percentage is not proof.",
                    }},
                    "evidence": {"rugcheck": {
                        "provider": "RugCheck", "retrieved_at": "retrieved",
                        "provider_url": "https://provider.test/?token=private",
                        "raw_report": {"private": "hidden"},
                    }},
                },
                "strategy": {"signal": "HOLD", "score": 10, "source_payload": "hidden"},
                "risk": {
                    "decision": "REJECT", "reasons": ["unknown_safety"],
                    "position": {"notional_usd": 5000},
                },
                "execution": {
                    "status": "FILLED",
                    "order": {
                        "order_id": "order-1", "cycle_id": "cycle-1",
                        "quantity": 100000, "fill_price_usd": 9.0,
                    },
                    "position": {"position_id": "position-1", "cycle_id": "cycle-1"},
                },
            },
        }],
    }

    safe = project_cycle_report(report)
    result = safe["results"][0]
    assert result["token_address"] == "Mint111"
    assert result["discovery_record"]["pool_inventory"]["pools"][0]["pair_address"] == "Pool111"
    assert result["discovery_record"]["pool_inventory"]["pools"][0]["received_at"] == "received"
    assert result["stages"]["market_analysis"]["primary_pool"]["price_usd"] == 1.25
    assert result["stages"]["token_safety"]["checks"]["lp_locked_or_burned"]["status"] == "UNKNOWN"
    assert result["stages"]["token_safety"]["evidence"]["rugcheck"]["retrieved_at"] == "retrieved"
    assert "raw_report" not in str(safe)
    assert "source_payload" not in str(safe)
    assert "private" not in str(safe)
    assert "999.0" not in str(safe)
    assert "12345.0" not in str(safe)
    assert "5000" not in str(safe)
    assert "100000" not in str(safe)
    assert "order-1" in str(safe)
    assert safe["results"][0]["stages"]["execution"]["originating_cycle_id"] == "cycle-1"
    assert "provider URL redacted" in str(safe)
    assert safe["agent_activity"]["token_discovery"]["state"] == "COMPLETED"
    assert safe["errors"][0]["error"].endswith("[provider URL redacted]")


def test_cycle_report_projection_populates_token_symbol_and_name_from_pools():
    report = {
        "cycle_id": "cycle-2",
        "cycle_type": "intelligence_only",
        "status": "COMPLETED",
        "started_at": "start",
        "finished_at": "finish",
        "results": [{
            "token_address": "Mint222",
            "status": "BLOCKED",
            "discovery_record": {
                "token_address": "Mint222",
                "pool_inventory": {
                    "source": "DexScreener",
                    "coverage": "dexscreener_indexed_pools_only",
                    "coverage_complete": False,
                    "pools": [{
                        "pair_address": "Pool222",
                        "token_name": "Example Token",
                        "token_symbol": "EXMP",
                    }],
                },
            },
            "stages": {},
        }],
    }
    safe = project_cycle_report(report)
    assert safe["results"][0]["discovery_record"]["token_name"] == "Example Token"
    assert safe["results"][0]["discovery_record"]["token_symbol"] == "EXMP"
