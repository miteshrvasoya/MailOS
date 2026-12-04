from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from sqlmodel import Session, select
from app.models.user import User
from app.models.google_credential import GoogleCredential
from app.models.mail_label import MailLabel
from app.core.config import settings
from app.services.mail_provider import MailProvider, HistoryExpiredError
import logging
import email.utils
import threading
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# Max concurrent Gmail API calls
GMAIL_FETCH_WORKERS = 10

class GmailService(MailProvider):
    name = "gmail"

    def __init__(self, user: User, db: Session):
        super().__init__(user, db)
        self.thread_local = threading.local()
        try:
            self.creds = self._get_credentials()
            # We don't initialize self.service here anymore; use _get_service() instead
        except Exception as e:
            logger.error(f"Failed to initialize Gmail credentials for user {user.id}: {e}")
            raise e

    def _get_service(self):
        """Thread-safe way to get the Gmail service."""
        if not hasattr(self.thread_local, 'service'):
            logger.info(f"GmailService: Creating new service instance for thread {threading.current_thread().name}")
            self.thread_local.service = build('gmail', 'v1', credentials=self.creds, cache_discovery=False)
        return self.thread_local.service

    def _get_credentials(self) -> Credentials:
        stmt = select(GoogleCredential).where(GoogleCredential.user_id == self.user.id)
        cred_model = self.db.exec(stmt).first()
        
        if not cred_model:
            raise Exception("User not connected to Gmail")
            
        creds = Credentials(
            token=cred_model.access_token,
            refresh_token=cred_model.refresh_token,
            token_uri=cred_model.token_uri,
            client_id=settings.GOOGLE_CLIENT_ID,
            client_secret=settings.GOOGLE_CLIENT_SECRET,
            expiry=cred_model.expiry,
            scopes=cred_model.scopes.split(' ') if cred_model.scopes and ' ' in cred_model.scopes else (cred_model.scopes.split(',') if cred_model.scopes else [])
        )
        
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                # Update DB with new token
                cred_model.access_token = creds.token
                cred_model.updated_at = datetime.utcnow()
                self.db.add(cred_model)
                self.db.commit()
                logger.info(f"Refreshed Gmail access token for user {self.user.id}")
                print(f"Refreshed Gmail access token for user {self.user.id}")
            except Exception as e:
                logger.error(f"Failed to refresh Gmail token for user {self.user.id}: {e}")
                print(f"Failed to refresh Gmail token for user {self.user.id}: {e}")
        return creds

    def _fetch_single_message(self, msg_id: str) -> Optional[Dict[str, Any]]:
        """Fetch and parse a single Gmail message. Thread-safe."""
        try:
            service = self._get_service()
            full_msg = service.users().messages().get(
                userId='me', id=msg_id, format='full'
            ).execute()
            return self._parse_message(full_msg)
        except Exception as e:
            logger.warning(f"GmailService: Failed to fetch message {msg_id}: {e}")
            return None

    def _fetch_messages_concurrent(self, message_ids: List[str]) -> List[Dict[str, Any]]:
        """
        Fetch multiple Gmail messages concurrently using ThreadPoolExecutor.
        Returns parsed email dicts in order, skipping failures.
        """
        if not message_ids:
            return []

        import time as _time
        start = _time.time()
        results: List[Optional[Dict[str, Any]]] = [None] * len(message_ids)
        failed_count = 0

        with ThreadPoolExecutor(max_workers=GMAIL_FETCH_WORKERS) as executor:
            future_to_idx = {
                executor.submit(self._fetch_single_message, mid): idx
                for idx, mid in enumerate(message_ids)
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                try:
                    results[idx] = future.result()
                except Exception as e:
                    failed_count += 1
                    logger.warning(f"Concurrent fetch error for index {idx}: {e}")

        fetched = [r for r in results if r is not None]
        elapsed = _time.time() - start
        logger.info(f"GmailService: Concurrently fetched {len(fetched)}/{len(message_ids)} messages in {elapsed:.1f}s ({failed_count} failed)")
        return fetched

    def fetch_preview_emails(self, limit: int = 50) -> List[Dict[str, Any]]:
        """
        Fetch recent emails for preview using concurrent fetching.
        """
        logger.info(f"GmailService: Fetching preview emails with limit {limit}")
        try:
            service = self._get_service()
            results = service.users().messages().list(
                userId='me', q='newer_than:7d', maxResults=limit
            ).execute()
            messages = results.get('messages', [])
            message_ids = [msg['id'] for msg in messages]

            logger.info(f"GmailService: Found {len(message_ids)} message IDs")
            logger.info(f"Fetching {len(message_ids)} messages concurrently...")
            print(f"Fetching {len(message_ids)} messages concurrently...")
            print(f"Message IDs: {message_ids}")
            return self._fetch_messages_concurrent(message_ids)
        except Exception as e:
            logger.error(f"GmailService: Preview sync failed: {e}")
            print(f"Preview sync failed: {e}")
            raise e

    def fetch_all_missing_emails(self) -> List[Dict[str, Any]]:
        """
        Fetch all missing emails by paginating through the INBOX.
        Stops when it encounters a batch of emails that are mostly already in the database,
        indicating we have caught up to the previously synced history.
        """
        from app.models.email import EmailInsight
        
        logger.info(f"GmailService: Fetching all missing emails for user {self.user.id}")
        try:
            service = self._get_service()
            all_message_ids = []
            page_token = None
            max_pages = 20  # Safeguard against infinite loops (e.g. 20 * 100 = 2000 messages at max)
            page_count = 0
            
            while page_count < max_pages:
                page_count += 1
                kwargs = {
                    'userId': 'me',
                    'q': 'in:inbox',
                    'maxResults': 100
                }
                if page_token:
                    kwargs['pageToken'] = page_token
                    
                results = service.users().messages().list(**kwargs).execute()
                messages = results.get('messages', [])
                
                if not messages:
                    break
                    
                # Extract IDs
                batch_ids = [msg['id'] for msg in messages]
                
                # Check how many of these are already in the database
                existing_count = 0
                if batch_ids:
                    stmt = select(EmailInsight.provider_message_id).where(
                        EmailInsight.user_id == self.user.id,
                        EmailInsight.provider_message_id.in_(batch_ids)
                    )
                    existing_msgs = self.db.exec(stmt).all()
                    existing_set = set(existing_msgs)
                    existing_count = len(existing_set)
                    
                    # Add only missing ones to our fetch list
                    missing_ids = [mid for mid in batch_ids if mid not in existing_set]
                    all_message_ids.extend(missing_ids)
                
                # Stop condition: if most of this batch is already in DB, we've caught up
                if existing_count > len(batch_ids) * 0.8:  # 80% overlap means we've reached old emails
                    logger.info(f"GmailService: Stopping pagination, found {existing_count}/{len(batch_ids)} existing emails in batch.")
                    break
                    
                page_token = results.get('nextPageToken')
                if not page_token:
                    break
            
            logger.info(f"GmailService: Discovered {len(all_message_ids)} missing messages across {page_count} pages.")
            
            if not all_message_ids:
                return []
                
            return self._fetch_messages_concurrent(all_message_ids)

        except Exception as e:
            logger.error(f"GmailService: Fetch all missing emails failed: {e}")
            raise e

    def ensure_label(self, name: str) -> str:
        """
        Check if a label exists in Gmail. If not, create it.
        Optionally assigns a random color if user.enable_label_colors is True.
        Return the provider_label_id.
        Requires 'https://www.googleapis.com/auth/gmail.modify' scope.
        """
        try:
            service = self._get_service()
            # List labels
            response = service.users().labels().list(userId='me').execute()
            labels = response.get('labels', [])
            
            # Check for existing — don't modify colors on existing labels
            for label in labels:
                if label['name'].lower() == name.lower():
                    self._cache_label_in_db(name, label['id'])
                    return label['id']
            
            # Create if not found
            label_body = {
                "name": name,
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show"
            }

            # Optionally assign a random color
            if getattr(self.user, 'enable_label_colors', False):
                try:
                    from app.utils.label_colors import get_label_color_body
                    color = get_label_color_body()
                    if color:
                        label_body["color"] = color
                        logger.info(f"GmailService: Assigning color {color['backgroundColor']} to label '{name}'")
                except Exception as color_err:
                    logger.warning(f"GmailService: Color generation failed, creating label without color: {color_err}")

            created_label = service.users().labels().create(userId='me', body=label_body).execute()
            self._cache_label_in_db(name, created_label['id'])
            logger.info(f"GmailService: Created label '{name}'")
            return created_label['id']
            
        except Exception as e:
            logger.error(f"GmailService: Failed to ensure label '{name}': {e}")
            raise e

    def _cache_label_in_db(self, name: str, provider_label_id: str):
        # Check if already in DB
        existing = self.db.exec(select(MailLabel).where(MailLabel.user_id == self.user.id, MailLabel.provider_label_id == provider_label_id)).first()
        if not existing:
            new_label = MailLabel(
                user_id=self.user.id,
                name=name,
                provider_label_id=provider_label_id
            )
            self.db.add(new_label)
            self.db.commit()

    def rename_label_prefix(self, old_prefix: str, new_prefix: str) -> dict:
        """
        Rename all Gmail labels from old_prefix/* to new_prefix/*.
        Returns dict with {renamed, failed, details}.
        """
        renamed = 0
        failed = 0
        details = []

        try:
            service = self._get_service()
            response = service.users().labels().list(userId='me').execute()
            labels = response.get('labels', [])

            for label in labels:
                label_name = label.get('name', '')
                # Match labels that start with "old_prefix/" (case-insensitive start)
                if label_name.lower().startswith(f"{old_prefix.lower()}/"):
                    # Build new name: replace the prefix part
                    suffix = label_name[len(old_prefix):]  # e.g. "/Work"
                    new_name = f"{new_prefix}{suffix}"  # e.g. "MyApp/Work"

                    try:
                        service.users().labels().patch(
                            userId='me',
                            id=label['id'],
                            body={"name": new_name}
                        ).execute()

                        # Update local DB cache
                        db_label = self.db.exec(
                            select(MailLabel).where(
                                MailLabel.user_id == self.user.id,
                                MailLabel.provider_label_id == label['id']
                            )
                        ).first()
                        if db_label:
                            db_label.name = new_name
                            self.db.add(db_label)

                        renamed += 1
                        details.append(f"Renamed: {label_name} → {new_name}")
                        logger.info(f"GmailService: Renamed label '{label_name}' → '{new_name}'")
                    except Exception as e:
                        failed += 1
                        details.append(f"Failed: {label_name} — {str(e)}")
                        logger.error(f"GmailService: Failed to rename label '{label_name}': {e}")

            # Also handle exact match of the prefix itself (e.g. "MailOS" without slash)
            for label in labels:
                if label.get('name', '').lower() == old_prefix.lower():
                    try:
                        service.users().labels().patch(
                            userId='me',
                            id=label['id'],
                            body={"name": new_prefix}
                        ).execute()
                        db_label = self.db.exec(
                            select(MailLabel).where(
                                MailLabel.user_id == self.user.id,
                                MailLabel.provider_label_id == label['id']
                            )
                        ).first()
                        if db_label:
                            db_label.name = new_prefix
                            self.db.add(db_label)
                        renamed += 1
                        details.append(f"Renamed: {old_prefix} → {new_prefix}")
                    except Exception as e:
                        failed += 1
                        details.append(f"Failed: {old_prefix} — {str(e)}")

            self.db.commit()

        except Exception as e:
            logger.error(f"GmailService: rename_label_prefix failed: {e}")
            raise e

        return {"renamed": renamed, "failed": failed, "details": details}

    def apply_label(self, provider_message_id: str, provider_label_id: str):
        """
        Apply a label to a message.
        Requires 'https://www.googleapis.com/auth/gmail.modify' scope.
        Safe: Does NOT remove labels or archive.
        """
        try:
            service = self._get_service()
            body = {
                "addLabelIds": [provider_label_id]
            }
            service.users().messages().modify(userId='me', id=provider_message_id, body=body).execute()
            logger.info(f"GmailService: Applied label {provider_label_id} to message {provider_message_id}")
            print(f"Applied label {provider_label_id} to message {provider_message_id}")
        except Exception as e:
            print(f"Failed to apply label: {e}")
            logger.error(f"GmailService: Failed to apply label {provider_label_id} to {provider_message_id}: {e}")
            raise e

    def _parse_message(self, full_msg: Dict[str, Any]) -> Dict[str, Any]:
        """Parse a Gmail message into a standardized dict."""
        headers = full_msg['payload'].get('headers', [])
        subject = next((h['value'] for h in headers if h['name'] == 'Subject'), '(No Subject)')
        sender = next((h['value'] for h in headers if h['name'] == 'From'), '(Unknown Sender)')
        date_str = next((h['value'] for h in headers if h['name'] == 'Date'), None)
        sent_at = None
        if date_str:
            try:
                sent_at = email.utils.parsedate_to_datetime(date_str)
            except Exception as e:
                logger.warning(f"Failed to parse date string '{date_str}': {e}")

            print(f"Parsed message: {full_msg}")

        snippet = full_msg.get('snippet', '')

        return {
            "provider_message_id": full_msg['id'],
            "thread_id": full_msg['threadId'],
            "subject": subject,
            "sender": sender,
            "sent_at": sent_at,
            "snippet": snippet,
            "body": snippet
        }

    # ─── Auto-Clean Actions ─────────────────────────────────────────

    def trash_message(self, message_id: str) -> bool:
        """Move a message to Gmail Trash. Returns True on success."""
        try:
            service = self._get_service()
            service.users().messages().trash(userId='me', id=message_id).execute()
            logger.info(f"GmailService: Trashed message {message_id} for user {self.user.id}")
            return True
        except Exception as e:
            logger.error(f"GmailService: Failed to trash message {message_id}: {e}")
            return False

    def delete_message(self, message_id: str) -> bool:
        """Permanently delete a message. Returns True on success."""
        try:
            service = self._get_service()
            service.users().messages().delete(userId='me', id=message_id).execute()
            logger.info(f"GmailService: Permanently deleted message {message_id} for user {self.user.id}")
            return True
        except Exception as e:
            logger.error(f"GmailService: Failed to delete message {message_id}: {e}")
            return False

    def archive_message(self, message_id: str) -> bool:
        """Archive a message (remove INBOX label). Returns True on success."""
        try:
            service = self._get_service()
            service.users().messages().modify(
                userId='me',
                id=message_id,
                body={'removeLabelIds': ['INBOX']}
            ).execute()
            logger.info(f"GmailService: Archived message {message_id} for user {self.user.id}")
            return True
        except Exception as e:
            logger.error(f"GmailService: Failed to archive message {message_id}: {e}")
            return False

    def get_profile(self) -> Dict[str, Any]:
        """Get Gmail profile including current historyId."""
        try:
            service = self._get_service()
            profile = service.users().getProfile(userId='me').execute()
            logger.info(f"GmailService: Profile fetched, historyId={profile.get('historyId')}")
            return profile
        except Exception as e:
            logger.error(f"GmailService: Failed to get Gmail profile: {e}")
            raise e

    def fetch_new_emails(self, start_history_id: str) -> tuple:
        """
        Fetch only new emails since last sync using Gmail History API.
        Returns (list_of_email_dicts, new_history_id).
        Raises HistoryExpiredError if the historyId is too old.
        """
        logger.info(f"GmailService: Fetching new emails since history_id {start_history_id}")
        try:
            new_message_ids = set()
            page_token = None
            new_history_id = start_history_id
            page_count = 0

            while True:
                params = {
                    'userId': 'me',
                    'startHistoryId': start_history_id,
                    'historyTypes': ['messageAdded'],
                }
                if page_token:
                    params['pageToken'] = page_token

                service = self._get_service()
                history_response = service.users().history().list(**params).execute()
                
                history_records = history_response.get('history', [])
                page_count += 1
                logger.info(f"GmailService: History page {page_count}: {len(history_records)} records")
                for record in history_records:
                    for msg_added in record.get('messagesAdded', []):
                        msg = msg_added.get('message', {})
                        labels = msg.get('labelIds', [])
                        if 'INBOX' in labels:
                            new_message_ids.add(msg['id'])

                new_history_id = history_response.get('historyId', new_history_id)
                page_token = history_response.get('nextPageToken')
                if not page_token:
                    break

            # Fetch full details concurrently
            logger.info(f"GmailService: Found {len(new_message_ids)} new message IDs, fetching concurrently...")
            preview_data = self._fetch_messages_concurrent(list(new_message_ids))
            return preview_data, new_history_id

        except Exception as e:
            error_str = str(e)
            if '404' in error_str or 'notFound' in error_str:
                logger.warning("GmailService: History expired, falling back to full sync")
                raise HistoryExpiredError("Gmail history has expired, full sync required")
            logger.error(f"GmailService: Incremental sync failed: {e}")
            raise e

    @classmethod
    def message_url(cls, thread_id: str) -> str:
        return f"https://mail.google.com/mail/u/0/#all/{thread_id or ''}"
