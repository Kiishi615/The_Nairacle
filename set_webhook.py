import os
import sys
import requests
from dotenv import load_dotenv


def validate_webhook_inputs(railway_url: str, secret_token: str) -> tuple[str, str]:
    """Validate and normalize webhook inputs before calling Telegram."""
    url = railway_url.strip().rstrip("/")
    if not url or not url.startswith("https://") or len(url) <= len("https://"):
        raise ValueError("Railway URL must be non-empty and start with 'https://'.")
    token = secret_token.strip()
    if not token:
        raise ValueError("Webhook secret token must not be empty.")
    return url, token


def mask_secret(secret: str) -> str:
    """Return a masked representation of a secret for terminal output."""
    if len(secret) <= 4:
        return "****"
    return f"{'*' * (len(secret) - 4)}{secret[-4:]}"


def main() -> None:
    load_dotenv()
    bot_token = os.getenv("TELEGRAM_API_KEY", "").strip()

    if not bot_token:
        print("❌ TELEGRAM_API_KEY not found in .env file.")
        sys.exit(1)

    print("=" * 50)
    print("🔗 Telegram Webhook Setup")
    print("=" * 50)

    raw_url = input(
        "Enter your Railway Public Domain (e.g., https://my-app-production.up.railway.app):\n> "
    )

    print("\nEnter a secure password for your webhook (e.g., random letters/numbers).")
    print("You MUST add this exact same string as WEBHOOK_SECRET in your Railway dashboard!")
    raw_secret = input("> ")

    try:
        railway_url, secret_token = validate_webhook_inputs(raw_url, raw_secret)
    except ValueError as exc:
        print(f"\n❌ Invalid input: {exc}")
        sys.exit(1)

    webhook_url = f"{railway_url}/webhook"

    print(f"\nSetting webhook to: {webhook_url}...")
    response = requests.post(
        f"https://api.telegram.org/bot{bot_token}/setWebhook",
        data={
            "url": webhook_url,
            "secret_token": secret_token,
        },
        timeout=15,
    )

    if response.status_code == 200 and response.json().get("ok"):
        print("\n✅ Webhook successfully set!")
        print("\n⚠️ IMPORTANT NEXT STEPS:")
        print("1. Go to your Railway Dashboard -> Variables")
        print("2. Add a new variable named: WEBHOOK_SECRET")
        print(f"3. Set its value to the secret you entered ({mask_secret(secret_token)})")
        print("4. Railway will rebuild. Your bot will then be fully connected!")
    else:
        print("\n❌ Failed to set webhook. Telegram responded with:")
        print(response.text)
        sys.exit(1)


if __name__ == "__main__":
    main()
