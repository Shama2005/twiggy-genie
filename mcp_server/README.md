# MCP Server — Twiggy Remote MCP Server (Planned: Phase 3)

This directory will host the **official Python MCP SDK** server using **Streamable HTTP** transport at `/mcp`.

Planned responsibilities (Phase 3):
- Require valid `Authorization: Bearer <token>` on every request.
- Resolve the authenticated user and isolate all operations per user.
- Expose the 8 required MCP tools with typed input/output schemas:
  1. `search_restaurants`
  2. `get_menu`
  3. `add_to_cart`
  4. `view_cart`
  5. `preview_order`
  6. `place_order`
  7. `track_order`
  8. `cancel_order`
- Delegate **all** business logic, safety checks, and persistence to the shared Twiggy Commerce API / service layer in `backend/` (no duplicated ordering logic).

No MCP server implementation or SDK dependency is added in Phase 1.
