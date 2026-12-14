"""Opt-in, read-only live checks for Solana RPC and RugCheck."""

import os

import pytest

from agents.token_safety_inspector import TokenSafetyInspector
from market_data.rugcheck_client import RugCheckAPIError, RugCheckClient


RUN_LIVE = os.getenv("NEXUS_RUN_LIVE_SAFETY_TESTS") == "1"
MINT = os.getenv(
    "NEXUS_LIVE_SAFETY_MINT",
    "So11111111111111111111111111111111111111112",
)
MAINNET_RPC = "https://api.mainnet-beta.solana.com"

pytestmark = pytest.mark.skipif(
    not RUN_LIVE,
    reason="Set NEXUS_RUN_LIVE_SAFETY_TESTS=1 to make real provider requests.",
)


def test_live_solana_mainnet_rpc_returns_identified_mint_account():
    inspector = TokenSafetyInspector(
        rpc_url=MAINNET_RPC,
        timeout=15,
    )
    try:
        mint = inspector._get_mint_authorities(MINT)
    except Exception as exc:
        pytest.fail(f"Solana mainnet RPC unavailable or invalid: {exc}")

    assert mint["provider"] == "api.mainnet-beta.solana.com"
    assert mint["commitment"] == "finalized"
    assert mint["slot"] > 0
    assert mint["owner"] == TokenSafetyInspector.TOKEN_PROGRAM_BY_PARSED_NAME[
        mint["program"]
    ]
    assert mint["identity_binding"].startswith("request pubkey")


def test_live_rugcheck_returns_report_for_requested_mint():
    try:
        report = RugCheckClient(timeout=15).get_token_report_summary(MINT)
    except RugCheckAPIError as exc:
        pytest.fail(f"RugCheck unavailable or returned an invalid report: {exc}")

    assert report["provider"] == "api.rugcheck.xyz"
    assert report["mint_address"] == MINT
    assert report["report"]["mint"] == MINT
    assert report["retrieved_at"]
    # A provider report timestamp is recorded separately and may be absent.
    assert "report_timestamp" in report

