import base64

import pytest

from market_data import raydium_cpmm as cpmm


def key(byte):
    return cpmm._b58encode(bytes([byte]) * 32)


POOL = key(21)
MINT0 = key(22)
MINT1 = key(23)
VAULT0 = key(24)
VAULT1 = key(25)
LP_MINT = key(26)


def pool_bytes(*, discriminator=None, mint0=MINT0, mint1=MINT1):
    data = bytearray(cpmm.POOL_STATE_SIZE)
    data[:8] = discriminator or cpmm.POOL_STATE_DISCRIMINATOR
    for offset, value in (
        (8, key(27)), (40, key(28)), (72, VAULT0), (104, VAULT1),
        (136, LP_MINT), (168, mint0), (200, mint1),
        (232, cpmm.TOKEN_PROGRAM), (264, cpmm.TOKEN_PROGRAM),
        (296, key(29)),
    ):
        data[offset:offset + 32] = cpmm._b58decode(value)
    bump = next(b for b in range(255, -1, -1) if _is_valid_bump(b))
    data[328:333] = bytes((bump, 0, 9, 6, 6))
    data[333:341] = (123456).to_bytes(8, "little")
    return bytes(data), bump


def _is_valid_bump(bump):
    try:
        cpmm._authority_address(bump)
        return True
    except cpmm.RaydiumCPMMError:
        return False


def token_account(mint, authority, amount="123", decimals=6):
    return {
        "owner": cpmm.TOKEN_PROGRAM,
        "data": {"program": "spl-token", "parsed": {"type": "account", "info": {
            "mint": mint, "owner": authority,
            "state": "initialized",
            "tokenAmount": {"amount": amount, "decimals": decimals},
        }}},
    }


def mint_account(authority, *, owner=None, decimals=9, supply="456", mint_authority=None):
    owner = owner or cpmm.TOKEN_PROGRAM
    program = "spl-token" if owner == cpmm.TOKEN_PROGRAM else "spl-token-2022"
    return {
        "owner": owner,
        "data": {"program": program, "parsed": {"type": "mint", "info": {
            "mintAuthority": authority if mint_authority is None else mint_authority,
            "freezeAuthority": None, "supply": supply, "decimals": decimals,
            "isInitialized": True,
        }}},
    }


def install_rpc(monkeypatch, *, pool_data=None, pool_owner=None, token_values=None,
                pool_slot=800, token_slot=805, rpc_error=None, missing_pool=False,
                response_address=None, wrong_id=False):
    pool_data = pool_data or pool_bytes()[0]
    bump = pool_bytes()[1]
    authority = cpmm._authority_address(bump)
    if token_values is None:
        token_values = [
            token_account(MINT0, authority, decimals=6),
            token_account(MINT1, authority, decimals=6),
            mint_account(authority),
        ]

    def post(url, *, json, timeout):
        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                response_id = json["id"] + 1 if wrong_id else json["id"]
                if rpc_error:
                    return {"jsonrpc": "2.0", "id": response_id, "error": {"message": "offline"}}
                if json["method"] == "getAccountInfo":
                    account = {
                        "owner": pool_owner or cpmm.RAYDIUM_CPMM_PROGRAM,
                        "data": [base64.b64encode(pool_data).decode(), "base64"],
                    }
                    if response_address is not None:
                        account["address"] = response_address
                    return {"jsonrpc": "2.0", "id": response_id, "result": {
                        "context": {"slot": pool_slot},
                        "value": None if missing_pool else account,
                    }}
                return {"jsonrpc": "2.0", "id": response_id, "result": {
                    "context": {"slot": token_slot}, "value": token_values,
                }}
        return Response()

    monkeypatch.setattr(cpmm.httpx, "post", post)


def resolve():
    return cpmm.RaydiumCPMMResolver("https://rpc.example.invalid").resolve(
        POOL, (MINT0, MINT1)
    )


