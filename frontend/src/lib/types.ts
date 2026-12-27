/**
 * TypeScript contracts mirroring the FastAPI Pydantic v2 schemas.
 * Keep field names and unions aligned with backend/app/schemas/.
 */

export type DietPreference = "veg" | "jain" | "eggetarian" | "nonveg";

export type KnownAllergen =
  | "dairy"
  | "gluten"
  | "soy"
  | "peanut"
  | "tree_nut"
  | "egg"
  | "shellfish";

export type ETABasis =
  | "user_coordinates"
  | "city_centroid_fallback"
  | "prep_only_missing_location";

export type CartStatus = "ACTIVE" | "ORDERED" | "CLEARED";

export type OrderStatus =
  | "PLACED"
  | "ACCEPTED"
  | "PREPARING"
  | "OUT_FOR_DELIVERY"
  | "DELIVERED"
  | "CANCELLED";

export type OrderEventActor = "system" | "user" | "simulator";

export type AgentEventType =
  | "conversation_init"
  | "assistant_delta"
  | "tool_call_started"
  | "tool_call_completed"
  | "tool_error"
  | "order_preview"
  | "cancellation_confirmation"
  | "final_response"
  | "error"
  | "done";

export const DIET_OPTIONS: ReadonlyArray<{
  value: DietPreference;
  label: string;
  description: string;
}> = [
  {
    value: "veg",
    label: "Vegetarian",
    description: "Plant-based and dairy dishes only (no meat, fish, or egg).",
  },
  {
    value: "jain",
    label: "Jain",
    description: "Strict Jain-friendly dishes only.",
  },
  {
    value: "eggetarian",
    label: "Eggetarian",
    description: "Vegetarian and egg-based dishes (no meat or fish).",
  },
  {
    value: "nonveg",
    label: "Non-Vegetarian",
    description: "All dietary categories allowed (allergens still enforced).",
  },
];

export const ALLERGEN_OPTIONS: ReadonlyArray<{
  value: KnownAllergen;
  label: string;
}> = [
  { value: "dairy", label: "Dairy" },
  { value: "gluten", label: "Gluten" },
  { value: "soy", label: "Soy" },
  { value: "peanut", label: "Peanut" },
  { value: "tree_nut", label: "Tree Nut" },
  { value: "egg", label: "Egg" },
  { value: "shellfish", label: "Shellfish" },
];

// --- Auth & Profile (backend/app/schemas/auth.py) ---

