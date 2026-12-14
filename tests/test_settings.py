import pytest
from pydantic import ValidationError

from config.settings import Settings


def test_trading_mode_is_paper_only():
    assert Settings(_env_file=None).trading_mode == "paper"
    assert Settings(_env_file=None, TRADING_MODE="paper").trading_mode == "paper"


@pytest.mark.parametrize("mode", ["live", "LIVE", "simulation", "paper-trading"])
def test_unsupported_trading_mode_is_rejected(mode):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, TRADING_MODE=mode)
