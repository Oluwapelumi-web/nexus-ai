import asyncio
import os
import httpx

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")

API = f"https://api.telegram.org/bot{TOKEN}"


async def reply(client, chat_id, text):
    response = await client.post(
        f"{API}/sendMessage",
        json={"chat_id": chat_id, "text": text},
    )
    response.raise_for_status()


async def handle(client, update):
    message = update.get("message")
    if not message or message.get("chat", {}).get("type") != "private":
        return

    chat_id = message["chat"]["id"]
    raw = message.get("text", "").strip()
    command = raw.split()[0].split("@")[0].lower() if raw else ""

    if command in ("/start", "/about"):
        text = (
            "WELCOME TO NEXUS AI\n"
            "Multi-Agent Cryptocurrency Intelligence Platform\n\n"
            "NEXUS AI is being developed to research cryptocurrency markets, discover tokens, analyse market conditions, study public wallet activity, identify potential arbitrage opportunities and manage trading risk.\n\n"
            "OUR EIGHT CORE AGENTS\n\n"
            "1. SCOUT - Token Discovery\n"
            "2. ANALYST - Market Analysis\n"
            "3. Wallet Intelligence - Public wallet activity research\n"
            "4. Arbitrage Engine - Potential cross-market price differences\n"
            "5. Strategy Lab - Trading strategy development\n"
            "6. RISK - Risk assessment and trade approval controls\n"
            "7. EXECUTOR - Controlled trade execution\n"
            "8. LOGGER - Performance monitoring and auditing\n\n"
            "HOW IT WORKS\n"
            "The agents are designed to work through one central NEXUS engine. Telegram provides interaction and notifications. A web dashboard is planned for monitoring and management.\n\n"
            "CURRENT STATUS\n"
            "Token Discovery: implemented\n"
            "Market Analyst: implemented\n"
            "Wallet Intelligence: initial version implemented\n"
            "Telegram connection: operational\n"
            "Arbitrage Engine: under development\n"
            "Other agents and dashboard: planned or under development\n\n"
            "SAFETY\n"
            "Trading mode: PAPER\n"
            "Live trading: DISABLED\n"
            "Telegram trade execution: NOT ENABLED\n\n"
            "NEXUS AI is actively being developed and tested. Planned features are not necessarily operational.\n\n"
            "Send /help to see available commands."
        )
    elif command == "/help":
      text = (
          "NEXUS AI - COMMAND CENTRE\n\n"
          "AVAILABLE COMMANDS\n\n"
          "/start - Introduce NEXUS AI\n"
          "/about - Learn about NEXUS AI\n"
          "/help - Display this help menu\n\n"
          "ABOUT NEXUS\n"
          "NEXUS is an AI-powered crypto market "
          "intelligence and trading research project.\n\n"
          "CURRENT STATUS\n"
          "Development and testing are ongoing.\n"
          "Paper trading mode is active.\n"
          "Live trading is disabled.\n\n"
          "More commands will become available "
          "as development progresses.\n\n"
          "Stay tuned for updates!"
      )
    else:
        text = "NEXUS received your message. That command is not connected yet. Send /help."

    await reply(client, chat_id, text)


async def main():
    print("NEXUS Telegram service starting...")
    async with httpx.AsyncClient(timeout=httpx.Timeout(35.0)) as client:
        offset = None
        print("Connected. Waiting for Telegram messages.")
        while True:
            try:
                params = {"timeout": 25, "allowed_updates": ["message"]}
                if offset is not None:
                    params["offset"] = offset
                response = await client.get(f"{API}/getUpdates", params=params)
                response.raise_for_status()
                data = response.json()
                if not data.get("ok"):
                    raise RuntimeError("Telegram update request failed.")
                for update in data.get("result", []):
                    offset = update["update_id"] + 1
                    try:
                        await handle(client, update)
                    except Exception as exc:
                        print(f"Update failed: {type(exc).__name__}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"Connection error: {type(exc).__name__}; retrying.")
                await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nNEXUS Telegram service stopped.")
