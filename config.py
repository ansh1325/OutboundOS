import os
from pathlib import Path
from pydantic_settings import BaseSettings

BASE_DIR = Path(__file__).resolve().parent

class Settings(BaseSettings):
    # App Settings
    APP_NAME: str = "Autonomous GTM Agent Platform"
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    DEBUG: bool = True
    
    # Database
    DATABASE_PATH: str = str(BASE_DIR / "data" / "gtm_agent.db")
    
    # LLM Providers
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    ANYMAILFINDER_API_KEY: str = os.getenv("ANYMAILFINDER_API_KEY", "")
    APOLLO_API_KEY: str = os.getenv("APOLLO_API_KEY", "")
    HUNTER_API_KEY: str = os.getenv("HUNTER_API_KEY", "")
    SERPER_API_KEY: str = os.getenv("SERPER_API_KEY", "")
    APIFY_API_TOKEN: str = os.getenv("APIFY_API_TOKEN", "")
    X_BEARER_TOKEN: str = os.getenv("X_BEARER_TOKEN", "")
    LINKEDIN_LI_AT: str = os.getenv("LINKEDIN_LI_AT", "")
    
    ZHIPU_API_KEY: str = os.getenv("ZHIPU_API_KEY", "")
    GLM_MODEL: str = os.getenv("GLM_MODEL", "glm-4-flash")
    
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "openrouter/free")

    CEREBRAS_API_KEY: str = os.getenv("CEREBRAS_API_KEY", "")
    CEREBRAS_MODEL: str = os.getenv("CEREBRAS_MODEL", "gpt-oss-120b")

    NVIDIA_API_KEY: str = os.getenv("NVIDIA_API_KEY", "")
    NVIDIA_MODEL: str = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")

    SAMBANOVA_API_KEY: str = os.getenv("SAMBANOVA_API_KEY", "")
    SAMBANOVA_MODEL: str = os.getenv("SAMBANOVA_MODEL", "Meta-Llama-3.3-70B-Instruct")

    MISTRAL_API_KEY: str = os.getenv("MISTRAL_API_KEY", "")
    MISTRAL_MODEL: str = os.getenv("MISTRAL_MODEL", "mistral-small-latest")
    
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    ANTHROPIC_MODEL: str = os.getenv("ANTHROPIC_MODEL", "claude-3-5-haiku-latest")
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "llama3.3")

    DEFAULT_LLM_PROVIDER: str = os.getenv("DEFAULT_LLM_PROVIDER", "groq")
    
    # Calendar, Booking & Self-Onboarding Payment
    CALCOM_LINK: str = os.getenv("CALCOM_LINK", "https://cal.com/your-agency/15min")
    DEMO_VIDEO_URL: str = os.getenv("DEMO_VIDEO_URL", "")
    DEMO_CALL_NUMBER: str = os.getenv("DEMO_CALL_NUMBER", "")
    PORTAL_PREVIEW_BASE_URL: str = os.getenv("PORTAL_PREVIEW_BASE_URL", "")
    OFFER_MONTHLY_PRICE: str = os.getenv("OFFER_MONTHLY_PRICE", "$39/mo")
    STRIPE_PAYMENT_LINK: str = os.getenv("STRIPE_PAYMENT_LINK", "")
    STRIPE_WEBHOOK_SECRET: str = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    
    # Outbound Email Limits & Safe Settings
    DAILY_EMAIL_LIMIT: int = min(30, int(os.getenv("DAILY_EMAIL_LIMIT", 30))) # Hard 30 emails/day cap per inbox
    SEND_ON_SUNDAYS: bool = os.getenv("SEND_ON_SUNDAYS", "false").lower() in ("true", "1", "yes")
    OPEN_TRACKING_ENABLED: bool = False  # Strictly OFF: plain-text only, zero tracking pixels
    REQUIRE_OPTOUT_FOOTER: bool = os.getenv("REQUIRE_OPTOUT_FOOTER", "false").lower() in ("true", "1")
    AUTO_REPLY_ENABLED: bool = os.getenv("AUTO_REPLY_ENABLED", "true").lower() in ("true", "1")
    SMTP_HOST: str = os.getenv("SMTP_HOST", "smtp.gmail.com")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", 587))
    SMTP_USER: str = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    FROM_EMAIL: str = os.getenv("FROM_EMAIL", "")
    FROM_NAME: str = os.getenv("FROM_NAME", "Growth Team")
    
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000")

    # Distributed Horizontal Worker Sharding (for 3,334+ inboxes / 100,000+ emails/day across N nodes)
    WORKER_SHARD_INDEX: int = max(0, int(os.getenv("WORKER_SHARD_INDEX", 0) or 0))
    WORKER_SHARD_TOTAL: int = max(1, int(os.getenv("WORKER_SHARD_TOTAL", 1) or 1))
    SMTP_IO_MAX_WORKERS: int = max(16, min(128, int(os.getenv("SMTP_IO_MAX_WORKERS", 64) or 64)))

    # Mobile & Remote Real-Time Alerts ($0 Budget)
    ALERT_EMAIL: str = os.getenv("ALERT_EMAIL", "") # Personal phone email (Gmail/iCloud) for instant push alerts
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")
    ADMIN_TELEGRAM_CHAT_ID: str = os.getenv("ADMIN_TELEGRAM_CHAT_ID", "")
    DISCORD_WEBHOOK_URL: str = os.getenv("DISCORD_WEBHOOK_URL", "")
    NTFY_TOPIC: str = os.getenv("NTFY_TOPIC", "") # Free instant phone push via ntfy.sh app (zero signup)

    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()
