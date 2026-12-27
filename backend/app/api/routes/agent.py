"""Authenticated SSE chat endpoint and conversation management routes for Twiggy Genie."""

import weakref
from collections.abc import AsyncIterator
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from app.agent.conversations import (
    ConversationActiveError,
    ConversationLease,
    ConversationLimitError,
    ConversationNotFoundError,
    ConversationStore,
)
from app.agent.events import format_sse_event
from app.agent.llm import LLMClient, OllamaClient
from app.agent.mcp_client import MCPClient, TwiggyMCPClient
from app.agent.orchestrator import AgentOrchestrator
from app.api.deps import get_current_user, reject_user_id_query_param
from app.core.config import Settings, get_settings
from app.db.models import User

router = APIRouter(prefix="/api/agent", tags=["agent"])
_bearer_scheme = HTTPBearer(auto_error=False)


class ExplicitConfirmationInput(BaseModel):
    """Explicit user-initiated confirmation referencing a previously previewed confirmation_ref."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confirmation_ref: str = Field(..., min_length=1, max_length=64)


class AgentChatRequest(BaseModel):
    """Request body for POST /api/agent/chat.

    Intentionally forbids client-supplied `messages`, `history`, `role`, `user_id`, or `confirmation_id`.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=64)
    explicit_confirmation: ExplicitConfirmationInput | None = None
    explicit_cancellation: ExplicitConfirmationInput | None = None


_DEFAULT_STORE: ConversationStore | None = None


def get_conversation_store(settings: Settings = Depends(get_settings)) -> ConversationStore:
    """Return process-local in-memory ConversationStore (single-worker MVP)."""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = ConversationStore(
            ttl_seconds=settings.agent_conversation_ttl_seconds,
            max_conversations=settings.agent_max_conversations,
            max_conversations_per_user=settings.agent_max_conversations_per_user,
        )
    return _DEFAULT_STORE


def get_llm_client(settings: Settings = Depends(get_settings)) -> LLMClient:
    """Construct the configured LLMClient adapter (defaults to local Ollama)."""
    provider = settings.llm_provider.strip().lower()
    if provider != "ollama":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Unsupported LLM_PROVIDER '{provider}'. Phase 5.2 supports 'ollama'.",
        )
    return OllamaClient(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout_seconds=settings.llm_timeout_seconds,
    )


def get_mcp_client(settings: Settings = Depends(get_settings)) -> MCPClient:
    """Construct the Streamable HTTP MCP client targeting the configured MCP server."""
    return TwiggyMCPClient(
        mcp_url=settings.mcp_server_url,
        timeout_seconds=settings.mcp_tool_timeout_seconds,
    )


class _ReservedStreamingResponse(StreamingResponse):
    """StreamingResponse that guarantees idempotent release of a ConversationLease.

    Cleanup runs in:
    - `stream_response()` `finally` (same task as generator iteration: closes the
      async generator cleanly and releases the lease on completion, error, disconnect,
      or cancellation, even if the generator never yielded or never began executing).
    - `__call__()` `finally` (idempotent fallback for failures before `stream_response()`).
    - A `weakref.finalize` callback (releases the lease if the response object is
      created and discarded without `__call__()` ever running).
    """

    def __init__(
        self,
        content: AsyncIterator[str],
        *,
        lease: ConversationLease,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        media_type: str | None = None,
    ) -> None:
        super().__init__(
            content,
            status_code=status_code,
            headers=headers,
            media_type=media_type,
        )
        self._lease = lease
        self._finalizer = weakref.finalize(self, lease.release)

    def release(self) -> None:
        self._lease.release()
        self._finalizer.detach()

    async def stream_response(self, send: Any) -> None:
        try:
            await super().stream_response(send)
        finally:
            try:
                if hasattr(self.body_iterator, "aclose"):
                    with anyio.CancelScope(shield=True):
                        await self.body_iterator.aclose()
            finally:
                self.release()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


@router.post("/chat")
async def chat_with_genie(
    request: Request,
    payload: AgentChatRequest,
    current_user: User = Depends(get_current_user),
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
    store: ConversationStore = Depends(get_conversation_store),
    llm_client: LLMClient = Depends(get_llm_client),
    mcp_client: MCPClient = Depends(get_mcp_client),
) -> StreamingResponse:
    """Stream Genie assistant deltas and MCP tool-call events over Server-Sent Events."""
    reject_user_id_query_param(request)
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = current_user.id
    access_token = credentials.credentials
    profile = current_user.profile
    user_profile_context: dict[str, Any] | None = (
        {
            "city": profile.city,
            "diet": profile.diet,
            "allergens": list(profile.allergens or []),
            "default_budget": profile.default_budget,
        }
        if profile is not None
        else None
    )

    try:
        conversation, lease = store.reserve_or_create(
            user_id=user_id,
            conversation_id=payload.conversation_id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ConversationLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc

    try:
        orchestrator = AgentOrchestrator(
            llm_client=llm_client,
            mcp_client=mcp_client,
            conversation_store=store,
            max_tool_rounds=settings.agent_max_tool_rounds,
            max_tool_calls_per_turn=settings.agent_max_tool_calls_per_turn,
            cancellation_confirmation_ttl_seconds=settings.agent_cancellation_confirmation_ttl_seconds,
            max_history_messages=settings.agent_max_history_messages,
            max_history_chars=settings.agent_max_history_chars,
            max_message_chars=settings.agent_max_message_chars,
            frontend_origin=settings.resolved_frontend_origin(),
        )
        explicit_ref = (
            payload.explicit_confirmation.confirmation_ref
            if payload.explicit_confirmation is not None
            else None
        )
        explicit_cancel_ref = (
            payload.explicit_cancellation.confirmation_ref
            if payload.explicit_cancellation is not None
            else None
        )

        async def _event_stream() -> AsyncIterator[str]:
            try:
                async for event in orchestrator.run_turn(
                    user_id=user_id,
                    access_token=access_token,
                    conversation=conversation,
                    user_message=payload.message,
                    explicit_confirmation_ref=explicit_ref,
                    explicit_cancellation_ref=explicit_cancel_ref,
                    reservation=lease,
                    user_profile=user_profile_context,
                ):
                    yield format_sse_event(event)
            finally:
                lease.release()

        return _ReservedStreamingResponse(
            _event_stream(),
            lease=lease,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    except BaseException:
        lease.release()
        raise


@router.get("/conversations/{conversation_id}")
def get_conversation_summary(
    conversation_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    store: ConversationStore = Depends(get_conversation_store),
) -> dict[str, Any]:
    """Return safe summary metadata for a conversation owned by the authenticated user."""
    reject_user_id_query_param(request)
    try:
        conv = store.get(user_id=current_user.id, conversation_id=conversation_id)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return conv.to_public_summary()


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    store: ConversationStore = Depends(get_conversation_store),
) -> dict[str, str]:
    """Delete a conversation owned by the authenticated user."""
    reject_user_id_query_param(request)
    try:
        store.delete(user_id=current_user.id, conversation_id=conversation_id)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ConversationActiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return {"status": "deleted", "conversation_id": conversation_id}
