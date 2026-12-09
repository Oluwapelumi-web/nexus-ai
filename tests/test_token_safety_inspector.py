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
    }
    if include_extensions:
        info["extensions"] = extensions or []

    return {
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


def test_lp_percentage_is_evidence_not_proof(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck(locked_pct=100)
    ).inspect(MINT)

    assert result["lp_locked_or_burned"] is None
    evidence = result["evidence"]["rugcheck"]
    assert evidence["reported_lp_locked_pct"] == 100
    assert evidence["verification_status"] == "NOT_INDEPENDENTLY_VERIFIED"


def test_missing_honeypot_provider_never_passes(monkeypatch):
    install_rpc(monkeypatch, rpc_response())

    result = TokenSafetyInspector(
        rugcheck_client=FakeRugCheck()
    ).inspect(MINT)

    assert result["honeypot_check_passed"] is None
    assert result["checks"]["honeypot_check_passed"]["status"] == "UNKNOWN"


def test_provider_result_requires_mint_source_and_timestamp(monkeypatch):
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

    assert result["honeypot_check_passed"] is True
    assert result["checks"]["honeypot_check_passed"]["source"] == (
        "independent-test-provider"
    )

    # LP verification is still missing, so overall safety remains UNKNOWN.
    assert result["status"] == "UNKNOWN"
    assert result["execution_safety_verified"] is False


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
