from fastapi import FastAPI
from config.settings import settings

app = FastAPI(
    title=settings.project_name,
    version=settings.version,
    description="NEXUS Autonomous Crypto Trading Intelligence"
)


@app.get("/")
def home():
    return {
        "project": "NEXUS AI",
        "message": "NEXUS is online.",
        "mode": settings.trading_mode,
        "status": "operational"
    }


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "trading_mode": "paper",
        "live_trading_enabled": False
    }
