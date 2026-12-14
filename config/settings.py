from math import isfinite
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    project_name: str = "NEXUS AI"
    version: str = "0.1.0"
    environment: str = "development"
    trading_mode: Literal["paper"] = "paper"
    paper_starting_balance: float = Field(
        default=2000.0, gt=0, allow_inf_nan=False,
    )
    solana_rpc_url: str = "https://api.mainnet-beta.solana.com"
    jupiter_api_key: str | None = None
    binance_rest_url: str = "https://api.binance.com"
    binance_ws_url: str = "wss://stream.binance.com:9443/ws"

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore"
    )

    @field_validator("paper_starting_balance", mode="before")
    @classmethod
    def _validate_paper_starting_balance(cls, value):
        if isinstance(value, bool):
            raise ValueError("PAPER_STARTING_BALANCE must be a positive number.")
        if isinstance(value, str):
            text = value.strip()
            if not text or text.lower() in {"true", "false"}:
                raise ValueError("PAPER_STARTING_BALANCE must be a positive number.")
            value = text
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("PAPER_STARTING_BALANCE must be a positive number.") from exc
        if not isfinite(numeric) or numeric <= 0:
            raise ValueError("PAPER_STARTING_BALANCE must be greater than zero.")
        return numeric


def load_settings() -> Settings:
    return Settings()


settings = load_settings()
