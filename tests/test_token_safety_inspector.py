from datetime import datetime, timezone

from agents.token_safety_inspector import TokenSafetyInspector


MINT = "So11111111111111111111111111111111111111112"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


class FakeRugCheck:
    def __init__(self, locked_pct=100):
        self.locked_pct = locked_pct

    def get_token_report_summary(self, mint):
        return {
            "source": "RugCheck",
            "mint_address": mint,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "report": {
                "lpLockedPct": self.locked_pct,
                "risks": [],
                "score": 0,
                "score_normalised": 0,
                "mint": mint,
            },
        }


def rpc_response(
    mint_authority=None,
    freeze_authority=None,
    *,
    program="spl-token",
    owner=TOKEN_PROGRAM,
    extensions=None,
    include_extensions=True,
    slot=123456,
):
    info = {
        "mintAuthority": mint_authority,
        "freezeAuthority": freeze_authority,
        "supply": "1000000000",
        "decimals": 9,
        "isInitialized": True,
    }
    if include_extensions:
        info["extensions"] = extensions or []

    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "context": {"slot": slot},
            "value": {
                "owner": owner,
                "data": {
                    "program": program,
                    "parsed": {"type": "mint", "info": info},
                },
            },
        }
    }


def install_rpc(monkeypatch, body):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return body

    monkeypatch.setattr(
        "agents.token_safety_inspector.httpx.post",
        lambda *args, **kwargs: Response(),
    )


