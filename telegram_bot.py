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

    if command == "/start":
        text = (
            "Welcome to NEXUS AI!\n\n"
            "Telegram connection: active\n"
            "Trading mode: PAPER\n"
            "Live trading: DISABLED\n\n"
            "Send /help for commands."
        )
    elif command == "/help":
        text = (
            "NEXUS AI - Available commands\n\n"
            "/start - Start NEXUS\n"
            "/help - Show help\n\n"
            "More commands will be connected as NEXUS develops. "
            "Trading is not enabled through Telegram."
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
