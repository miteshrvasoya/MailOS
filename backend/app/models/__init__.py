from .user import User
from .email import EmailInsight
from .rule import Rule
from .preference import UserIntentPreference
from .action import EmailAction
from .mail_label import MailLabel
from .google_credential import GoogleCredential
from .outlook_credential import OutlookCredential
from .category import Category
from .snoozed_email import SnoozedEmail
from .digest import Digest
from .notification import Notification
from .ai_log import AILog
from .task import Task
from .auto_clean_rule import AutoCleanRule
from .gmail_watch import GmailWatch
from .processed_message import ProcessedMessage

# For Alembic/SQLModel to detect
__all__ = [
    "User", "EmailInsight", "Rule", "UserIntentPreference", 
    "EmailAction", "MailLabel", "GoogleCredential", "OutlookCredential", 
    "Category", "SnoozedEmail", "Digest", "Notification",
    "AILog", "Task", "AutoCleanRule",
    "GmailWatch", "ProcessedMessage",
]

