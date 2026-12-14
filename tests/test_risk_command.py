from datetime import datetime, timedelta, timezone

import pytest

from agents.risk_command import (
    RiskCommand,
    RiskCommandError,
    RiskConfig,
)


NOW = datetime.now(timezone.utc)


def make_inputs(**overrides):
    signal = {
        "signal": "BUY_CANDIDATE",
        "token_address": "ExampleTokenAddress",
        "score": 85,
        "reference_price_usd": 0.01,
        "exit_plan": {
            "stop_loss_pct": 10,
            "take_profit_pct": 25,
        },
    }

    portfolio = {
        "equity_usd": 1000,
        "available_balance_usd": 1000,
        "current_exposure_usd": 0,
        "daily_pnl_usd": 0,
    }

    token_safety = {
        "token_address": "ExampleTokenAddress",
        "checked_at": NOW,
        "status": "PASS",
        "execution_safety_verified": True,
        "mint_authority_revoked": True,
        "freeze_authority_revoked": True,
        "lp_locked_or_burned": True,
        "honeypot_check_passed": True,
        "checks": {
            "mint_authority_revoked": {
                "value": True, "status": "PASS"
            },
            "freeze_authority_revoked": {
                "value": True, "status": "PASS"
            },
            "lp_locked_or_burned": {
                "value": True, "status": "PASS"
            },
            "honeypot_check_passed": {
                "value": True, "status": "PASS"
            },
            "token2022_extensions": {
                "value": True, "status": "PASS"
            },
        },
    }

    market = {
        "chain": "solana",
        "token_address": "ExampleTokenAddress",
        "price_usd": 0.01,
        "liquidity_usd": 100000,
        "slippage_pct": 1.0,
        "price_impact_pct": 0.25,
        "observed_at": NOW,
    }

    signal.update(overrides.get("signal", {}))
    portfolio.update(overrides.get("portfolio", {}))
    token_safety.update(overrides.get("token_safety", {}))
    market.update(overrides.get("market", {}))

    return signal, portfolio, token_safety, market


def evaluate(overrides=None, config=None):
    signal, portfolio, safety, market = make_inputs(
        **(overrides or {})
    )

    return RiskCommand(config).evaluate(
        signal=signal,
        portfolio=portfolio,
        token_safety=safety,
        market_snapshot=market,
        signal_created_at=NOW,
        now=NOW,
    )


def test_valid_trade_is_approved_but_not_execution_authorized():
    result = evaluate()

    assert result["decision"] == "APPROVE"
    assert result["approved"] is True
    assert result["execution_authorized"] is False


def test_price_impact_above_configured_limit_is_rejected():
    result = evaluate({"market": {"price_impact_pct": 1.01}})
    assert result["decision"] == "REJECT"
    assert "price_impact_above_limit" in result["reasons"]


def test_implausibly_large_negative_price_impact_is_rejected():
    result = evaluate({"market": {"price_impact_pct": -1.01}})
    assert result["decision"] == "REJECT"
    assert "price_impact_above_limit" in result["reasons"]


def test_missing_price_impact_is_invalid_market_evidence():
    with pytest.raises(RiskCommandError, match="market.price_impact_pct"):
        evaluate({"market": {"price_impact_pct": None}})


def test_position_sizing_respects_risk_budget():
    result = evaluate()

    position = result["position"]

    assert position["notional_usd"] <= 100
    assert position["estimated_loss_at_stop_usd"] <= 10


def test_non_candidate_strategy_signal_is_rejected():
    result = evaluate({
        "signal": {"signal": "WATCH"}
    })

    assert result["decision"] == "REJECT"
    assert "strategy_signal_not_eligible" in result["reasons"]


def test_low_strategy_score_is_rejected():
    result = evaluate({
        "signal": {"score": 20}
    })

    assert result["decision"] == "REJECT"
    assert "strategy_score_below_minimum" in result["reasons"]


@pytest.mark.parametrize(
    "field",
    [
        "mint_authority_revoked",
        "freeze_authority_revoked",
        "lp_locked_or_burned",
        "honeypot_check_passed",
    ],
)
def test_failed_safety_check_rejects_trade(field):
    result = evaluate({
        "token_safety": {field: False}
    })

    assert result["decision"] == "REJECT"
    assert f"token_safety_failed:{field}" in result["reasons"]


