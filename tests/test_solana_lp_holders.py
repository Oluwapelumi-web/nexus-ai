from market_data.raydium_cpmm import TOKEN_PROGRAM, _b58encode
from market_data.solana_lp_holders import (
    SolanaLPHolderVerifier,
    UNSPENDABLE_TOKEN_AUTHORITIES,
)


MINT = _b58encode(bytes([41]) * 32)
HOLDER = _b58encode(bytes([42]) * 32)
BURN = sorted(UNSPENDABLE_TOKEN_AUTHORITIES)[0]


def account_record(address, owner, amount, *, delegate=None, mint=MINT):
    return {
        "pubkey": address,
        "account": {
            "owner": TOKEN_PROGRAM,
            "data": {"program": "spl-token", "parsed": {"type": "account", "info": {
                "mint": mint, "owner": owner, "delegate": delegate,
                "state": "initialized",
                "tokenAmount": {"amount": str(amount), "decimals": 9},
            }}},
        },
    }


def verifier_for(monkeypatch, accounts, *, slot=901, response_id=None,
                 latest_supply="500", latest_decimals=9, error=None):
    captured = []

    class Response:
        def __init__(self, request):
            self.request = request

        def raise_for_status(self):
            return None

        def json(self):
            if error:
                return {"jsonrpc": "2.0", "id": self.request["id"], "error": error}
            if self.request["method"] == "getProgramAccounts":
                actual_id = self.request["id"] if response_id is None else response_id
                value = accounts
            else:
                actual_id = self.request["id"]
                value = [{"owner": TOKEN_PROGRAM,
                          "data": {"program": "spl-token", "parsed": {
                              "type": "mint", "info": {
                                  "supply": str(latest_supply), "decimals": latest_decimals,
                              },
                          }}}]
            return {"jsonrpc": "2.0", "id": actual_id, "result": {
                "context": {"slot": slot}, "value": value,
            }}

    def post(_url, *, json, timeout):
        captured.append(json)
        return Response(json)

    monkeypatch.setattr("market_data.solana_lp_holders.httpx.post", post)
    return SolanaLPHolderVerifier("https://rpc.example.invalid"), captured


def test_holder_enumeration_verifies_supply_and_reports_unspendable_amount(monkeypatch):
    accounts = [
        account_record(_b58encode(bytes([43]) * 32), BURN, 300),
        account_record(_b58encode(bytes([44]) * 32), HOLDER, 200),
    ]
    verifier, request = verifier_for(monkeypatch, accounts)

    result = verifier.enumerate(MINT, "500", 9, min_context_slot=900)

    assert result["status"] == "VERIFIED"
    assert result["context_slot"] == 901
    assert result["enumerated_total_raw"] == "500"
    assert result["unspendable_authority_amount_raw"] == "300"
    assert result["unspendable_authority_share_pct"] == 60
    assert result["all_current_supply_at_unspendable_authorities"] is False
    assert request[0]["method"] == "getProgramAccounts"
    assert request[0]["params"][0] == TOKEN_PROGRAM
    assert request[0]["params"][1]["commitment"] == "finalized"
    assert request[0]["params"][1]["minContextSlot"] == 900
    assert request[1]["method"] == "getMultipleAccounts"
    assert request[1]["params"][1]["minContextSlot"] == 901


def test_incomplete_or_stale_holder_enumeration_remains_unknown_or_incomplete(monkeypatch):
    verifier, _ = verifier_for(monkeypatch, [account_record(HOLDER, HOLDER, 9)], slot=901)
    incomplete = verifier.enumerate(MINT, "10", 9, min_context_slot=900)
    assert incomplete["status"] == "INCOMPLETE"
    assert incomplete["supply_matches_enumeration"] is False

    stale, _ = verifier_for(monkeypatch, [], slot=899, latest_supply="0")
    stale_result = stale.enumerate(MINT, "0", 9, min_context_slot=900)
    assert stale_result["status"] == "UNKNOWN"
    assert "stale" in stale_result["reason"]


def test_conflicting_mint_or_duplicate_accounts_make_enumeration_unknown(monkeypatch):
    verifier, _ = verifier_for(monkeypatch, [account_record(HOLDER, HOLDER, 5, mint=HOLDER)])
    mismatch = verifier.enumerate(MINT, "5", 9, min_context_slot=900)
    assert mismatch["status"] == "UNKNOWN"
    assert "mint or parsed type" in mismatch["reason"]

    verifier, _ = verifier_for(monkeypatch, [
        account_record(HOLDER, HOLDER, 5), account_record(HOLDER, HOLDER, 5),
    ])
    duplicate = verifier.enumerate(MINT, "10", 9, min_context_slot=900)
    assert duplicate["status"] == "UNKNOWN"
    assert "duplicated" in duplicate["reason"]


def test_provider_error_and_wrong_response_id_fail_closed(monkeypatch):
    verifier, _ = verifier_for(monkeypatch, [], response_id=41, latest_supply="0")
    wrong_id = verifier.enumerate(MINT, "0", 9, min_context_slot=900)
    assert wrong_id["status"] == "UNKNOWN"
    assert "invalid" in wrong_id["reason"]

    verifier, _ = verifier_for(monkeypatch, [], error={"code": -32000})
    failed = verifier.enumerate(MINT, "0", 9, min_context_slot=900)
    assert failed["status"] == "UNKNOWN"


def test_accounts_with_delegates_are_not_counted_as_burned(monkeypatch):
    accounts = [account_record(HOLDER, BURN, 50, delegate=HOLDER)]
    verifier, _ = verifier_for(monkeypatch, accounts, latest_supply="50")
    result = verifier.enumerate(MINT, "50", 9, min_context_slot=900)
    assert result["status"] == "VERIFIED"
    assert result["unspendable_authority_amount_raw"] == "0"