export interface SignupRequest {
  email: string;
  password: string;
  name: string;
  address?: string;
  city?: string;
  diet?: DietPreference;
  allergens?: KnownAllergen[];
  default_budget?: number;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface ProfileUpdateRequest {
  name?: string;
  address?: string;
  city?: string;
  diet?: DietPreference;
  allergens?: KnownAllergen[];
  default_budget?: number;
  lat?: number | null;
  lng?: number | null;
}

export interface ProfileResponse {
  name: string;
  city: string;
  address: string;
  diet: DietPreference;
  allergens: KnownAllergen[];
  default_budget: number;
  lat: number | null;
  lng: number | null;
  updated_at: string;
}

export interface UserResponse {
  id: string;
  email: string;
  is_eval_user: boolean;
  created_at: string;
  profile: ProfileResponse;
}

export interface AuthTokenResponse {
  token: string;
  token_type: "bearer";
  user: UserResponse;
}

export interface LogoutResponse {
  status: string;
}

// --- Cart & Catalog (backend/app/schemas/commerce.py) ---

export interface CartItemResponse {
  id: string;
  cart_id: string;
  dish_id: string;
  quantity: number;
  created_at: string;
  updated_at: string;
}

export interface CartResponse {
  id: string;
  restaurant_id: string | null;
  status: CartStatus;
  version: number;
  items: CartItemResponse[];
  created_at: string;
  updated_at: string;
}

export interface CartPreviewItemResponse {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
}

export interface CartPreviewResponse {
  cart_id: string | null;
  cart_version: number | null;
  restaurant_id: string | null;
  items: CartPreviewItemResponse[];
  subtotal: number;
  total: number;
  eta_minutes: number | null;
  eta_basis: ETABasis | null;
  default_budget: number | null;
  exceeds_default_budget: boolean;
  requires_extra_confirmation: boolean;
  warnings: string[];
  validation_errors: string[];
}

export interface RestaurantETAInfo {
  prep_minutes: number | null;
  distance_km: number | null;
  travel_minutes: number | null;
  handoff_minutes: number | null;
  eta_minutes: number | null;
  eta_basis: ETABasis | null;
  is_estimated_location: boolean | null;
}

export interface RestaurantSummaryResponse {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  description: string;
  description_flagged: boolean;
  description_flag_reasons: string[];
  lat: number;
  lng: number;
  rating: number;
  open_hours: string;
  is_open: boolean;
  within_open_hours: boolean;
  is_available_now: boolean;
  availability_reason: string;
  price_band: number;
  avg_dish_price: number | null;
  dish_count: number;
  compatible_dish_count: number | null;
  has_veg_options: boolean;
  has_jain_options: boolean;
  eta: RestaurantETAInfo;
}

export interface RestaurantListResponse {
  items: RestaurantSummaryResponse[];
  total: number;
}

export interface MenuDishResponse {
  id: string;
  restaurant_id: string;
  name: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  allergens_known: boolean;
  price: number;
  prep_minutes: number;
  rating: number;
  diet_compatible: boolean | null;
  allergen_safe: boolean | null;
  is_compatible: boolean | null;
  safety_reasons: string[];
  safety_warnings: string[];
}

export interface MenuResponse {
  restaurant: RestaurantSummaryResponse;
  items: MenuDishResponse[];
  total: number;
}

// --- Orders (backend/app/schemas/orders.py) ---

export interface OrderPreviewItemResponse {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
}

export interface OrderPreviewResponse {
  cart_id: string | null;
  cart_version: number | null;
  restaurant_id: string | null;
  items: OrderPreviewItemResponse[];
  subtotal: number;
  total: number;
  delivery_address: string;
  delivery_city: string;
  eta_minutes: number | null;
  eta_basis: ETABasis | null;
  default_budget: number | null;
  exceeds_default_budget: boolean;
  requires_extra_confirmation: boolean;
  confirmation_id: string | null;
  confirmation_ref: string | null;
  expires_at: string | null;
  approval_url: string | null;
  warnings: string[];
  validation_errors: string[];
}

export interface OrderConfirmationViewResponse {
  confirmation_ref: string;
  cart_id: string;
  cart_version: number;
  restaurant_id: string;
  items: OrderPreviewItemResponse[];
  subtotal: number;
  total: number;
  delivery_address: string;
  delivery_city: string;
  eta_minutes: number | null;
  eta_basis: string | null;
  requires_extra_confirmation: boolean;
  high_value_approved_at: string | null;
  expires_at: string;
  warnings: string[];
}

export interface OrderHighValueApprovalResponse {
  confirmation_ref: string;
  high_value_approved_at: string;
  expires_at: string;
}

export interface OrderItemResponse {
  id: string;
  order_id: string;
  dish_id: string;
  dish_name_snapshot: string;
  unit_price_snapshot: number;
  quantity: number;
  line_total: number;
  created_at: string;
}

export interface OrderStatusEventResponse {
  id: string;
  order_id: string;
  previous_status: OrderStatus | null;
  new_status: OrderStatus;
  actor: OrderEventActor;
  note: string | null;
  created_at: string;
}

export interface OrderResponse {
  id: string;
  restaurant_id: string;
  source_cart_id: string | null;
  status: OrderStatus;
  subtotal: number;
  total: number;
  eta_minutes: number | null;
  eta_basis: string | null;
  delivery_address_snapshot: string;
  delivery_city_snapshot: string;
  cancelled_at: string | null;
  cancellation_reason: string | null;
  items: OrderItemResponse[];
  status_events: OrderStatusEventResponse[];
  created_at: string;
  updated_at: string;
}

export interface OrderCancelRequest {
  reason?: string | null;
}

export interface OrderListResponse {
  items: OrderResponse[];
  total: number;
}

// --- Agent (Phase 5.3B chat, SSE events, tool trace) ---

export interface AgentPendingConfirmationSummary {
  confirmation_ref: string;
  restaurant_id: string;
  total: number;
  requires_extra_confirmation: boolean;
  expires_at: string | null;
}

export interface AgentPendingCancellationSummary {
  confirmation_ref: string;
  order_id: string;
  order_status: string;
  order_total: number;
  restaurant_id: string;
  expires_at: string;
}

export interface AgentConversationMetadata {
  conversation_id: string;
  turn_count: number;
  message_count: number;
  created_at: string;
  updated_at: string;
  pending_confirmation: AgentPendingConfirmationSummary | null;
  pending_cancellation?: AgentPendingCancellationSummary | null;
}

export interface AgentChatRequest {
  message: string;
  conversation_id?: string | null;
  explicit_confirmation?: { confirmation_ref: string } | null;
  explicit_cancellation?: { confirmation_ref: string } | null;
}

export type ToolErrorOutcome =
  | "rejected_before_execution"
  | "executed_error"
  | "outcome_unknown"
  | "not_started";

export type AgentErrorCode =
  | "mcp_auth_error"
  | "mcp_timeout"
  | "mcp_error"
  | "llm_timeout"
  | "llm_error"
  | "internal_error";

export interface ConversationInitEventData {
  conversation_id: string;
  turn_index: number;
}

export interface AssistantDeltaEventData {
  content: string;
}

export interface ToolCallStartedEventData {
  tool_call_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
}

export interface ToolCallCompletedEventData {
  tool_call_id: string;
  tool_name: string;
  result: unknown;
}

export interface ToolErrorEventData {
  tool_call_id?: string;
  tool_name: string;
  message: string;
  outcome?: ToolErrorOutcome;
  error_code?: string;
}

export interface CancellationConfirmationEventData {
  confirmation_ref: string;
  order_id: string;
  restaurant_id: string;
  order_status: string;
  order_total: number;
  reason?: string | null;
  expires_at: string;
}

export type OrderPreviewEventData = OrderPreviewResponse;

export interface FinalResponseEventData {
  conversation_id: string;
  turn_index: number;
  content: string;
  tool_calls_count: number;
}

export interface AgentErrorEventData {
  code?: AgentErrorCode;
  message: string;
}

export interface DoneEventData {
  status: "ok" | "error";
}

export type AgentSSEEvent =
  | { event: "conversation_init"; data: ConversationInitEventData }
  | { event: "assistant_delta"; data: AssistantDeltaEventData }
  | { event: "tool_call_started"; data: ToolCallStartedEventData }
  | { event: "tool_call_completed"; data: ToolCallCompletedEventData }
  | { event: "tool_error"; data: ToolErrorEventData }
  | { event: "order_preview"; data: OrderPreviewEventData }
  | { event: "cancellation_confirmation"; data: CancellationConfirmationEventData }
  | { event: "final_response"; data: FinalResponseEventData }
  | { event: "error"; data: AgentErrorEventData }
  | { event: "done"; data: DoneEventData };

export type ToolTraceStatus =
  | "running"
  | "completed"
  | "rejected_before_execution"
  | "executed_error"
  | "outcome_unknown";

export interface ToolTraceEntry {
  key: string;
  tool_call_id: string | null;
  tool_name: string;
  turn_index: number;
  status: ToolTraceStatus;
  outcome: ToolErrorOutcome | null;
  arguments: Record<string, unknown>;
  result: unknown | null;
  summary: string | null;
  error_message: string | null;
  started_at: string;
  updated_at: string;
}

export type StreamStatus = "idle" | "streaming" | "cancelling";

/** Memory-only display preview snapshot (never persisted to web storage). */
export interface ActiveOrderPreview {
  cart_id: string | null;
  cart_version: number | null;
  restaurant_id: string | null;
  items: OrderPreviewItemResponse[];
  subtotal: number;
  total: number;
  delivery_address: string;
  delivery_city: string;
  eta_minutes: number | null;
  eta_basis: ETABasis | null;
  default_budget: number | null;
  exceeds_default_budget: boolean;
  requires_extra_confirmation: boolean;
  confirmation_ref: string | null;
  expires_at: string | null;
  approval_url?: string;
  warnings: string[];
  validation_errors: string[];
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  turn_index: number | null;
  created_at: string;
  is_streaming?: boolean;
  is_incomplete?: boolean;
  error_message?: string | null;
  order_preview?: ActiveOrderPreview | null;
  cancellation_confirmation?: CancellationConfirmationEventData | null;
}