def test_missing_safety_evidence_is_rejected():
    signal, portfolio, _, market = make_inputs()

    incomplete_safety = {
        "token_address": "ExampleTokenAddress",
        "checked_at": NOW,
        "mint_authority_revoked": True,
    }

    result = RiskCommand().evaluate(
        signal=signal,
        portfolio=portfolio,
        token_safety=incomplete_safety,
        market_snapshot=market,
        signal_created_at=NOW,
        now=NOW,
    )

    assert result["decision"] == "REJECT"
    assert len([
        reason for reason in result["reasons"]
        if reason.startswith("token_safety_failed:")
    ]) == 3


def test_stale_signal_is_rejected():
    signal, portfolio, safety, market = make_inputs()

    result = RiskCommand().evaluate(
        signal,
        portfolio,
        safety,
        market,
        signal_created_at=NOW - timedelta(minutes=5),
        now=NOW,
    )

    assert result["decision"] == "REJECT"
    assert "signal_stale" in result["reasons"]


def test_stale_market_data_is_rejected():
    result = evaluate({
        "market": {
            "observed_at": NOW - timedelta(minutes=1)
        }
    })

    assert result["decision"] == "REJECT"
    assert "market_data_stale" in result["reasons"]


def test_stale_safety_evidence_is_rejected():
    result = evaluate({
        "token_safety": {
            "checked_at": NOW - timedelta(minutes=10)
        }
    })

    assert result["decision"] == "REJECT"
    assert "token_safety_stale" in result["reasons"]


def test_future_market_timestamp_is_rejected():
    result = evaluate({
        "market": {
            "observed_at": NOW + timedelta(minutes=1)
        }
    })

    assert result["decision"] == "REJECT"
    assert "market_data_from_future" in result["reasons"]


def test_excessive_slippage_is_rejected():
    result = evaluate({
        "market": {"slippage_pct": 8}
    })

    assert result["decision"] == "REJECT"
    assert "slippage_above_limit" in result["reasons"]


def test_excessive_entry_price_drift_is_rejected():
    result = evaluate({
        "market": {"price_usd": 0.02}
    })

    assert result["decision"] == "REJECT"
    assert "entry_price_drift_above_limit" in result["reasons"]


def test_daily_loss_limit_blocks_new_trade():
    result = evaluate({
        "portfolio": {"daily_pnl_usd": -50}
    })

    assert result["decision"] == "REJECT"
    assert "daily_loss_limit_reached" in result["reasons"]


def test_existing_exposure_limits_position_size():
    result = evaluate({
        "portfolio": {"current_exposure_usd": 290}
    })

    assert result["decision"] == "APPROVE"
    assert result["position"]["notional_usd"] <= 10


def test_pool_liquidity_limits_position_size():
    result = evaluate({
        "market": {"liquidity_usd": 5000}
    })

    assert result["decision"] == "APPROVE"
    assert result["position"]["notional_usd"] <= 50


def test_insufficient_balance_blocks_trade():
    result = evaluate({
        "portfolio": {"available_balance_usd": 0}
    })

    assert result["decision"] == "REJECT"
    assert "no_remaining_position_capacity" in result["reasons"]


def test_market_token_mismatch_is_rejected():
    result = evaluate({
        "market": {"token_address": "DifferentToken"}
    })

    assert result["decision"] == "REJECT"
    assert "market_token_address_mismatch" in result["reasons"]


def test_safety_token_mismatch_is_rejected():
    result = evaluate({
        "token_safety": {"token_address": "DifferentToken"}
    })

    assert result["decision"] == "REJECT"
    assert "safety_token_address_mismatch" in result["reasons"]


def test_unsupported_chain_is_rejected():
    result = evaluate({
        "market": {"chain": "ethereum"}
    })

    assert result["decision"] == "REJECT"
    assert "market_chain_not_solana" in result["reasons"]


def test_invalid_numeric_market_value_raises_error():
    with pytest.raises(RiskCommandError):
        evaluate({
            "market": {"price_usd": float("nan")}
        })


def test_invalid_portfolio_equity_raises_error():
    with pytest.raises(RiskCommandError):
        evaluate({
            "portfolio": {"equity_usd": 0}
        })


def test_invalid_stop_loss_configuration_raises_error():
    with pytest.raises(RiskCommandError):
        evaluate({
            "signal": {
                "exit_plan": {
                    "stop_loss_pct": 0,
                    "take_profit_pct": 25,
                }
            }
        })


def test_invalid_naive_timestamp_raises_error():
    with pytest.raises(RiskCommandError):
        evaluate({
            "market": {
                "observed_at": datetime(2026, 12, 5)
            }
        })


def test_invalid_risk_configuration_is_rejected():
    with pytest.raises(RiskCommandError):
        RiskConfig(max_position_pct=150)


