"""
Background Sync Worker
Periodically syncs Gmail for all connected users using incremental sync.
"""
import logging
from datetime import datetime, timezone, timedelta
from sqlalchemy import or_
from sqlmodel import Session, select
from app.db.session import engine
from app.models.user import User
from app.models.google_credential import GoogleCredential
from app.models.outlook_credential import OutlookCredential
from app.services.mail_provider import get_provider, HistoryExpiredError
from app.services.email_processor import store_raw_emails, classify_stored_emails
from app.services.digest_service import generate_digest

logger = logging.getLogger(__name__)

# Minimum interval between syncs per user (avoid hammering Gmail API)
MIN_SYNC_INTERVAL = timedelta(minutes=5)


def sync_user_emails(user: User, db: Session) -> dict:
    """
    Sync emails for a single user. Uses incremental sync when possible.
    Returns a summary dict.
    """
    from app.services.sync_manager import sync_manager
    
    sync_manager.start_sync(user.id, type="background")
    
    try:
        service = get_provider(user, db)
        raw_emails = []
        new_history_id = None
        sync_type = "full"

        # Attempt incremental sync 
        if user.sync_cursor:
            try:
                raw_emails, new_history_id = service.fetch_new_emails(user.sync_cursor)
                sync_type = "incremental"
            except HistoryExpiredError:
                logger.warning(f"History expired for user {user.id}, falling back to full sync")
                raw_emails = []

        # Full sync fallback
        if sync_type == "full" or (not raw_emails and not new_history_id):
            raw_emails = service.fetch_all_missing_emails()
            sync_type = "full"

        # Get latest historyId  
        if not new_history_id:
            try:
                profile = service.get_profile()
                new_history_id = profile.get('historyId')
            except Exception as e:
                logger.warning(f"Failed to get historyId for user {user.id}: {e}")

        # Update total
        sync_manager.set_total(user.id, len(raw_emails))

        # --- Phase 1: Store Raw Emails ---
        storage_stats = store_raw_emails(db, user, raw_emails, is_preview=False)
        
        # --- Phase 2: Classify Emails & Extract Tasks ---
        # Classify all new emails (plus any stale pending) in batches automatically
        classify_stats = classify_stored_emails(
            db, 
            user, 
            limit=max(50, len(raw_emails)), 
            gmail_service=service
        )

        processed = storage_stats.stored + classify_stats.classified

        # --- Phase 3: Generate Insights & Digest ---
        try:
            generate_digest(db, user.id, "daily")
            logger.info(f"Background sync: Digest generated for user {user.id}")
        except Exception as digest_err:
            logger.error(f"Background sync: Failed to generate digest for user {user.id}: {digest_err}")

        # Update sync state
        if new_history_id:
            user.sync_cursor = new_history_id
        user.last_sync_at = datetime.now(timezone.utc)
        db.add(user)
        db.commit()

        sync_manager.finish_sync(user.id, status="completed", message=f"Synced {processed} emails")

        return {
            "user_id": str(user.id),
            "sync_type": sync_type,
            "emails_fetched": len(raw_emails),
            "emails_processed": processed,
        }

    except Exception as e:
        logger.error(f"Background sync failed for user {user.id}: {e}")
        sync_manager.finish_sync(user.id, status="error", message=str(e))
        return {
            "user_id": str(user.id),
            "error": str(e),
        }


def run_background_sync():
    """
    Main entry point for the background sync job.
    Iterates over all connected users and syncs their emails.
    """
    logger.info("Background sync starting...")
    
    with Session(engine) as db:
        # Find all users with a connected mailbox (Gmail or Outlook) who have auto-fetch enabled
        gmail_users = select(GoogleCredential.user_id)
        outlook_users = select(OutlookCredential.user_id)
        stmt = select(User).where(
            User.is_active == True,
            User.auto_fetch_enabled == True,
            or_(
                (User.provider == "gmail") & User.id.in_(gmail_users),
                (User.provider == "outlook") & User.id.in_(outlook_users),
            ),
        )
        users = db.exec(stmt).all()
        
        now = datetime.now(timezone.utc)
        results = []
        
        for user in users:
            # Respect user-specific interval (with a 5-min floor to avoid API abuse)
            interval_minutes = max(5, user.sync_interval_minutes or 60)
            interval = timedelta(minutes=interval_minutes)
            
            if user.last_sync_at and (now - user.last_sync_at) < interval:
                logger.debug(f"Skipping user {user.id}: synced {(now - user.last_sync_at).seconds}s ago, interval {interval_minutes}m")
                continue
                
            result = sync_user_emails(user, db)
            results.append(result)
            
        synced_count = sum(1 for r in results if 'error' not in r)
        error_count = sum(1 for r in results if 'error' in r)
        
        logger.info(f"Background sync complete: {synced_count} users synced, {error_count} errors")
        
    return results
