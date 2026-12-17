from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    database_url: str = ""
    upstox_access_token: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    watchlist_symbols: str = ""
    signal_only: bool = True
    orders_enabled: bool = False
    timezone: str = "Asia/Kolkata"
    min_score: int = Field(default=75, ge=65, le=95)
    enable_module_a: bool = True
    enable_module_b: bool = True
    feed_stale_seconds: int = Field(default=45, ge=10, le=300)
    cooldown_minutes: int = Field(default=30, ge=5, le=240)
    max_symbols: int = Field(default=60, ge=1, le=100)

    @property
    def symbols(self) -> list[str]:
        return sorted({
            symbol.strip().upper()
            for symbol in self.watchlist_symbols.split(",")
            if symbol.strip()
        })[: self.max_symbols]

    def validate_runtime(self) -> None:
        if self.orders_enabled or not self.signal_only:
            raise RuntimeError(
                "Safety lock: this application is signal-only; orders must remain disabled."
            )
        if not (self.enable_module_a or self.enable_module_b):
            raise RuntimeError("At least one signal module must be enabled.")

        if self.app_env.strip().lower() != "production":
            return

        required = {
            "DATABASE_URL": self.database_url,
            "UPSTOX_ACCESS_TOKEN": self.upstox_access_token,
            "TELEGRAM_BOT_TOKEN": self.telegram_bot_token,
            "TELEGRAM_CHAT_ID": self.telegram_chat_id,
            "WATCHLIST_SYMBOLS": ",".join(self.symbols),
        }
        missing = [name for name, value in required.items() if not value.strip()]
        if missing:
            raise RuntimeError(
                "Production startup blocked; missing required settings: "
                + ", ".join(missing)
            )

        query = parse_qs(urlsplit(self.database_url).query)
        sslmode = (query.get("sslmode") or [""])[0].lower()
        if sslmode not in {"require", "verify-ca", "verify-full"}:
            raise RuntimeError(
                "Production DATABASE_URL must specify sslmode=require or stronger."
            )


settings = Settings()
settings.validate_runtime()
