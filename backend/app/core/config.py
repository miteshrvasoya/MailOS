from pydantic_settings import BaseSettings
from typing import Optional

class Settings(BaseSettings):
    PROJECT_NAME: str = "MailOS Backend"
    API_V1_STR: str = "/api/v1"
    
    DEBUG: bool = False
    
    BACKEND_CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "https://mail-os.vercel.app",
        "https://www.mailos.in",
        "https://mailos.in",
    ]
    
    OPENAI_API_KEY: Optional[str] = None
    
    # OpenRouter / AI Settings
    OPENROUTER_API_KEY: Optional[str] = None
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    AI_MODEL: str = "nvidia/nemotron-3-super-120b-a12b:free"
    AI_BATCH_SIZE: int = 5  # Number of emails to classify per API call
    
    # Gmail Integration
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None
    GOOGLE_REDIRECT_URI: Optional[str] = "http://localhost:3000/api/auth/callback/google"

    # Outlook / Microsoft Graph (Azure app registration, delegated permissions)
    MS_CLIENT_ID: Optional[str] = None
    MS_CLIENT_SECRET: Optional[str] = None
    MS_TENANT: str = "common"  # "common" = personal + work/school accounts
    MS_REDIRECT_URI: Optional[str] = "http://localhost:3000/outlook/callback"

    # Google Cloud Pub/Sub (Gmail Push Notifications)
    GOOGLE_CLOUD_PROJECT_ID: Optional[str] = None
    PUBSUB_TOPIC_NAME: str = "mailos-email-events"
    PUBSUB_VERIFICATION_TOKEN: Optional[str] = None

    # SMTP / Admin Notifications
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None  # e.g., mailos.precizn@gmail.com
    SMTP_PASSWORD: Optional[str] = None  # Gmail App Password
    ADMIN_NOTIFY_EMAIL: str = "mailos.precizn@gmail.com"

    
    POSTGRES_SERVER: str
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_DB: str
    POSTGRES_PORT: str = "5432"
    
    SQLALCHEMY_DATABASE_URI: Optional[str] = None

    class Config:
        case_sensitive = True
        env_file = ".env"

    def __init__(self, **data):
        super().__init__(**data)
        if not self.SQLALCHEMY_DATABASE_URI:
            self.SQLALCHEMY_DATABASE_URI = f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

settings = Settings()