def test_revoked_authorities_do_not_establish_complete_safety(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["mint_authority_revoked"] is True
    assert result["freeze_authority_revoked"] is True

    # A reported 100% LP figure is not independent verification.
    assert result["lp_locked_or_burned"] is None
    assert result["honeypot_check_passed"] is None
    assert result["status"] == "UNKNOWN"
    assert result["execution_safety_verified"] is False


def test_expired_provider_reported_lp_lock_does_not_become_independent_proof(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    class ExpiredClaim(FakeRugCheck):
        def get_token_report_summary(self, mint):
            result = super().get_token_report_summary(mint)
            result["report"]["locks"] = [{
                "pool": "Pool123", "unlockTimestamp": "2020-01-01T00:00:00Z",
                "lockedPercent": 100,
            }]
            return result

    result = TokenSafetyInspector(rugcheck_client=ExpiredClaim()).inspect(MINT)
    assert result["checks"]["lp_locked_or_burned"]["status"] == "UNKNOWN"
    assert result["lp_locked_or_burned"] is None
    assert "not independent proof" in result["checks"]["lp_locked_or_burned"]["reason"]


def test_active_mint_authority_fails_safety_check(monkeypatch):
    install_rpc(
        monkeypatch,
        rpc_response(mint_authority="SomeAuthority111111111111111111111111111"),
    )

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["mint_authority_revoked"] is False
    assert result["status"] == "FAIL"


def test_incomplete_rpc_response_remains_unknown(monkeypatch):
    install_rpc(monkeypatch, {"result": {"value": None}})

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["mint_authority_revoked"] is None
    assert result["freeze_authority_revoked"] is None
    assert result["status"] == "UNKNOWN"


def test_invalid_rpc_slot_remains_unknown(monkeypatch):
    install_rpc(monkeypatch, rpc_response(slot=True))

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["mint_authority_revoked"] is None
    assert result["status"] == "UNKNOWN"


def test_rpc_response_id_must_match_request(monkeypatch):
    body = rpc_response()
    body["id"] = 2
    install_rpc(monkeypatch, body)

    result = TokenSafetyInspector(rugcheck_client=FakeRugCheck()).inspect(MINT)

    assert result["mint_authority_revoked"] is None
    assert "response ID" in result["checks"]["mint_authority_revoked"]["reason"]


def test_rpc_owner_must_match_parsed_program(monkeypatch):
    install_rpc(
        monkeypatch,
        rpc_response(program="spl-token-2022", owner=TOKEN_PROGRAM),
    )

    result = TokenSafetyInspector(rugcheck_client=FakeRugCheck()).inspect(MINT)

    assert result["mint_authority_revoked"] is None
    assert "does not match" in result["checks"]["mint_authority_revoked"]["reason"]


def test_rpc_conflicting_mint_identity_is_rejected(monkeypatch):
    body = rpc_response()
    body["result"]["value"]["data"]["parsed"]["info"]["mint"] = (
        "DifferentMint111111111111111111111111111"
    )
    install_rpc(monkeypatch, body)

    result = TokenSafetyInspector(rugcheck_client=FakeRugCheck()).inspect(MINT)

    assert result["mint_authority_revoked"] is None
    assert "identity" in result["checks"]["mint_authority_revoked"]["reason"]


def test_rpc_malformed_parsed_mint_fields_are_rejected(monkeypatch):
    body = rpc_response()
    body["result"]["value"]["data"]["parsed"]["info"]["decimals"] = True
    install_rpc(monkeypatch, body)

    result = TokenSafetyInspector(rugcheck_client=FakeRugCheck()).inspect(MINT)

    assert result["mint_authority_revoked"] is None
    assert "invalid supply" in result["checks"]["mint_authority_revoked"]["reason"]


def test_lp_percentage_is_evidence_not_proof(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(locked_pct=100)
    ).inspect(MINT)

    assert result["lp_locked_or_burned"] is None
    evidence = result["evidence"]["rugcheck"]
    assert evidence["reported_lp_locked_pct"] == 100
    assert evidence["verification_status"] == "NOT_INDEPENDENTLY_VERIFIED"


def test_rugcheck_wrong_mint_identity_is_not_accepted(monkeypatch):
    install_rpc(monkeypatch, rpc_response())
    rugcheck = FakeRugCheck()
    rugcheck.get_token_report_summary = lambda mint: {
        "source": "RugCheck",
        "mint_address": mint,
        "report": {"mint": "DifferentMint111111111111111111111111111"},
    }

    result = TokenSafetyInspector(rugcheck_client=rugcheck).inspect(MINT)

    assert result["evidence"]["rugcheck"] is None
    assert result["checks"]["lp_locked_or_burned"]["status"] == "UNKNOWN"


def test_missing_honeypot_provider_never_passes(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["honeypot_check_passed"] is None
    assert result["checks"]["honeypot_check_passed"]["status"] == "UNKNOWN"


def test_provider_boolean_without_transaction_simulation_is_not_sellability_evidence(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    def provider(mint):
        return {
            "passed": True,
            "source": "independent-test-provider",
            "mint_address": mint,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(),
        honeypot_provider=provider,
    ).inspect(MINT)

    assert result["honeypot_check_passed"] is None
    assert result["checks"]["honeypot_check_passed"]["status"] == "UNKNOWN"
    assert "unstructured provider boolean" in result["checks"][
        "honeypot_check_passed"]["reason"]

    # LP verification is still missing, so overall safety remains UNKNOWN.
    assert result["status"] == "UNKNOWN"
    assert result["execution_safety_verified"] is False


def test_recent_sell_transaction_simulation_is_scoped_and_retained(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    def provider(mint):
        return {
            "passed": True, "source": "mocked Jupiter route + Solana RPC",
            "mint_address": mint, "evidence_type": "solana_transaction_simulation",
            "simulation": {
                "provider": "Solana JSON-RPC simulateTransaction",
                "commitment": "finalized", "context_slot": 987654,
                "simulated_at": datetime.now(timezone.utc).isoformat(),
                "err": None, "simulation_status": "SUCCESS",
                "transaction_signed": False, "transaction_broadcast": False,
                "logs": ["mock successful sell"],
                "input_amount": 1000, "output_amount": 900,
                "price_impact_pct": 0.2, "slippage_pct": 1.0,
                "route": [{"input_mint": mint, "output_mint": "USDC",
                           "input_amount": 1000, "output_amount": 900}],
            },
        }

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(), honeypot_provider=provider,
    ).inspect(MINT)

    assert result["honeypot_check_passed"] is True
    simulation = result["evidence"]["honeypot_simulation"]
    assert simulation["context_slot"] == 987654
    assert simulation["transaction_broadcast"] is False
    assert "not a guarantee" in simulation["limitation"]
    assert result["status"] == "UNKNOWN"  # LP check remains unresolved.


def test_expired_sell_simulation_and_quote_only_evidence_remain_unknown(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    def quote_only(mint):
        return {
            "passed": True, "source": "Jupiter quote API", "mint_address": mint,
            "evidence_type": "quote_availability",
        }

    quote_result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(), honeypot_provider=quote_only,
    ).inspect(MINT)
    assert quote_result["honeypot_check_passed"] is None
    assert "not sell simulation evidence" in quote_result["checks"][
        "honeypot_check_passed"]["reason"]

    def expired(mint):
        result = quote_only(mint)
        result["evidence_type"] = "solana_transaction_simulation"
        result["simulation"] = {
            "provider": "Solana JSON-RPC simulateTransaction",
            "commitment": "finalized", "context_slot": 987654,
            "simulated_at": "2020-01-01T00:00:00+00:00", "err": None,
            "simulation_status": "SUCCESS", "transaction_signed": False,
            "transaction_broadcast": False,
            "logs": [], "input_amount": 1000, "output_amount": 900,
            "price_impact_pct": 0.2, "slippage_pct": 1.0,
            "route": [{"input_mint": mint, "output_mint": "USDC",
                       "input_amount": 1000, "output_amount": 900}],
        }
        return result

    expired_result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(), honeypot_provider=expired,
    ).inspect(MINT)
    assert expired_result["honeypot_check_passed"] is None
    assert "freshness" in expired_result["checks"]["honeypot_check_passed"]["reason"]


def test_provider_for_different_mint_is_not_accepted(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    def provider(mint):
        return {
            "passed": True,
            "source": "test-provider",
            "mint_address": "DifferentMint111111111111111111111111111",
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(),
        honeypot_provider=provider,
    ).inspect(MINT)

    assert result["honeypot_check_passed"] is None


def test_token2022_without_extension_metadata_is_unknown(monkeypatch):
    install_rpc(
        monkeypatch,
        rpc_response(
            program="spl-token-2022",
            owner=TOKEN_2022_PROGRAM,
            include_extensions=False,
        ),
    )

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["checks"]["token2022_extensions"]["status"] == "UNKNOWN"
    assert result["status"] == "UNKNOWN"


def test_nontransferable_token2022_extension_fails(monkeypatch):
    install_rpc(
        monkeypatch,
        rpc_response(
            program="spl-token-2022",
            owner=TOKEN_2022_PROGRAM,
            extensions=[{"extension": "nonTransferable", "state": {}}],
        ),
    )

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["checks"]["token2022_extensions"]["status"] == "FAIL"
    assert result["status"] == "FAIL"


def test_transfer_hook_requires_additional_review(monkeypatch):
    install_rpc(
        monkeypatch,
        rpc_response(
            program="spl-token-2022",
            owner=TOKEN_2022_PROGRAM,
            extensions=[{"extension": "transferHook", "state": {}}],
        ),
    )

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["checks"]["token2022_extensions"]["status"] == "UNKNOWN"
    assert result["status"] == "UNKNOWN"


def test_unrecognized_token2022_extension_is_unknown(monkeypatch):
    install_rpc(
        monkeypatch,
        rpc_response(
            program="spl-token-2022",
            owner=TOKEN_2022_PROGRAM,
            extensions=[{"extension": "futureExtension", "state": {}}],
        ),
    )

    result = TokenSafetyInspector(rugcheck_client=FakeRugCheck()).inspect(MINT)

    assert result["checks"]["token2022_extensions"]["status"] == "UNKNOWN"
    assert result["status"] == "UNKNOWN"


def test_pool_inventory_is_evidence_only_and_missing_coverage_stays_unknown(monkeypatch):
    install_rpc(monkeypatch, rpc_response())
    inventory = {
        "source": "DexScreener",
        "coverage": "dexscreener_indexed_pools_only",
        "coverage_complete": False,
        "token_address": MINT,
        "pools": [{"pair_address": "Pool123"}],
    }

    inspector = TokenSafetyInspector(rugcheck_client=FakeRugCheck())
    result = inspector.inspect(MINT, pool_inventory=inventory)

    assert result["evidence"]["pool_inventory"] == inventory
    assert result["lp_locked_or_burned"] is None
    assert result["status"] == "UNKNOWN"

    missing = inspector.inspect(MINT)
    assert missing["evidence"]["pool_inventory"] is None
    assert missing["lp_locked_or_burned"] is None
    assert missing["status"] == "UNKNOWN"


def test_resolved_cpmm_pool_does_not_pass_token_wide_lp_check(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    class Resolver:
        def resolve(self, pool_address, expected_token_pair):
            assert pool_address == MINT
            assert expected_token_pair == (MINT, "So11111111111111111111111111111111111111113")
            return {"status": "RESOLVED", "program_id": "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"}

    inventory = {
        "source": "DexScreener", "coverage_complete": False,
        "pools": [{
            "dex": "raydium", "pair_address": MINT,
            "source_payload": {
                "baseToken": {"address": MINT},
                "quoteToken": {"address": "So11111111111111111111111111111111111111113"},
            },
        }],
    }
    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(), raydium_cpmm_resolver=Resolver()
    ).inspect(MINT, pool_inventory=inventory)

    assert result["evidence"]["raydium_cpmm_pools"][0]["status"] == "RESOLVED"
    assert result["lp_locked_or_burned"] is None
    assert result["status"] == "UNKNOWN"


def test_full_snapshot_of_unspendable_lp_holders_does_not_override_incomplete_pool_coverage(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    class Resolver:
        def resolve(self, pool_address, expected_token_pair):
            return {
                "status": "RESOLVED", "pool_address": pool_address,
                "program_id": "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C",
                "context_slots": {"pool": 120, "vaults_and_lp_mint": 125},
                "lp_mint_evidence": {
                    "address": "So11111111111111111111111111111111111111114",
                    "account_owner": TOKEN_PROGRAM, "decimals": 9,
                    "current_supply": "50",
                },
            }

    class Holders:
        def enumerate(self, mint, supply, decimals, *, min_context_slot, token_program, mint_authority):
            assert min_context_slot == 125
            assert supply == "50"
            return {
                "status": "VERIFIED", "mint_address": mint,
                "all_current_supply_at_unspendable_authorities": True,
                "future_minting_possible": True,
                "permanent_burn_proven": False,
                "unspendable_authority_amount_raw": "50",
                "supply_matches_enumeration": True,
            }

    inventory = {
        "source": "DexScreener", "coverage_complete": False,
        "pools": [{"dex": "raydium", "pair_address": "Pool123",
                   "source_payload": {"baseToken": {"address": MINT},
                                      "quoteToken": {"address": "So11111111111111111111111111111111111111113"}}}],
    }
    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(), raydium_cpmm_resolver=Resolver(),
        lp_holder_verifier=Holders(),
    ).inspect(MINT, pool_inventory=inventory)

    assert result["evidence"]["raydium_cpmm_pools"][0]["lp_holder_distribution"]["status"] == "VERIFIED"
    assert result["evidence"]["raydium_cpmm_pools"][0]["lp_holder_distribution"][
        "all_current_supply_at_unspendable_authorities"
    ] is True
    assert result["evidence"]["raydium_cpmm_pools"][0]["lp_holder_distribution"][
        "permanent_burn_proven"
    ] is False
    assert result["checks"]["lp_locked_or_burned"]["status"] == "UNKNOWN"
    assert result["lp_locked_or_burned"] is None


def test_default_frozen_accounts_fail(monkeypatch):
    install_rpc(
        monkeypatch,
        rpc_response(
            program="spl-token-2022",
            owner=TOKEN_2022_PROGRAM,
            extensions=[
                {
                    "extension": "defaultAccountState",
                    "state": {"state": "frozen"},
                }
            ],
        ),
    )

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["checks"]["token2022_extensions"]["status"] == "FAIL"
    assert result["status"] == "FAIL"
