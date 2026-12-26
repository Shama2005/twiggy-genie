"""Server-owned in-memory conversation store for Phase 5.2 MVP.

Limitations (intentional for MVP):
- Conversations reset whenever the backend process restarts.
- State is local to a single worker process (not shared across multiple workers/replicas).
- Future phases may swap this store for SQLAlchemy-backed persistence without changing the orchestrator.
"""

import asyncio
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ConversationNotFoundError(KeyError):
    """Raised when a conversation does not exist, has expired, or belongs to another user."""


class ConversationLimitError(RuntimeError):
    """Raised when per-user or global conversation limits prevent creating a new conversation."""


class ConversationActiveError(RuntimeError):
    """Raised when attempting to delete a conversation that has an active reservation."""


@dataclass
class PendingConfirmation:
    """Server-held preview confirmation metadata for deterministic order-placement gating.

    The raw `confirmation_id` (`cnf_...`) stays strictly in server memory and is never
    sent to the LLM, logs, or SSE stream.
    """

    confirmation_id: str
    confirmation_ref: str
    restaurant_id: str | None
    total: int
    requires_extra_confirmation: bool
    expires_at: datetime | None
    created_turn_index: int


class ConversationLease:
    """Idempotent reservation lease keeping a conversation active until released.

    Safe to release from generator `finally`, response `finally`, explicit cleanup,
    or a weakref finalizer. Multiple calls to `release()` decrement `_active_turns`
    at most once.
    """

    def __init__(self, conversation: "Conversation") -> None:
        self._conversation = conversation
        self._lock = threading.Lock()
        self._released = False

    @property
    def conversation(self) -> "Conversation":
        return self._conversation

    @property
    def released(self) -> bool:
        with self._lock:
            return self._released

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._conversation._decrement_active_turns()

    def __enter__(self) -> "ConversationLease":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()


@dataclass
class Conversation:
    """Single user-owned multi-turn conversation with its own concurrency lock."""

    id: str
    user_id: str
    created_at: datetime
    updated_at: datetime
    turn_count: int = 0
    messages: list[dict[str, Any]] = field(default_factory=list)
    pending_confirmation: PendingConfirmation | None = None
    _lock: asyncio.Lock | None = field(default=None, init=False, repr=False)
    _active_turns: int = field(default=0, init=False, repr=False)
    _state_mutex: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def get_lock(self) -> asyncio.Lock:
        """Lazily create an asyncio.Lock bound to the active event loop."""
        with self._state_mutex:
            if self._lock is None:
                self._lock = asyncio.Lock()
            return self._lock

    @property
    def active_turn_count(self) -> int:
        """Return the current number of active reservations/turns for this conversation."""
        with self._state_mutex:
            return self._active_turns

    def is_active(self) -> bool:
        """Return True while a turn is actively running or waiting on this conversation."""
        with self._state_mutex:
            return self._active_turns > 0

    def _increment_active_turns(self) -> None:
        with self._state_mutex:
            self._active_turns += 1

    def _decrement_active_turns(self) -> None:
        with self._state_mutex:
            self._active_turns = max(0, self._active_turns - 1)

    def reserve(self) -> ConversationLease:
        """Synchronously reserve this conversation as active until the returned lease is released."""
        self._increment_active_turns()
        return ConversationLease(self)

    @contextmanager
    def mark_active(self) -> Iterator[None]:
        """Track an active turn so eviction/expiry never drops an in-flight conversation."""
        lease = self.reserve()
        try:
            yield
        finally:
            lease.release()

    def is_expired(self, *, now: datetime, ttl_seconds: float) -> bool:
        return (now - self.updated_at) >= timedelta(seconds=ttl_seconds)

    def to_public_summary(self) -> dict[str, Any]:
        """Return safe conversation metadata without raw confirmation secrets."""
        pending = None
        if self.pending_confirmation is not None:
            pending = {
                "confirmation_ref": self.pending_confirmation.confirmation_ref,
                "restaurant_id": self.pending_confirmation.restaurant_id,
                "total": self.pending_confirmation.total,
                "requires_extra_confirmation": self.pending_confirmation.requires_extra_confirmation,
                "expires_at": (
                    self.pending_confirmation.expires_at.isoformat()
                    if self.pending_confirmation.expires_at is not None
                    else None
                ),
            }
        return {
            "conversation_id": self.id,
            "turn_count": self.turn_count,
            "message_count": len(self.messages),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "pending_confirmation": pending,
        }


