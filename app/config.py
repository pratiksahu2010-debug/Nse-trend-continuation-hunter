from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)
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
        return sorted({s.strip().upper() for s in self.watchlist_symbols.split(",") if s.strip()})[:self.max_symbols]

settings = Settings()
if settings.orders_enabled or not settings.signal_only:
    raise RuntimeError("Safety lock: this application is signal-only; orders must remain disabled.")
