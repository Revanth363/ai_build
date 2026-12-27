from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    jwt_secret: str = "dev-secret-change-in-prod"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440
    webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval_hooks: bool = True
    database_url: str = "sqlite:///./tomato.db"
    redis_url: str = ""
    gemini_api_key: str = ""
    port: int = 8000

    # Dispatch & location tuning
    rider_offline_seconds: int = 60
    offer_timeout_seconds: int = 30
    dispatch_radius_km: float = 10.0

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