class ConversationStore:
    """Thread-safe, per-user isolated, quota-enforced, TTL-expiring in-memory store.

    Eviction guarantees:
    - Expired inactive conversations are evicted first (clearing pending confirmations).
    - Exceeding per-user quota evicts ONLY that same user's oldest inactive conversation.
    - Exceeding global capacity NEVER evicts another user's conversations; raises
      ConversationLimitError (HTTP 429) if no slot is available.
    - Conversations with an active processing turn (`is_active() == True`) are never evicted.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = 1800.0,
        max_conversations: int = 500,
        max_conversations_per_user: int = 10,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0.")
        if max_conversations <= 0:
            raise ValueError("max_conversations must be greater than 0.")
        if max_conversations_per_user <= 0:
            raise ValueError("max_conversations_per_user must be greater than 0.")
        self._ttl_seconds = ttl_seconds
        self._max_conversations = max_conversations
        self._max_conversations_per_user = max_conversations_per_user
        self._clock = clock
        self._store: dict[str, Conversation] = {}
        self._mutex = threading.Lock()

    def _drop_conversation_locked(self, cid: str) -> None:
        conv = self._store.pop(cid, None)
        if conv is not None:
            conv.pending_confirmation = None

    def _evict_expired_locked(self, now: datetime) -> None:
        expired_ids = [
            cid
            for cid, conv in self._store.items()
            if not conv.is_active()
            and conv.is_expired(now=now, ttl_seconds=self._ttl_seconds)
        ]
        for cid in expired_ids:
            self._drop_conversation_locked(cid)

    def _evict_user_oldest_inactive_locked(self, user_id: str) -> bool:
        candidates = [
            cid
            for cid, conv in self._store.items()
            if conv.user_id == user_id and not conv.is_active()
        ]
        if not candidates:
            return False
        oldest_id = min(candidates, key=lambda cid: self._store[cid].updated_at)
        self._drop_conversation_locked(oldest_id)
        return True

    def _get_or_create_locked(
        self,
        *,
        user_id: str,
        conversation_id: str | None,
        now: datetime,
    ) -> Conversation:
        self._evict_expired_locked(now)
        if conversation_id is None:
            # 1. Enforce per-user quota by evicting only this user's oldest inactive chats.
            user_count = sum(1 for c in self._store.values() if c.user_id == user_id)
            while user_count >= self._max_conversations_per_user:
                if not self._evict_user_oldest_inactive_locked(user_id):
                    raise ConversationLimitError(
                        "Maximum active conversations reached for this user; please try again shortly."
                    )
                user_count -= 1

            # 2. Enforce global capacity without ever evicting another user's conversation.
            if len(self._store) >= self._max_conversations:
                if not self._evict_user_oldest_inactive_locked(user_id):
                    raise ConversationLimitError(
                        "Server conversation capacity reached; please try again later."
                    )

            cid = str(uuid.uuid4())
            conv = Conversation(
                id=cid,
                user_id=user_id,
                created_at=now,
                updated_at=now,
            )
            self._store[cid] = conv
            return conv

        normalized_id = conversation_id.strip()
        conv = self._store.get(normalized_id)
        # Same error for missing, expired, and cross-user IDs prevents ID enumeration.
        if conv is None or conv.user_id != user_id:
            raise ConversationNotFoundError("Conversation not found or expired.")
        return conv

    def get_or_create(self, *, user_id: str, conversation_id: str | None) -> Conversation:
        """Create a new conversation or load an existing non-expired one owned by `user_id`."""
        now = self._clock()
        with self._mutex:
            return self._get_or_create_locked(
                user_id=user_id,
                conversation_id=conversation_id,
                now=now,
            )

    def reserve_or_create(
        self,
        *,
        user_id: str,
        conversation_id: str | None,
    ) -> tuple[Conversation, ConversationLease]:
        """Atomically create or load a conversation owned by `user_id` and reserve it as active."""
        now = self._clock()
        with self._mutex:
            conv = self._get_or_create_locked(
                user_id=user_id,
                conversation_id=conversation_id,
                now=now,
            )
            lease = conv.reserve()
            return conv, lease

    def get(self, *, user_id: str, conversation_id: str) -> Conversation:
        """Fetch an existing non-expired conversation strictly owned by `user_id`."""
        now = self._clock()
        with self._mutex:
            self._evict_expired_locked(now)
            conv = self._store.get(conversation_id.strip())
            if conv is None or conv.user_id != user_id:
                raise ConversationNotFoundError("Conversation not found or expired.")
            return conv

    def delete(self, *, user_id: str, conversation_id: str) -> None:
        """Delete an existing inactive conversation strictly owned by `user_id`."""
        now = self._clock()
        with self._mutex:
            self._evict_expired_locked(now)
            normalized_id = conversation_id.strip()
            conv = self._store.get(normalized_id)
            if conv is None or conv.user_id != user_id:
                raise ConversationNotFoundError("Conversation not found or expired.")
            if conv.is_active():
                raise ConversationActiveError(
                    "Cannot delete a conversation while a response is still in progress."
                )
            self._drop_conversation_locked(normalized_id)

    def touch(self, conv: Conversation) -> None:
        """Refresh `updated_at` using the store's clock."""
        with self._mutex:
            conv.updated_at = self._clock()

    def count(self) -> int:
        now = self._clock()
        with self._mutex:
            self._evict_expired_locked(now)
            return len(self._store)

    def count_for_user(self, user_id: str) -> int:
        now = self._clock()
        with self._mutex:
            self._evict_expired_locked(now)
            return sum(1 for c in self._store.values() if c.user_id == user_id)
