"""Saves the ladder's state in Firebase (the scanner's FirestoreBackend), so a Render restart loses nothing."""
import logging

logger = logging.getLogger("OptionsLadderCloud")
DOC_NAME = "btc_options_ladder"


class FirestoreStore:
    def __init__(self, doc_name=DOC_NAME):
        from src.storage.firestore_backend import FirestoreBackend
        self.fb = FirestoreBackend()
        self.doc_name = doc_name

    def _doc(self):
        return self.fb.client.document(f"{self.fb.get_collection_path('state')}/{self.doc_name}")

    def load(self):
        if not self.fb.is_connected:
            return None
        snap = self._doc().get()
        self.fb.record_usage(reads=1)
        return snap.to_dict() if snap.exists else None

    def save(self, state):
        if not self.fb.is_connected or not self.fb.can_write(is_critical=True):
            return
        try:
            self._doc().set(state)
            self.fb.record_usage(writes=1)
        except Exception as e:
            logger.warning(f"Options ladder Firestore save failed: {e}")
