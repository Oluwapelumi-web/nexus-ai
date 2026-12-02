from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    project_name: str = "NEXUS AI"
    version: str = "0.1.0"
    environment: str = "development"
    trading_mode: str = "paper"
    starting_balance: float = 1000.0
    solana_rpc_url: str = "https://api.mainnet-beta.solana.com"
    binance_rest_url: str = "https://api.binance.com"
    binance_ws_url: str = "wss://stream.binance.com:9443/ws"

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore"
    )


settings = Settings()