def test_decodes_verified_pool_state_and_resolves_vaults(monkeypatch):
    raw, _ = pool_bytes()
    state = cpmm.decode_pool_state(raw)
    assert state.token_0_mint == MINT0
    assert state.token_1_mint == MINT1
    assert state.lp_supply == 123456
    install_rpc(monkeypatch, pool_data=raw)

    result = resolve()

    assert result["status"] == "RESOLVED"
    assert result["idl_version"] == "0.2.0"
    assert result["context_slots"] == {"pool": 800, "vaults_and_lp_mint": 805}
    assert result["commitment"] == "finalized"
    assert result["provider"] == "rpc.example.invalid"
    assert result["lp_mint_evidence"]["current_supply"] == "456"
    assert result["lp_mint_evidence"]["decimals"] == 9


@pytest.mark.parametrize("raw", [
    bytes(637),
    bytes(636),
])
def test_unknown_discriminator_and_truncated_account_fail_closed(monkeypatch, raw):
    install_rpc(monkeypatch, pool_data=raw)
    assert resolve()["status"] == "UNKNOWN"


def test_wrong_program_owner_and_unsupported_raydium_product_remain_unknown(monkeypatch):
    install_rpc(monkeypatch, pool_owner=key(30))
    result = resolve()
    assert result["status"] == "UNKNOWN"
    assert "owner" in result["reason"]


def test_expected_pair_can_be_reversed_but_mismatch_is_unknown(monkeypatch):
    install_rpc(monkeypatch)
    assert cpmm.RaydiumCPMMResolver("https://rpc.invalid").resolve(
        POOL, (MINT1, MINT0)
    )["status"] == "RESOLVED"
    raw, _ = pool_bytes(mint1=key(31))
    install_rpc(monkeypatch, pool_data=raw)
    assert resolve()["status"] == "UNKNOWN"


@pytest.mark.parametrize("change", ["vault_mint", "vault_authority", "vault_owner", "lp_owner", "lp_decimals", "lp_supply", "lp_authority"])
def test_invalid_vault_or_lp_mint_metadata_fails_closed(monkeypatch, change):
    raw, bump = pool_bytes()
    authority = cpmm._authority_address(bump)
    values = [token_account(MINT0, authority, decimals=6),
              token_account(MINT1, authority, decimals=6), mint_account(authority)]
    if change == "vault_mint":
        values[0] = token_account(key(32), authority, decimals=6)
    elif change == "vault_authority":
        values[0] = token_account(MINT0, key(33), decimals=6)
    elif change == "vault_owner":
        values[0]["owner"] = key(34)
    elif change == "lp_owner":
        values[2]["owner"] = key(35)
    elif change == "lp_decimals":
        values[2] = mint_account(authority, decimals=8)
    elif change == "lp_supply":
        values[2] = mint_account(authority, supply="NaN")
    elif change == "lp_authority":
        values[2] = mint_account(authority, mint_authority=key(36))
    install_rpc(monkeypatch, pool_data=raw, token_values=values)
    assert resolve()["status"] == "UNKNOWN"


def test_rpc_error_missing_account_and_incomplete_context_are_unknown(monkeypatch):
    install_rpc(monkeypatch, rpc_error=True)
    assert resolve()["status"] == "UNKNOWN"
    install_rpc(monkeypatch, missing_pool=True)
    assert resolve()["status"] == "UNKNOWN"
    install_rpc(monkeypatch, token_slot=799)
    assert resolve()["status"] == "UNKNOWN"


def test_response_identity_and_jsonrpc_id_must_match_request(monkeypatch):
    install_rpc(monkeypatch, response_address=key(37))
    assert resolve()["status"] == "UNKNOWN"
    install_rpc(monkeypatch, wrong_id=True)
    assert resolve()["status"] == "UNKNOWN"


def test_dex_label_is_only_a_hint_and_resolver_never_reports_lp_safety_pass():
    # The resolver itself has no DexScreener input and emits only account identity.
    assert cpmm.RAYDIUM_CPMM_PROGRAM != "raydium"
    assert not hasattr(cpmm, "lp_locked_or_burned")

