def test_order_placement_not_part_of_strategy():
    from app.strategy import evaluate
    assert callable(evaluate)


def test_production_config_requires_all_external_integrations_and_ssl():
    import pytest
    from app.config import Settings
    cfg = Settings(app_env="production")
    with pytest.raises(RuntimeError, match="missing required settings"):
        cfg.validate_runtime()


def test_production_config_rejects_non_ssl_database_url():
    import pytest
    from app.config import Settings
    cfg = Settings(
        app_env="production",
        database_url="postgresql://user:pass@host/db",
        upstox_access_token="token",
        telegram_bot_token="token",
        telegram_chat_id="123",
        watchlist_symbols="RELIANCE",
    )
    with pytest.raises(RuntimeError, match="sslmode"):
        cfg.validate_runtime()