def test_signal_timestamp_string_is_supported():
    signal, portfolio, safety, market = make_inputs()

    result = RiskCommand().evaluate(
        signal,
        portfolio,
        safety,
        market,
        signal_created_at=NOW.isoformat(),
        now=NOW,
    )

    assert result["decision"] == "APPROVE"


def test_approval_contains_audit_details():
    result = evaluate()

    assert "audit" in result
    assert result["audit"]["market_observed_at"]
    assert result["audit"]["safety_checked_at"]
    assert result["position"]["estimated_stop_loss_price_usd"] < 0.01
    assert result["position"]["estimated_take_profit_price_usd"] > 0.01



def test_unknown_overall_safety_status_rejects_trade():
    result = evaluate({
        "token_safety": {"status": "UNKNOWN"}
    })

    assert result["decision"] == "REJECT"
    assert "token_safety_status_not_pass" in result["reasons"]


def test_failed_overall_safety_status_rejects_trade():
    result = evaluate({
        "token_safety": {"status": "FAIL"}
    })

    assert result["decision"] == "REJECT"
    assert "token_safety_status_not_pass" in result["reasons"]


def test_unverified_safety_result_rejects_trade():
    result = evaluate({
        "token_safety": {"execution_safety_verified": False}
    })

    assert result["decision"] == "REJECT"
    assert "token_safety_not_verified" in result["reasons"]


def test_failed_token2022_extension_check_rejects_trade():
    result = evaluate({
        "token_safety": {
            "checks": {
                "token2022_extensions": {
                    "value": False,
                    "status": "FAIL",
                }
            }
        }
    })

    assert result["decision"] == "REJECT"
    assert (
        "token_safety_check_not_pass:token2022_extensions"
        in result["reasons"]
    )


def test_missing_token2022_extension_check_rejects_trade():
    result = evaluate({
        "token_safety": {"checks": {}}
    })

    assert result["decision"] == "REJECT"
    assert (
        "token_safety_check_missing:token2022_extensions"
        in result["reasons"]
    )


def test_contradictory_nested_safety_evidence_rejects_trade():
    result = evaluate({
        "token_safety": {
            "checks": {
                "token2022_extensions": {
                    "value": True,
                    "status": "UNKNOWN",
                }
            }
        }
    })

    assert result["decision"] == "REJECT"
    assert (
        "token_safety_check_not_pass:token2022_extensions"
        in result["reasons"]
    )


@pytest.mark.parametrize(
    ("field", "value", "expected_reason"),
    [
        ("status", "UNKNOWN", "token_safety_status_not_pass"),
        ("status", "FAIL", "token_safety_status_not_pass"),
        (
            "execution_safety_verified",
            False,
            "token_execution_safety_not_verified",
        ),
        (
            "execution_safety_verified",
            None,
            "token_execution_safety_not_verified",
        ),
    ],
)
def test_overall_safety_result_must_be_verified(
    field, value, expected_reason
):
    result = evaluate({
        "token_safety": {field: value}
    })

    assert result["decision"] == "REJECT"
    assert expected_reason in result["reasons"]


@pytest.mark.parametrize(
    ("extension_value", "extension_status"),
    [
        (False, "UNKNOWN"),
        (False, "FAIL"),
        (True, "UNKNOWN"),
        (None, "UNKNOWN"),
    ],
)
def test_unverified_token2022_extensions_reject_trade(
    extension_value, extension_status
):
    result = evaluate({
        "token_safety": {
            "checks": {
                "token2022_extensions": {
                    "value": extension_value,
                    "status": extension_status,
                }
            }
        }
    })

    assert result["decision"] == "REJECT"
    assert "token2022_extensions_not_verified" in result["reasons"]


def test_missing_detailed_safety_checks_reject_trade():
    result = evaluate({
        "token_safety": {"checks": None}
    })

    assert result["decision"] == "REJECT"
    assert "token_safety_checks_missing" in result["reasons"]


@pytest.mark.parametrize(
    "field",
    [
        "mint_authority_revoked",
        "freeze_authority_revoked",
        "lp_locked_or_burned",
        "honeypot_check_passed",
    ],
)
def test_detailed_safety_check_must_pass_independently(field):
    result = evaluate({
        "token_safety": {
            "checks": {
                field: {
                    "value": True,
                    "status": "UNKNOWN",
                }
            }
        }
    })

    assert result["decision"] == "REJECT"
    assert f"token_safety_check_unverified:{field}" in result["reasons"]
