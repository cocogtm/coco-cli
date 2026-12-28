// -- Client → Server --

export const CUSTOM_CHOICE_ID = '__custom__';
export const CUSTOM_STRATEGY_OPTION_ID = '__custom__';
/** COC-2450: a first-strategy pick with this option id means "Skip for now". */
export const SKIP_STRATEGY_OPTION_ID = '__skip__';

export type StrategyActivationMode = 'run_now' | 'monitor' | 'not_now';

export interface ChatMessage {
  type: 'chat';
  message: string;
  retryTurnId?: string;
  conversationId?: string;
  startNew?: boolean;
  strategyId?: string;
  model?: string;
  autonomyMode?: 'safe' | 'ask' | 'autonomous';
  /** `autonomyMode` is a remembered pick: apply it only if it is not looser than the account default. */
  autonomyTightenOnly?: boolean;
  attachments?: FileAttachment[];
}

export interface ApprovalResponseMessage {
  type: 'approval_response';
  taskId: string;
  approved: boolean;
  responseText?: string;
  cancelAfterResponse?: boolean;
  activationMode?: StrategyActivationMode;
}

export type MetaReviewResolution = 'approve' | 'confirm' | 'apply' | 'reject';
export type BeliefReviewResolution = 'approve' | 'confirm' | 'apply' | 'reject';

export interface MetaReviewResponseMessage {
  type: 'meta_review_response';
  cardId: string;
  resolution: MetaReviewResolution;
  editedValue?: Record<string, unknown>;
}

export interface BeliefReviewResponseMessage {
  type: 'belief_review_response';
  cardId: string;
  resolution: BeliefReviewResolution;
  editedValue?: Record<string, unknown>;
}

export interface CancelMessage {
  type: 'cancel';
  reason?: 'user_stop' | 'approval_rejected' | 'turn_timeout';
}

export interface ResumeMessage {
  type: 'resume';
  session_token: string;
  last_seq: number;
  /** Mirrors SessionReadyMessage.newChat for expired-resume recovery. */
  newChat?: boolean;
}

export interface SessionReadyMessage {
  type: 'session_ready';
  prewarm?: boolean;
  /** The user has left the onboarding chat via New chat: the backend leaves
   *  out the onboarding-only first-strategy picker (COC-1887). */
  newChat?: boolean;
}

/** User's answer to an inline `choice_card` (motion / pain / etc.).
 *  The cardId round-trips what the server sent so the backend tool that
 *  emitted the card knows which question was answered. */
export interface ChoiceResponseMessage {
  type: 'choice_response';
  cardId: string;
  questionId: string;
  choiceId: string;
  detailText?: string;
  customAnswer?: string;
}

/** User's answer to an inline `text_question` card. */
export interface TextResponseMessage {
  type: 'text_response';
  cardId: string;
  questionId: string;
  answer: string;
}

/** User's answer to an inline `multi_select_card`. */
export interface MultiSelectResponseMessage {
  type: 'multi_select_response';
  cardId: string;
  questionId: string;
  selectedIds: string[];
  primaryId?: string;
}

export type CompositeResponseValue = string | number | boolean | null;
export type CompositeResponseValues = Record<string, CompositeResponseValue>;

/** User's answer to an inline `composite_card`. */
export interface CompositeResponseMessage {
  type: 'composite_response';
  cardId: string;
  questionId: string;
  values: CompositeResponseValues;
}

/** User's edited profile from an inline `scrape_confirm` card. */
export interface ScrapeReviewMessage {
  type: 'scrape_review';
  cardId: string;
  profile: ScrapeConfirmMessage['profile'];
}

/** User's pick on an inline `strategy_options` card. `save=true` means
 *  the user wants the strategy saved for recurring use; false means run
 *  it once. */
export interface StrategyPickMessage {
  type: 'strategy_pick';
  cardId: string;
  optionId: string;
  save?: boolean;
  customAnswer?: string;
}

/** COC-2450: ask the backend to show the first-strategy card again. */
export interface StrategyOptionsRequestMessage {
  type: 'strategy_options_request';
}

export type ClientMessage =
  | ChatMessage
  | ApprovalResponseMessage
  | MetaReviewResponseMessage
  | BeliefReviewResponseMessage
  | CancelMessage
  | ResumeMessage
  | SessionReadyMessage
  | ChoiceResponseMessage
  | TextResponseMessage
  | MultiSelectResponseMessage
  | CompositeResponseMessage
  | ScrapeReviewMessage
  | StrategyPickMessage
  | StrategyOptionsRequestMessage;

// -- Server → Client --

export interface SessionMessage {
  type: 'session';
  token: string;
}

export interface ContainerSessionMessage {
  type: 'container_session';
  session_id: string;
  seq?: number;
}

export interface TokenMessage {
  type: 'token';
  content: string;
  seq?: number;
}

export interface ToolStartMessage {
  type: 'tool_start';
  toolCallId?: string;
  toolName: string;
  description: string;
  seq?: number;
}

export interface ToolProgressMessage {
  type: 'tool_progress';
  toolCallId?: string;
  toolName: string;
  line: string;
  seq?: number;
}

export interface ToolResultMessage {
  type: 'tool_result';
  toolCallId?: string;
  toolName: string;
  result: string;
  seq?: number;
}

export interface AutonomousActionPayload {
  summary: string;
  assumption?: string;
  actionClass: string;
  toolName: string;
  outcome: 'ok' | 'error';
  reversible: boolean;
  undoRef?: Record<string, unknown> | null;
  reflection?: string;
  suppressed?: boolean;
}

export function getAutonomousActionDisclosureTitle(
  action: Pick<AutonomousActionPayload, 'actionClass' | 'outcome' | 'suppressed'>,
): string {
  if (action.suppressed === true || action.actionClass === 'reflection_abort') {
    return 'Coco decided not to send';
  }
  return action.outcome === 'error'
    ? 'Coco tried an autonomous action'
    : 'Coco ran an autonomous action';
}

/** Normalize punctuation immediately before an appended reflection check. */
export function normalizeAutonomousActionContent(value: string): string {
  return value.replace(/[.!?]+\s*(·\s*check:)/u, ' $1');
}

export interface AutonomousActionMessage {
  type: 'autonomous_action';
  content: string;
  autonomousAction: AutonomousActionPayload;
  seq?: number;
}

export type RunGrantStatus =
  | 'proposed'
  | 'active'
  | 'exhausted'
  | 'expired'
  | 'stopped'
  | 'denied'
  | 'superseded';

export interface RunGrantAction {
  provider: string;
  tool: string;
  bindArgs: Record<string, unknown>;
  itemArg: string | null;
  spendsCredits: boolean;
  creditsPerItem: string | number | null;
}

/** HTTP shape of a run grant (backend-py services/run_grants.py to_public). Credits are strings. */
export interface RunGrant {
  id: string;
  conversationId: string;
  actions: RunGrantAction[];
  maxCalls: number | null;
  maxItems: number | null;
  maxCredits: string | null;
  usedCalls: number;
  usedItems: number;
  usedCredits: string | null;
  reservedCalls: number;
  reservedItems: number;
  reservedCredits: string | null;
  summary: string;
  sample: unknown[];
  planDigest: string;
  durationSeconds: number;
  status: RunGrantStatus;
  createdAt: string | null;
  approvedAt: string | null;
  expiresAt: string | null;
  endedAt: string | null;
}

const RUN_GRANT_STATUSES = new Set<string>(['proposed', 'active', 'exhausted', 'expired', 'stopped', 'denied', 'superseded']);

function isNullableCount(value: unknown): value is number | null {
  return value === null || (typeof value === 'number' && Number.isFinite(value));
}

function isNullableCredits(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function isRunGrantAction(value: unknown): value is RunGrantAction {
  return isRecord(value) && isNonEmptyString(value.provider) && isNonEmptyString(value.tool);
}

/** Strict enough to render and approve from: drops grants the card cannot show safely. */
export function isRunGrant(value: unknown): value is RunGrant {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.planDigest) &&
    isString(value.summary) &&
    typeof value.status === 'string' &&
    RUN_GRANT_STATUSES.has(value.status) &&
    Array.isArray(value.actions) &&
    value.actions.every(isRunGrantAction) &&
    Array.isArray(value.sample) &&
    isNullableCount(value.maxCalls) &&
    isNullableCount(value.maxItems) &&
    isNullableCredits(value.maxCredits) &&
    typeof value.usedCalls === 'number' &&
    typeof value.usedItems === 'number' &&
    isNullableCredits(value.usedCredits) &&
    typeof value.durationSeconds === 'number'
  );
}

/** COC-1983 signal frame: the client re-reads GET /api/run-grants. */
export interface RunApprovalNeededMessage {
  type: 'run_approval_needed';
  taskId?: string;
  conversationId?: string;
  grantId?: string;
  grant?: RunGrant;
  seq?: number;
}

export interface ApprovalNeededMessage {
  type: 'approval_needed';
  taskId: string;
  toolName: string;
  description: string;
  // on_clarify (ask_user, call_api) sends `toolArgs.choices`.
  // request_tool_approval (hubspot_create_note and other typed write tools)
  // sends `payload` instead. Both are optional here.
  toolArgs?: { choices?: string[] };
  payload?: Record<string, unknown>;
  estimatedCredits?: number;
  // Pre-Send Reflection (COC-861): optional self-critique surfaced on the
  // approval card. Omitted on no-reflection cards (backward compatible).
  reflection?: string;
  // COC-1933: members of one multi-action model step share a batchId and
  // render as ONE card, approvable after `approval_batch_ready`.
  batchId?: string;
  toolCallId?: string;
  // "after_failure": the same tool + args was approved earlier this turn and
  // failed. Any other value is ignored by the UI.
  repeat?: string;
  seq?: number;
}

/** COC-1933: every member of `batchId` has been sent; `taskIds` is step order. */
export interface ApprovalBatchReadyMessage {
  type: 'approval_batch_ready';
  batchId: string;
  taskIds: string[];
  seq?: number;
}

/** COC-1933: the server could not apply the user's response for this card. */
export interface ApprovalExpiredMessage {
  type: 'approval_expired';
  taskId: string;
  reason?: string;
  seq?: number;
}

export type MetaReviewValue = Record<string, unknown> | string | number | boolean | null;

export interface MetaReviewProposalPayload {
  id: string;
  auditId?: string | null;
  proposalType?: string | null;
  scope?: string | null;
  strategyType?: string | null;
  knobKey: string;
  currentValue?: MetaReviewValue;
  proposedValue?: MetaReviewValue;
  rationale?: string | null;
  expectedEffect?: Record<string, unknown> | null;
  proposedBy?: string | null;
  metadata?: Record<string, unknown>;
  createdAt?: string | null;
  updatedAt?: string | null;
  kind?: string | null;
  title?: string | null;
  evidenceSummary?: string | string[] | null;
  choices?: string[];
}

export interface MetaReviewMessage {
  type: 'meta_review';
  cardId: string;
  proposalId: string;
  proposal: MetaReviewProposalPayload;
  seq?: number;
}

export type BeliefReviewValue = Record<string, unknown> | string | number | boolean | null;

export interface BeliefReviewProposalPayload {
  id: string;
  proposalType?: string | null;
  beliefKey: string;
  beliefId?: string | null;
  strategyId?: string | null;
  statement: string;
  currentValue?: BeliefReviewValue;
  proposedValue?: BeliefReviewValue;
  pendingEvidence?: Record<string, unknown>[];
  context?: Record<string, unknown>;
  rationale?: string | null;
  proposedBy?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface BeliefReviewMessage {
  type: 'belief_review';
  cardId: string;
  proposalId: string;
  proposal: BeliefReviewProposalPayload;
  seq?: number;
}

export interface CreditEstimateMessage {
  type: 'credit_estimate';
  estimatedCredits: number;
  description: string;
  seq?: number;
}

export interface CompleteMessage {
  type: 'complete';
  conversationId: string;
  message: string;
  // Per-turn LLM cost, forwarded from coco-hermes. Used to keep the header
  // BudgetPill accurate for turns that stay under the warn threshold — in
  // that case no budget_warning fires and the pill would otherwise freeze
  // at the configured cap until the first warning.
  usage?: {
    cost_usd?: number | null;
  };
  seq?: number;
}

export interface ErrorMessage {
  type: 'error';
  message: string;
  turnId?: string;
  code?: string;
  retryable?: boolean;
  resumable?: boolean;
  neededCredits?: number;
  needed_credits?: number;
  balance?: number;
  resumeAtBalance?: number;
  tokensStreamed?: boolean;
  toolExecutionStarted?: boolean;
  approvalRequested?: boolean;
  externalSideEffectStarted?: boolean;
  /** BYOK errors: where the user can fix the connection (relative path). */
  settingsPath?: string;
  /** BYOK errors: absolute instant when the vendor limit resets. */
  resetsAt?: string;
  upgrade?: {
    available?: boolean;
    blockedFeature?: string;
    currentTier?: string;
    upgradeUrl?: string;
  };
  seq?: number;
}

export interface EntitlementProgressPayload {
  creditsSpent30d: number;
  creditThreshold?: number | null;
  trialExpiresAt?: string | null;
  spendPromoExpiresAt?: string | null;
}

export interface EntitlementUpgradePayload {
  available: boolean;
  reason?: string;
  progress?: EntitlementProgressPayload;
}

export interface EntitlementDeniedMessage {
  type: 'entitlement_denied';
  feature: string;
  currentTier: string;
  requiredTier: string;
  upgrade: EntitlementUpgradePayload;
  seq?: number;
}

export interface CancelledMessage {
  type: 'cancelled';
  message: string;
  reason?: string;
  seq?: number;
}

/** A pre-finalized assistant bubble emitted out-of-band by the backend
 *  (e.g. while the user's Hermes container is cold-starting). Renders
 *  identically to a normal Coco message but is not part of the streaming
 *  token flow — subsequent agent tokens land in a fresh bubble below it. */
export interface AssistantStatusMessage {
  type: 'assistant_status';
  content: string;
  /** e.g. 'byok_fallback' when a BYOK turn continued on Coco credits. */
  code?: string;
  /** Absolute instant when the vendor limit resets. */
  resetsAt?: string;
  seq?: number;
}

export interface OnboardingProgressMessage {
  type: 'onboarding_progress';
  phase: number;
  questionsAnswered: number;
  totalQuestions: number;
  percentComplete: number;
  seq?: number;
}

export interface OnboardingCompleteMessage {
  type: 'onboarding_complete';
  tier: string;
  creditBalance: number;
  unlockedFeatures: string[];
  seq?: number;
}

export interface BalanceUpdateMessage {
  type: 'balance_update';
  balance: number;
  seq?: number;
}

/** COC-2417: the model the server admitted this turn on (the pick or the chat's saved model). */
export interface ChatModelMessage {
  type: 'chat_model';
  model: string;
  conversationId?: string;
  seq?: number;
}

export type BudgetTier = 'warn' | 'hard_stop' | 'session_cap';

export interface BudgetWarningMessage {
  type: 'budget_warning';
  tier: BudgetTier;
  balance: number;
  message: string;
  sessionCostUsd?: number;
  capUsd?: number;
  seq?: number;
}

export type FileKind = 'upload' | 'artifact';

export interface FileAttachment {
  fileId: string;
  displayName: string;
  mimeType: string;
  sizeBytes: number;
  kind: FileKind;
}

export interface ArtifactMetadata extends FileAttachment {
  kind: 'artifact';
}

export interface ArtifactReadyMessage {
  type: 'artifact_ready';
  file: ArtifactMetadata;
  seq?: number;
}

// -- Inline onboarding chat cards --
//
// These frames embed an interactive card (editable review, pick-one
// question, or strategy options) as an assistant message. The user's
// answer is sent back via the matching *_response frame, carrying the
// originating cardId so the backend tool that emitted the card can correlate.

/** Editable 7-field scrape review — shown once in the percolating phase. */
export interface ScrapeConfirmMessage {
  type: 'scrape_confirm';
  cardId: string;
  profile: {
    company: string;
    oneLiner: string;
    stage: string;
    hq: string;
    size: string;
    icpGuess: string;
    signals: string[];
  };
  seq?: number;
}

/** Multiple-choice follow-up question (motion, pain, etc.). */
export interface ChoiceCardMessage {
  type: 'choice_card';
  cardId: string;
  question: {
    id: string;
    ask: string;
    choices: ReadonlyArray<{ id: string; label: string; sub?: string }>;
    responseShape?: {
      kind?: string;
      metadata?: {
        detailPrompt?: string;
        optional_detail_for?: ReadonlyArray<string>;
        detail_required_for?: ReadonlyArray<string>;
        activeTaxonomy?: boolean;
        allowCustomAnswer?: boolean;
        allowDetailText?: boolean;
        optionOnly?: boolean;
        visibleChoiceIds?: ReadonlyArray<string>;
      };
    };
  };
  seq?: number;
}

/** Open-text follow-up question. */
export interface TextQuestionMessage {
  type: 'text_question';
  cardId: string;
  question: {
    id: string;
    ask: string;
    placeholder?: string;
    multiline?: boolean;
  };
  seq?: number;
}

export interface OnboardingChoiceOption {
  id: string;
  label: string;
  sub?: string;
}

/** Multi-select follow-up question, optionally asking for the primary pick. */
export interface MultiSelectCardMessage {
  type: 'multi_select_card';
  cardId: string;
  question: {
    id: string;
    ask: string;
    choices: ReadonlyArray<OnboardingChoiceOption>;
    minSelections?: number;
    maxSelections?: number;
    primaryPrompt?: string;
    primaryRequired?: boolean;
  };
  seq?: number;
}

export type CompositeFieldType = 'text' | 'binary' | 'number';

export interface CompositeFieldOption {
  id: string;
  label: string;
  sub?: string;
}

export interface CompositeField {
  id: string;
  label: string;
  type: CompositeFieldType;
  required?: boolean;
  placeholder?: string;
  helpText?: string;
  multiline?: boolean;
  min?: number;
  max?: number;
  step?: number;
  options?: ReadonlyArray<CompositeFieldOption>;
}

/** Backend-owned question with several related inputs in one card. */
export interface CompositeCardMessage {
  type: 'composite_card';
  cardId: string;
  question: {
    id: string;
    ask: string;
    fields: ReadonlyArray<CompositeField>;
    submitLabel?: string;
  };
  seq?: number;
}

/** 2–3 proposed strategies the user picks from. */
export interface StrategyOptionsMessage {
  type: 'strategy_options';
  cardId: string;
  prompt: string;
  options: ReadonlyArray<{
    id: string;
    name: string;
    tagline: string;
    description: string;
    shape: ReadonlyArray<{ label: string; value: string }>;
    tradeoff?: string;
    recommended?: boolean;
    whyRecommended?: string;
  }>;
  seq?: number;
}

/** Post-pick "want to save this strategy for weekly runs?" prompt. */
export interface SaveStrategyMessage {
  type: 'save_strategy';
  cardId: string;
  strategyTitle: string;
  seq?: number;
}

/** Terminal state for the strategy-pick flow — card above morphs into a
 *  confirmation with the saved strategy's name. */
export interface StrategySavedMessage {
  type: 'strategy_saved';
  cardId: string;
  strategyTitle: string;
  seq?: number;
}

// ─── Phase 7: Strategy draft (agent-emitted, approval-gated) ────────────────
// Mirrors backend `StrategyDraft` Pydantic model in
// `backend-py/src/coco/models/strategy_draft.py`. Canonical field doc:
// `coco-hermes/hermes_home/skills/_lib/strategy_schema.md`.
export type StrategyType =
  | 'deal_monitoring'
  | 'outbound'
  | 'enrichment'
  | 'research'
  | 'crm_ops'
  | 'lifecycle'
  | 'reporting'
  | 'custom';

export type IntegrationCertaintyLevel =
  | 'confirmed_connected'
  | 'connected_limited_scope'
  | 'supported_not_connected'
  | 'mentioned_by_user'
  | 'identified_in_stack'
  | 'inferred'
  | 'unavailable';

export type IntegrationPriorityLevel =
  | '1_existing_stack'
  | '2_coco_credit_enabled'
  | '3a_supported_coco_integration'
  | '3b_user_owned_unsupported'
  | '4_net_new_unsupported';

export interface IntegrationRequirementPayload {
  name: string;
  needed_for: string;
  certainty: IntegrationCertaintyLevel;
  required_scopes: string[];
}

export interface AlternativePathPayload {
  level: IntegrationPriorityLevel;
  tool: string;
  reason_not_selected: string;
}

export interface IntegrationPriorityPathPayload {
  selected_level: IntegrationPriorityLevel;
  reason: string;
  alternatives_considered: AlternativePathPayload[];
}

export interface ApprovalGatePayload {
  before_step: string;
  reason: string;
}

export type ApprovalRiskClass = 'safe' | 'low' | 'medium' | 'high' | 'critical' | string;
export type ApprovalTier = 'none' | 'notify' | 'approval_required' | 'high_risk' | string;
export type ApprovalEngineState =
  | 'staged_only'
  | 'queues_on_approval'
  | 'runs_on_approval'
  | 'headless_enabled'
  | string;

export interface StrategyEnvelopeIdentityPayload {
  label?: string | null;
  redacted?: string | null;
  redacted_email?: string | null;
  masked_account_id?: string | null;
  account_id?: string | null;
  workspace?: string | null;
  portal_id?: string | null;
}

export interface StrategyEnvelopeBindingPayload {
  provider?: string | null;
  integration?: string | null;
  tool?: string | null;
  account?: StrategyEnvelopeIdentityPayload | null;
  identity?: StrategyEnvelopeIdentityPayload | null;
}

export interface StrategyEnvelopeActionPayload {
  step_id?: string | null;
  step_name?: string | null;
  action_type: string;
  label?: string | null;
  description?: string | null;
  risk_class?: ApprovalRiskClass | null;
  approval_tier?: ApprovalTier | null;
  requires_approval?: boolean | null;
  gated?: boolean | null;
  provider?: string | null;
  integration?: string | null;
  tool?: string | null;
  account?: StrategyEnvelopeIdentityPayload | null;
  identity?: StrategyEnvelopeIdentityPayload | null;
}

export interface StrategyApprovalEnvelopePayload {
  risk_class?: ApprovalRiskClass | null;
  approval_tier?: ApprovalTier | null;
  engine_state?: ApprovalEngineState | null;
  targeting?: TargetingConfigPayload | string | null;
  budget?: BudgetConfigPayload | string | null;
  bindings?: StrategyEnvelopeBindingPayload[] | null;
  planned_actions?: StrategyEnvelopeActionPayload[] | null;
  gated_actions?: StrategyEnvelopeActionPayload[] | null;
  high_risk_actions?: StrategyEnvelopeActionPayload[] | null;
}

/** estimated_cost may carry numbers, the literal string "TBD" until the
 *  agent has data, or be omitted entirely. The card hides the section
 *  when this object is absent. */
export interface EstimatedCostPayload {
  credits: number | string;
  external_cost: number | string;
  confidence: string;
}

export interface StepErrorHandlingPayload {
  on_failure?: 'notify_user' | 'skip' | 'abort' | 'retry' | null;
  retry_attempts?: number | null;
  retry_delay?: string | null;
}

export interface ConditionalBranchPayload {
  when: string;
  description?: string | null;
  goto_step_id?: string | null;
  action_type?: string | null;
  params?: Record<string, unknown> | null;
}

export interface LoopConfigPayload {
  kind: 'repeat_until' | 'for_each';
  until?: string | null;
  over?: string | null;
  max_iterations?: number | null;
  iteration_delay?: string | null;
}

export interface ParallelActionPayload {
  action_type: string;
  tool?: string | null;
  params?: Record<string, unknown> | null;
}

export interface StrategyStepPayload {
  step_id: string;
  name: string;
  description?: string | null;
  action_type: string;
  tool?: string | null;
  integration_path?: IntegrationPriorityLevel | null;
  inputs?: Record<string, unknown> | null;
  outputs?: string[] | null;
  success_criteria?: string | null;
  error_handling?: StepErrorHandlingPayload | null;
  requires_approval?: boolean | null;
  conditional?: ConditionalBranchPayload[] | null;
  loop?: LoopConfigPayload | null;
  parallel?: ParallelActionPayload[] | null;
}

export type StrategyExecutionStepPayload = string | StrategyStepPayload;

export interface ExclusionConfigPayload {
  unsubscribed?: boolean | null;
  bounced?: boolean | null;
  contacted_within_days?: number | null;
  existing_customers?: boolean | null;
  competitor_domains?: string[] | null;
  custom_do_not_contact?: string[] | null;
}

export interface BatchConfigPayload {
  batch_size?: number | null;
  max_per_day?: number | null;
  max_per_week?: number | null;
}

export interface TargetingConfigPayload {
  mode?: 'dynamic' | 'static' | null;
  object_type?: string | null;
  filters?: Record<string, unknown> | null;
  static_list?: string[] | null;
  exclusions?: ExclusionConfigPayload | null;
  batch?: BatchConfigPayload | null;
}

export interface BudgetConfigPayload {
  total_monthly_credits?: number | null;
  per_execution_credits?: number | null;
  alert_threshold?: number | null;
  external_spend_cap?: string | null;
}

export interface SuccessMetricPayload {
  name: string;
  role?: 'primary' | 'secondary' | null;
  target?: string | null;
  comparator?: '>=' | '<=' | '==' | null;
}

export type StrategySuccessMetricPayload = string | SuccessMetricPayload;

export interface StrategyTriggerPayload {
  type: 'scheduled' | 'event' | 'manual' | 'continuous';
  schedule_expr?: string | null;
  timezone?: string | null;
  event_source?: string | null;
  event_filters?: Record<string, unknown> | null;
}

export interface StrategyDraftPayload {
  strategy_id?: string | null;
  title: string;
  type: StrategyType;
  objective: string;
  user_goal: string;
  target_segment: string;
  buyer_or_persona: string;
  current_context: string[];
  missing_context: string[];
  assumptions: string[];
  required_integrations: IntegrationRequirementPayload[];
  integration_priority_path: IntegrationPriorityPathPayload;
  execution_steps: StrategyExecutionStepPayload[];
  approval_gates: ApprovalGatePayload[];
  expected_outputs: string[];
  success_metrics: StrategySuccessMetricPayload[];
  estimated_cost?: EstimatedCostPayload | null;
  risks: string[];
  fallback_path: string;
  monitoring_cadence?: string | null;
  targeting?: TargetingConfigPayload | null;
  budget?: BudgetConfigPayload | null;
  triggers?: StrategyTriggerPayload[] | null;
  approval_envelope?: StrategyApprovalEnvelopePayload | null;
  execution_envelope?: StrategyApprovalEnvelopePayload | null;
}

/** Agent-emitted strategy draft awaiting user approval. The card renders
 *  inline; the user responds via the existing `approval_response` frame
 *  with the opaque `taskId`, while `strategyId` remains the durable card
 *  identity. A higher `version` for the same `strategyId` replaces an
 *  earlier card (after `strategy_update`). */
export interface StrategyDraftMessage {
  type: 'strategy_draft';
  taskId: string;
  strategyId: string;
  version: number;
  draft: StrategyDraftPayload;
  seq?: number;
}

export type ServerMessage =
  | SessionMessage
  | ContainerSessionMessage
  | TokenMessage
  | ToolStartMessage
  | ToolProgressMessage
  | ToolResultMessage
  | AutonomousActionMessage
  | ApprovalNeededMessage
  | RunApprovalNeededMessage
  | ApprovalBatchReadyMessage
  | ApprovalExpiredMessage
  | MetaReviewMessage
  | BeliefReviewMessage
  | CreditEstimateMessage
  | CompleteMessage
  | ErrorMessage
  | EntitlementDeniedMessage
  | CancelledMessage
  | AssistantStatusMessage
  | OnboardingProgressMessage
  | OnboardingCompleteMessage
  | BalanceUpdateMessage
  | ChatModelMessage
  | BudgetWarningMessage
  | ArtifactReadyMessage
  | ScrapeConfirmMessage
  | ChoiceCardMessage
  | TextQuestionMessage
  | MultiSelectCardMessage
  | CompositeCardMessage
  | StrategyOptionsMessage
  | SaveStrategyMessage
  | StrategySavedMessage
  | StrategyDraftMessage;

const SERVER_MESSAGE_TYPES = new Set([
  'session',
  'container_session',
  'token',
  'tool_start',
  'tool_progress',
  'tool_result',
  'autonomous_action',
  'approval_needed',
  'run_approval_needed',
  'approval_batch_ready',
  'approval_expired',
  'meta_review',
  'belief_review',
  'credit_estimate',
  'complete',
  'error',
  'entitlement_denied',
  'cancelled',
  'assistant_status',
  'onboarding_progress',
  'onboarding_complete',
  'balance_update',
  'chat_model',
  'budget_warning',
  'artifact_ready',
  'scrape_confirm',
  'choice_card',
  'text_question',
  'multi_select_card',
  'composite_card',
  'strategy_options',
  'save_strategy',
  'strategy_saved',
  'strategy_draft',
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const NULLABLE_TOOL_TEXT_FIELD: Record<string, string> = {
  tool_start: 'description',
  tool_progress: 'line',
  tool_result: 'result',
};

export function normalizeServerMessagePayload(value: unknown): unknown {
  if (isRecord(value) && typeof value.type === 'string') {
    const field = NULLABLE_TOOL_TEXT_FIELD[value.type];
    if (field) {
      // Older harness images send null when a tool has no preview text.
      return value[field] == null ? { ...value, [field]: '' } : value;
    }
  }
  if (!isRecord(value) || value.type !== 'text_question') return value;

  const question = value.question;
  if (!isRecord(question) || question.placeholder !== null) return value;

  const normalizedQuestion = { ...question };
  delete normalizedQuestion.placeholder;

  return {
    ...value,
    question: normalizedQuestion,
  };
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function isUuidString(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value)
  );
}

function isString(value: unknown): value is string {
  return typeof value === 'string';
}

function isBoolean(value: unknown): value is boolean {
  return typeof value === 'boolean';
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(isString);
}

function isOptionalString(value: unknown): value is string | undefined {
  return value === undefined || isString(value);
}

function isOptionalNullableString(value: unknown): value is string | null | undefined {
  return value === undefined || value === null || isString(value);
}

function isOptionalBoolean(value: unknown): value is boolean | undefined {
  return value === undefined || isBoolean(value);
}

function isOptionalNullableBoolean(value: unknown): value is boolean | null | undefined {
  return value === undefined || value === null || isBoolean(value);
}

function isOptionalNumber(value: unknown): value is number | undefined {
  return value === undefined || isFiniteNumber(value);
}

function isOptionalNullableNumber(value: unknown): value is number | null | undefined {
  return value === undefined || value === null || isFiniteNumber(value);
}

function isOptionalRecord(value: unknown): value is Record<string, unknown> | undefined {
  return value === undefined || isRecord(value);
}

function isOptionalNullableRecord(value: unknown): value is Record<string, unknown> | null | undefined {
  return value === undefined || value === null || isRecord(value);
}

function isOptionalUpgrade(value: unknown): value is ErrorMessage['upgrade'] {
  return (
    value === undefined ||
    (isRecord(value) &&
      isOptionalBoolean(value.available) &&
      isOptionalString(value.blockedFeature) &&
      isOptionalString(value.currentTier) &&
      isOptionalString(value.upgradeUrl))
  );
}

function isCreditPauseUpgrade(value: unknown): value is NonNullable<ErrorMessage['upgrade']> {
  return (
    isRecord(value) &&
    isBoolean(value.available) &&
    isNonEmptyString(value.blockedFeature) &&
    isNonEmptyString(value.currentTier) &&
    isNonEmptyString(value.upgradeUrl)
  );
}

function isEntitlementProgress(value: unknown): value is EntitlementProgressPayload {
  return (
    isRecord(value) &&
    isFiniteNumber(value.creditsSpent30d) &&
    isOptionalNullableNumber(value.creditThreshold) &&
    isOptionalNullableString(value.trialExpiresAt) &&
    isOptionalNullableString(value.spendPromoExpiresAt)
  );
}

function isEntitlementUpgrade(value: unknown): value is EntitlementUpgradePayload {
  return (
    isRecord(value) &&
    isBoolean(value.available) &&
    isOptionalString(value.reason) &&
    (value.progress === undefined || isEntitlementProgress(value.progress))
  );
}

function hasValidOptionalSeq(value: Record<string, unknown>): boolean {
  return isOptionalNumber(value.seq);
}

function isBudgetTier(value: unknown): value is BudgetTier {
  return value === 'warn' || value === 'hard_stop' || value === 'session_cap';
}

function isStrategyType(value: unknown): value is StrategyType {
  return (
    value === 'deal_monitoring' ||
    value === 'outbound' ||
    value === 'enrichment' ||
    value === 'research' ||
    value === 'crm_ops' ||
    value === 'lifecycle' ||
    value === 'reporting' ||
    value === 'custom'
  );
}

function isIntegrationCertaintyLevel(value: unknown): value is IntegrationCertaintyLevel {
  return (
    value === 'confirmed_connected' ||
    value === 'connected_limited_scope' ||
    value === 'supported_not_connected' ||
    value === 'mentioned_by_user' ||
    value === 'identified_in_stack' ||
    value === 'inferred' ||
    value === 'unavailable'
  );
}

function isIntegrationPriorityLevel(value: unknown): value is IntegrationPriorityLevel {
  return (
    value === '1_existing_stack' ||
    value === '2_coco_credit_enabled' ||
    value === '3a_supported_coco_integration' ||
    value === '3b_user_owned_unsupported' ||
    value === '4_net_new_unsupported'
  );
}

function isStringOrNumber(value: unknown): value is string | number {
  return isString(value) || isFiniteNumber(value);
}

function isOptionalStringArray(value: unknown): value is string[] | undefined {
  return value === undefined || isStringArray(value);
}

function isOptionalNullableStringArray(value: unknown): value is string[] | null | undefined {
  return value === undefined || value === null || isStringArray(value);
}

function isFileArtifactMetadata(value: unknown): value is ArtifactMetadata {
  if (!isRecord(value)) return false;
  const fileId = value.fileId ?? value.file_id ?? value.id;
  const displayName =
    value.displayName ?? value.display_name ?? value.originalFilename ?? value.original_filename;
  const mimeType = value.mimeType ?? value.mime_type;
  const sizeBytes = value.sizeBytes ?? value.size_bytes;
  return (
    isNonEmptyString(fileId) &&
    isNonEmptyString(displayName) &&
    isOptionalString(mimeType) &&
    isOptionalNumber(sizeBytes) &&
    (value.kind === undefined || value.kind === 'artifact')
  );
}

function isResponseShape(value: unknown): boolean {
  if (value === undefined) return true;
  if (!isRecord(value)) return false;
  const metadata = value.metadata;
  return (
    isOptionalString(value.kind) &&
    (metadata === undefined ||
      (isRecord(metadata) &&
        isOptionalString(metadata.detailPrompt) &&
        isOptionalStringArray(metadata.optional_detail_for) &&
        isOptionalStringArray(metadata.detail_required_for) &&
        isOptionalBoolean(metadata.activeTaxonomy) &&
        isOptionalBoolean(metadata.allowCustomAnswer) &&
        isOptionalBoolean(metadata.allowDetailText) &&
        isOptionalBoolean(metadata.optionOnly) &&
        isOptionalStringArray(metadata.visibleChoiceIds)))
  );
}

function isUsage(value: unknown): value is CompleteMessage['usage'] {
  return (
    value === undefined ||
    (isRecord(value) &&
      (value.cost_usd === undefined ||
        value.cost_usd === null ||
        isFiniteNumber(value.cost_usd)))
  );
}

function isToolArgs(value: unknown): value is ApprovalNeededMessage['toolArgs'] {
  return (
    value === undefined ||
    (isRecord(value) && isOptionalStringArray(value.choices))
  );
}

function isOptionalMetaReviewValue(value: unknown): value is MetaReviewValue | undefined {
  return (
    value === undefined ||
    value === null ||
    isRecord(value) ||
    isString(value) ||
    isFiniteNumber(value) ||
    isBoolean(value)
  );
}

function isOptionalBeliefReviewValue(value: unknown): value is BeliefReviewValue | undefined {
  return isOptionalMetaReviewValue(value);
}

function isMetaReviewProposal(value: unknown): value is MetaReviewProposalPayload {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.knobKey) &&
    isOptionalNullableString(value.auditId) &&
    isOptionalNullableString(value.proposalType) &&
    isOptionalNullableString(value.scope) &&
    isOptionalNullableString(value.strategyType) &&
    isOptionalMetaReviewValue(value.currentValue) &&
    isOptionalMetaReviewValue(value.proposedValue) &&
    isOptionalNullableString(value.rationale) &&
    isOptionalNullableRecord(value.expectedEffect) &&
    isOptionalNullableString(value.proposedBy) &&
    isOptionalRecord(value.metadata) &&
    isOptionalNullableString(value.createdAt) &&
    isOptionalNullableString(value.updatedAt) &&
    isOptionalNullableString(value.kind) &&
    isOptionalNullableString(value.title) &&
    (
      value.evidenceSummary === undefined ||
      value.evidenceSummary === null ||
      isString(value.evidenceSummary) ||
      isStringArray(value.evidenceSummary)
    ) &&
    isOptionalStringArray(value.choices)
  );
}

function isBeliefReviewProposal(value: unknown): value is BeliefReviewProposalPayload {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isOptionalNullableString(value.proposalType) &&
    isNonEmptyString(value.beliefKey) &&
    isOptionalNullableString(value.beliefId) &&
    isOptionalNullableString(value.strategyId) &&
    isNonEmptyString(value.statement) &&
    isOptionalBeliefReviewValue(value.currentValue) &&
    isOptionalBeliefReviewValue(value.proposedValue) &&
    (
      value.pendingEvidence === undefined ||
      (Array.isArray(value.pendingEvidence) && value.pendingEvidence.every(isRecord))
    ) &&
    isOptionalRecord(value.context) &&
    isOptionalNullableString(value.rationale) &&
    isOptionalNullableString(value.proposedBy) &&
    isOptionalNullableString(value.createdAt) &&
    isOptionalNullableString(value.updatedAt)
  );
}

function isChoiceCardMessage(value: unknown): value is ChoiceCardMessage {
  if (!isRecord(value)) return false;
  const question = value.question;
  if (!isNonEmptyString(value.cardId) || !isRecord(question)) return false;
  if (!isNonEmptyString(question.id) || !isNonEmptyString(question.ask)) return false;
  if (!Array.isArray(question.choices) || question.choices.length === 0) return false;
  return question.choices.every(isChoiceOption) && isResponseShape(question.responseShape);
}

function isTextQuestionMessage(value: unknown): value is TextQuestionMessage {
  if (!isRecord(value)) return false;
  const question = value.question;
  if (!isNonEmptyString(value.cardId) || !isRecord(question)) return false;
  if (!isNonEmptyString(question.id) || !isNonEmptyString(question.ask)) return false;
  return (
    (question.placeholder === undefined || typeof question.placeholder === 'string') &&
    (question.multiline === undefined || typeof question.multiline === 'boolean')
  );
}

function isChoiceOption(value: unknown): value is OnboardingChoiceOption {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.label) &&
    (value.sub === undefined || typeof value.sub === 'string')
  );
}

function isMultiSelectCardMessage(value: unknown): value is MultiSelectCardMessage {
  if (!isRecord(value)) return false;
  const question = value.question;
  if (!isNonEmptyString(value.cardId) || !isRecord(question)) return false;
  if (!isNonEmptyString(question.id) || !isNonEmptyString(question.ask)) return false;
  if (!Array.isArray(question.choices) || question.choices.length === 0) return false;
  return (
    question.choices.every(isChoiceOption) &&
    isOptionalNumber(question.minSelections) &&
    isOptionalNumber(question.maxSelections) &&
    isOptionalString(question.primaryPrompt) &&
    isOptionalBoolean(question.primaryRequired)
  );
}

function isCompositeField(value: unknown): value is CompositeField {
  if (!isRecord(value)) return false;
  if (!isNonEmptyString(value.id) || !isNonEmptyString(value.label)) return false;
  if (value.type !== 'text' && value.type !== 'binary' && value.type !== 'number') return false;
  if (!isOptionalBoolean(value.required)) return false;
  if (!isOptionalString(value.placeholder)) return false;
  if (!isOptionalString(value.helpText)) return false;
  if (!isOptionalBoolean(value.multiline)) return false;
  if (!isOptionalNumber(value.min)) return false;
  if (!isOptionalNumber(value.max)) return false;
  if (!isOptionalNumber(value.step)) return false;
  if (value.type === 'binary') {
    return (
      Array.isArray(value.options) &&
      value.options.length >= 2 &&
      value.options.every(isChoiceOption)
    );
  }
  return (
    value.options === undefined ||
    (Array.isArray(value.options) && value.options.every(isChoiceOption))
  );
}

function isCompositeCardMessage(value: unknown): value is CompositeCardMessage {
  if (!isRecord(value)) return false;
  const question = value.question;
  if (!isNonEmptyString(value.cardId) || !isRecord(question)) return false;
  if (!isNonEmptyString(question.id) || !isNonEmptyString(question.ask)) return false;
  if (!Array.isArray(question.fields) || question.fields.length === 0) return false;
  return (
    question.fields.every(isCompositeField) &&
    (question.submitLabel === undefined || typeof question.submitLabel === 'string')
  );
}

function isStrategyOptionsMessage(value: unknown): value is StrategyOptionsMessage {
  if (!isRecord(value)) return false;
  if (!isNonEmptyString(value.cardId) || !isNonEmptyString(value.prompt)) return false;
  if (!Array.isArray(value.options) || value.options.length === 0) return false;
  return value.options.every((option) => {
    if (!isRecord(option)) return false;
    if (!isNonEmptyString(option.id) || !isNonEmptyString(option.name)) return false;
    if (!isString(option.tagline) || !isString(option.description)) return false;
    if (!Array.isArray(option.shape)) return false;
    return (
      option.shape.every(
        (shape) =>
          isRecord(shape) &&
          isString(shape.label) &&
          isString(shape.value),
      ) &&
      isOptionalString(option.tradeoff) &&
      isOptionalBoolean(option.recommended) &&
      isOptionalString(option.whyRecommended)
    );
  });
}

function isScrapeConfirmMessage(value: unknown): value is ScrapeConfirmMessage {
  if (!isRecord(value)) return false;
  const profile = value.profile;
  return (
    isNonEmptyString(value.cardId) &&
    isRecord(profile) &&
    isString(profile.company) &&
    isString(profile.oneLiner) &&
    isString(profile.stage) &&
    isString(profile.hq) &&
    isString(profile.size) &&
    isString(profile.icpGuess) &&
    isStringArray(profile.signals)
  );
}

function isSaveStrategyMessage(value: unknown): value is SaveStrategyMessage {
  return (
    isRecord(value) &&
    isNonEmptyString(value.cardId) &&
    isNonEmptyString(value.strategyTitle)
  );
}

function isStrategySavedMessage(value: unknown): value is StrategySavedMessage {
  return (
    isRecord(value) &&
    isNonEmptyString(value.cardId) &&
    isNonEmptyString(value.strategyTitle)
  );
}

function isIntegrationRequirement(value: unknown): value is IntegrationRequirementPayload {
  return (
    isRecord(value) &&
    isString(value.name) &&
    isString(value.needed_for) &&
    isIntegrationCertaintyLevel(value.certainty) &&
    isStringArray(value.required_scopes)
  );
}

function isAlternativePath(value: unknown): value is AlternativePathPayload {
  return (
    isRecord(value) &&
    isIntegrationPriorityLevel(value.level) &&
    isString(value.tool) &&
    isString(value.reason_not_selected)
  );
}

function isIntegrationPriorityPath(value: unknown): value is IntegrationPriorityPathPayload {
  return (
    isRecord(value) &&
    isIntegrationPriorityLevel(value.selected_level) &&
    isString(value.reason) &&
    Array.isArray(value.alternatives_considered) &&
    value.alternatives_considered.every(isAlternativePath)
  );
}

function isApprovalGate(value: unknown): value is ApprovalGatePayload {
  return isRecord(value) && isString(value.before_step) && isString(value.reason);
}

function isEstimatedCost(value: unknown): value is EstimatedCostPayload {
  return (
    isRecord(value) &&
    isStringOrNumber(value.credits) &&
    isStringOrNumber(value.external_cost) &&
    isString(value.confidence)
  );
}

function isOptionalEstimatedCost(value: unknown): value is EstimatedCostPayload | null | undefined {
  return value === undefined || value === null || isEstimatedCost(value);
}

function isStepFailureAction(value: unknown): value is NonNullable<StepErrorHandlingPayload['on_failure']> {
  return value === 'notify_user' || value === 'skip' || value === 'abort' || value === 'retry';
}

function isStepErrorHandling(value: unknown): value is StepErrorHandlingPayload {
  return (
    isRecord(value) &&
    (value.on_failure === undefined || value.on_failure === null || isStepFailureAction(value.on_failure)) &&
    isOptionalNullableNumber(value.retry_attempts) &&
    isOptionalNullableString(value.retry_delay)
  );
}

function isConditionalBranch(value: unknown): value is ConditionalBranchPayload {
  return (
    isRecord(value) &&
    isString(value.when) &&
    isOptionalNullableString(value.description) &&
    isOptionalNullableString(value.goto_step_id) &&
    isOptionalNullableString(value.action_type) &&
    isOptionalNullableRecord(value.params)
  );
}

function isLoopConfig(value: unknown): value is LoopConfigPayload {
  return (
    isRecord(value) &&
    (value.kind === 'repeat_until' || value.kind === 'for_each') &&
    isOptionalNullableString(value.until) &&
    isOptionalNullableString(value.over) &&
    isOptionalNullableNumber(value.max_iterations) &&
    isOptionalNullableString(value.iteration_delay)
  );
}

function isParallelAction(value: unknown): value is ParallelActionPayload {
  return (
    isRecord(value) &&
    isString(value.action_type) &&
    isOptionalNullableString(value.tool) &&
    isOptionalNullableRecord(value.params)
  );
}

function isStrategyStep(value: unknown): value is StrategyExecutionStepPayload {
  if (isString(value)) return true;
  return (
    isRecord(value) &&
    isString(value.step_id) &&
    isString(value.name) &&
    isOptionalNullableString(value.description) &&
    isString(value.action_type) &&
    isOptionalNullableString(value.tool) &&
    (value.integration_path === undefined ||
      value.integration_path === null ||
      isIntegrationPriorityLevel(value.integration_path)) &&
    isOptionalNullableRecord(value.inputs) &&
    isOptionalNullableStringArray(value.outputs) &&
    isOptionalNullableString(value.success_criteria) &&
    (value.error_handling === undefined ||
      value.error_handling === null ||
      isStepErrorHandling(value.error_handling)) &&
    isOptionalNullableBoolean(value.requires_approval) &&
    (value.conditional === undefined ||
      value.conditional === null ||
      (Array.isArray(value.conditional) && value.conditional.every(isConditionalBranch))) &&
    (value.loop === undefined || value.loop === null || isLoopConfig(value.loop)) &&
    (value.parallel === undefined ||
      value.parallel === null ||
      (Array.isArray(value.parallel) && value.parallel.every(isParallelAction)))
  );
}

function isExecutionStepArray(value: unknown): value is StrategyExecutionStepPayload[] {
  return Array.isArray(value) && value.every(isStrategyStep);
}

function isExclusionConfig(value: unknown): value is ExclusionConfigPayload {
  return (
    isRecord(value) &&
    isOptionalNullableBoolean(value.unsubscribed) &&
    isOptionalNullableBoolean(value.bounced) &&
    isOptionalNullableNumber(value.contacted_within_days) &&
    isOptionalNullableBoolean(value.existing_customers) &&
    isOptionalNullableStringArray(value.competitor_domains) &&
    isOptionalNullableStringArray(value.custom_do_not_contact)
  );
}

function isBatchConfig(value: unknown): value is BatchConfigPayload {
  return (
    isRecord(value) &&
    isOptionalNullableNumber(value.batch_size) &&
    isOptionalNullableNumber(value.max_per_day) &&
    isOptionalNullableNumber(value.max_per_week)
  );
}

function isTargetingConfig(value: unknown): value is TargetingConfigPayload {
  return (
    isRecord(value) &&
    (value.mode === undefined || value.mode === null || value.mode === 'dynamic' || value.mode === 'static') &&
    isOptionalNullableString(value.object_type) &&
    isOptionalNullableRecord(value.filters) &&
    isOptionalNullableStringArray(value.static_list) &&
    (value.exclusions === undefined ||
      value.exclusions === null ||
      isExclusionConfig(value.exclusions)) &&
    (value.batch === undefined || value.batch === null || isBatchConfig(value.batch))
  );
}

function isBudgetConfig(value: unknown): value is BudgetConfigPayload {
  return (
    isRecord(value) &&
    isOptionalNullableNumber(value.total_monthly_credits) &&
    isOptionalNullableNumber(value.per_execution_credits) &&
    isOptionalNullableNumber(value.alert_threshold) &&
    isOptionalNullableString(value.external_spend_cap)
  );
}

function isStrategyEnvelopeIdentity(value: unknown): value is StrategyEnvelopeIdentityPayload {
  return (
    isRecord(value) &&
    isOptionalNullableString(value.label) &&
    isOptionalNullableString(value.redacted) &&
    isOptionalNullableString(value.redacted_email) &&
    isOptionalNullableString(value.masked_account_id) &&
    isOptionalNullableString(value.account_id) &&
    isOptionalNullableString(value.workspace) &&
    isOptionalNullableString(value.portal_id)
  );
}

function isOptionalStrategyEnvelopeIdentity(
  value: unknown,
): value is StrategyEnvelopeIdentityPayload | null | undefined {
  return value === undefined || value === null || isStrategyEnvelopeIdentity(value);
}

function isStrategyEnvelopeBinding(value: unknown): value is StrategyEnvelopeBindingPayload {
  return (
    isRecord(value) &&
    isOptionalNullableString(value.provider) &&
    isOptionalNullableString(value.integration) &&
    isOptionalNullableString(value.tool) &&
    isOptionalStrategyEnvelopeIdentity(value.account) &&
    isOptionalStrategyEnvelopeIdentity(value.identity)
  );
}

function isStrategyEnvelopeAction(value: unknown): value is StrategyEnvelopeActionPayload {
  return (
    isRecord(value) &&
    isOptionalNullableString(value.step_id) &&
    isOptionalNullableString(value.step_name) &&
    isString(value.action_type) &&
    isOptionalNullableString(value.label) &&
    isOptionalNullableString(value.description) &&
    isOptionalNullableString(value.risk_class) &&
    isOptionalNullableString(value.approval_tier) &&
    isOptionalNullableBoolean(value.requires_approval) &&
    isOptionalNullableBoolean(value.gated) &&
    isOptionalNullableString(value.provider) &&
    isOptionalNullableString(value.integration) &&
    isOptionalNullableString(value.tool) &&
    isOptionalStrategyEnvelopeIdentity(value.account) &&
    isOptionalStrategyEnvelopeIdentity(value.identity)
  );
}

function isOptionalEnvelopeActionArray(
  value: unknown,
): value is StrategyEnvelopeActionPayload[] | null | undefined {
  return (
    value === undefined ||
    value === null ||
    (Array.isArray(value) && value.every(isStrategyEnvelopeAction))
  );
}

function isStrategyApprovalEnvelope(
  value: unknown,
): value is StrategyApprovalEnvelopePayload {
  return (
    isRecord(value) &&
    isOptionalNullableString(value.risk_class) &&
    isOptionalNullableString(value.approval_tier) &&
    isOptionalNullableString(value.engine_state) &&
    (value.targeting === undefined ||
      value.targeting === null ||
      isString(value.targeting) ||
      isTargetingConfig(value.targeting)) &&
    (value.budget === undefined ||
      value.budget === null ||
      isString(value.budget) ||
      isBudgetConfig(value.budget)) &&
    (value.bindings === undefined ||
      value.bindings === null ||
      (Array.isArray(value.bindings) && value.bindings.every(isStrategyEnvelopeBinding))) &&
    isOptionalEnvelopeActionArray(value.planned_actions) &&
    isOptionalEnvelopeActionArray(value.gated_actions) &&
    isOptionalEnvelopeActionArray(value.high_risk_actions)
  );
}

function isOptionalStrategyApprovalEnvelope(
  value: unknown,
): value is StrategyApprovalEnvelopePayload | null | undefined {
  return value === undefined || value === null || isStrategyApprovalEnvelope(value);
}

function isMetricRole(value: unknown): value is NonNullable<SuccessMetricPayload['role']> {
  return value === 'primary' || value === 'secondary';
}

function isMetricComparator(value: unknown): value is NonNullable<SuccessMetricPayload['comparator']> {
  return value === '>=' || value === '<=' || value === '==';
}

function isSuccessMetric(value: unknown): value is StrategySuccessMetricPayload {
  if (isString(value)) return true;
  return (
    isRecord(value) &&
    isString(value.name) &&
    (value.role === undefined || value.role === null || isMetricRole(value.role)) &&
    isOptionalNullableString(value.target) &&
    (value.comparator === undefined ||
      value.comparator === null ||
      isMetricComparator(value.comparator))
  );
}

function isSuccessMetricArray(value: unknown): value is StrategySuccessMetricPayload[] {
  return Array.isArray(value) && value.every(isSuccessMetric);
}

function isStrategyTrigger(value: unknown): value is StrategyTriggerPayload {
  return (
    isRecord(value) &&
    (value.type === 'scheduled' ||
      value.type === 'event' ||
      value.type === 'manual' ||
      value.type === 'continuous') &&
    isOptionalNullableString(value.schedule_expr) &&
    isOptionalNullableString(value.timezone) &&
    isOptionalNullableString(value.event_source) &&
    isOptionalNullableRecord(value.event_filters)
  );
}

function isOptionalStrategyTriggers(
  value: unknown,
): value is StrategyTriggerPayload[] | null | undefined {
  return value === undefined || value === null || (Array.isArray(value) && value.every(isStrategyTrigger));
}

function isStrategyDraftPayload(value: unknown): value is StrategyDraftPayload {
  return (
    isRecord(value) &&
    isOptionalNullableString(value.strategy_id) &&
    isString(value.title) &&
    isStrategyType(value.type) &&
    isString(value.objective) &&
    isString(value.user_goal) &&
    isString(value.target_segment) &&
    isString(value.buyer_or_persona) &&
    isStringArray(value.current_context) &&
    isStringArray(value.missing_context) &&
    isStringArray(value.assumptions) &&
    Array.isArray(value.required_integrations) &&
    value.required_integrations.every(isIntegrationRequirement) &&
    isIntegrationPriorityPath(value.integration_priority_path) &&
    isExecutionStepArray(value.execution_steps) &&
    Array.isArray(value.approval_gates) &&
    value.approval_gates.every(isApprovalGate) &&
    isStringArray(value.expected_outputs) &&
    isSuccessMetricArray(value.success_metrics) &&
    isOptionalEstimatedCost(value.estimated_cost) &&
    isStringArray(value.risks) &&
    isString(value.fallback_path) &&
    isOptionalNullableString(value.monitoring_cadence) &&
    (value.targeting === undefined || value.targeting === null || isTargetingConfig(value.targeting)) &&
    (value.budget === undefined || value.budget === null || isBudgetConfig(value.budget)) &&
    isOptionalStrategyTriggers(value.triggers) &&
    isOptionalStrategyApprovalEnvelope(value.approval_envelope) &&
    isOptionalStrategyApprovalEnvelope(value.execution_envelope)
  );
}

function isStrategyDraftMessage(value: unknown): value is StrategyDraftMessage {
  return (
    isRecord(value) &&
    isNonEmptyString(value.taskId) &&
    isNonEmptyString(value.strategyId) &&
    isFiniteNumber(value.version) &&
    isStrategyDraftPayload(value.draft)
  );
}

function isAutonomousActionPayload(value: unknown): value is AutonomousActionPayload {
  return (
    isRecord(value) &&
    isString(value.summary) &&
    isOptionalString(value.assumption) &&
    isString(value.actionClass) &&
    isNonEmptyString(value.toolName) &&
    (value.outcome === 'ok' || value.outcome === 'error') &&
    isBoolean(value.reversible) &&
    isOptionalNullableRecord(value.undoRef) &&
    isOptionalString(value.reflection) &&
    (value.suppressed === undefined || isBoolean(value.suppressed))
  );
}

export function isServerMessage(value: unknown): value is ServerMessage {
  if (!isRecord(value) || !isString(value.type)) return false;
  if (!SERVER_MESSAGE_TYPES.has(value.type as string)) return false;
  if (!hasValidOptionalSeq(value)) return false;

  switch (value.type) {
    case 'session':
      return isNonEmptyString(value.token);
    case 'container_session':
      return isNonEmptyString(value.session_id);
    case 'token':
      return isString(value.content);
    case 'tool_start':
      return isNonEmptyString(value.toolName) &&
        isString(value.description) &&
        isOptionalString(value.toolCallId);
    case 'tool_progress':
      return isNonEmptyString(value.toolName) &&
        isString(value.line) &&
        isOptionalString(value.toolCallId);
    case 'tool_result':
      return isNonEmptyString(value.toolName) &&
        isString(value.result) &&
        isOptionalString(value.toolCallId);
    case 'autonomous_action':
      return isString(value.content) && isAutonomousActionPayload(value.autonomousAction);
    case 'approval_needed':
      return (
        isNonEmptyString(value.taskId) &&
        isNonEmptyString(value.toolName) &&
        isString(value.description) &&
        isToolArgs(value.toolArgs) &&
        isOptionalRecord(value.payload) &&
        isOptionalNumber(value.estimatedCredits) &&
        isOptionalString(value.reflection) &&
        isOptionalString(value.batchId) &&
        isOptionalString(value.toolCallId) &&
        isOptionalString(value.repeat)
      );
    case 'run_approval_needed':
      return (
        isOptionalString(value.taskId) &&
        isOptionalString(value.conversationId) &&
        isOptionalString(value.grantId) &&
        (value.grant === undefined || isRunGrant(value.grant))
      );
    case 'approval_batch_ready':
      return isNonEmptyString(value.batchId) && isStringArray(value.taskIds);
    case 'approval_expired':
      return isNonEmptyString(value.taskId) && isOptionalString(value.reason);
    case 'meta_review':
      return (
        isUuidString(value.cardId) &&
        isUuidString(value.proposalId) &&
        value.proposalId === value.cardId &&
        isMetaReviewProposal(value.proposal) &&
        value.proposal.id === value.proposalId
      );
    case 'belief_review':
      return (
        isUuidString(value.cardId) &&
        isUuidString(value.proposalId) &&
        value.proposalId === value.cardId &&
        isBeliefReviewProposal(value.proposal) &&
        value.proposal.id === value.proposalId
      );
    case 'credit_estimate':
      return isFiniteNumber(value.estimatedCredits) && isString(value.description);
    case 'complete':
      return (
        isNonEmptyString(value.conversationId) &&
        isString(value.message) &&
        isUsage(value.usage)
      );
    case 'error':
      if (
        !(
          isString(value.message) &&
          isOptionalString(value.turnId) &&
          isOptionalString(value.code) &&
          isOptionalBoolean(value.retryable) &&
          isOptionalBoolean(value.resumable) &&
          isOptionalNumber(value.neededCredits) &&
          isOptionalNumber(value.needed_credits) &&
          isOptionalNumber(value.balance) &&
          isOptionalNumber(value.resumeAtBalance) &&
          isOptionalBoolean(value.tokensStreamed) &&
          isOptionalBoolean(value.toolExecutionStarted) &&
          isOptionalBoolean(value.approvalRequested) &&
          isOptionalBoolean(value.externalSideEffectStarted) &&
          isOptionalUpgrade(value.upgrade)
        )
      ) {
        return false;
      }
      if (value.code === 'credits_paused') {
        return (
          value.retryable === false &&
          typeof value.resumable === 'boolean' &&
          isFiniteNumber(value.neededCredits) &&
          value.neededCredits >= 0 &&
          isFiniteNumber(value.balance) &&
          isFiniteNumber(value.resumeAtBalance) &&
          value.resumeAtBalance > 0 &&
          isCreditPauseUpgrade(value.upgrade)
        );
      }
      return true;
    case 'entitlement_denied':
      return (
        isString(value.feature) &&
        isString(value.currentTier) &&
        isString(value.requiredTier) &&
        isEntitlementUpgrade(value.upgrade)
      );
    case 'cancelled':
      return isString(value.message) && isOptionalString(value.reason);
    case 'assistant_status':
      return isString(value.content);
    case 'onboarding_progress':
      return (
        isFiniteNumber(value.phase) &&
        isFiniteNumber(value.questionsAnswered) &&
        isFiniteNumber(value.totalQuestions) &&
        isFiniteNumber(value.percentComplete)
      );
    case 'onboarding_complete':
      return (
        isNonEmptyString(value.tier) &&
        isFiniteNumber(value.creditBalance) &&
        isStringArray(value.unlockedFeatures)
      );
    case 'balance_update':
      return isFiniteNumber(value.balance);
    case 'chat_model':
      return isNonEmptyString(value.model) && isOptionalString(value.conversationId);
    case 'budget_warning':
      return (
        isBudgetTier(value.tier) &&
        isFiniteNumber(value.balance) &&
        isString(value.message) &&
        isOptionalNumber(value.sessionCostUsd) &&
        isOptionalNumber(value.capUsd)
      );
    case 'artifact_ready':
      return isFileArtifactMetadata(value.file);
    case 'scrape_confirm':
      return isScrapeConfirmMessage(value);
    case 'choice_card':
      return isChoiceCardMessage(value);
    case 'text_question':
      return isTextQuestionMessage(value);
    case 'multi_select_card':
      return isMultiSelectCardMessage(value);
    case 'composite_card':
      return isCompositeCardMessage(value);
    case 'strategy_options':
      return isStrategyOptionsMessage(value);
    case 'save_strategy':
      return isSaveStrategyMessage(value);
    case 'strategy_saved':
      return isStrategySavedMessage(value);
    case 'strategy_draft':
      return isStrategyDraftMessage(value);
  }
  return false;
}

// -- Connection state --

export type ConnectionState = 'connecting' | 'resuming' | 'connected' | 'disconnected' | 'error';

// -- UI message model --

export type MessageRole = 'user' | 'assistant' | 'system';

export interface ToolActivity {
  toolCallId?: string;
  toolName: string;
  /** `pending`: queued for the end-of-turn approval card (ADR-033 slice 6);
   *  `not_run`: a queued action that was declined or never ran. */
  status: 'running' | 'done' | 'interrupted' | 'pending' | 'not_run';
  description: string;
  lines: string[];
  result?: string;
  /** True once the row was queued for approval; its later result settles it. */
  queued?: boolean;
}

export type ApprovalResponseState = 'approved' | 'rejected' | 'cancelled' | 'expired';

/**
 * How an approved action ended. `finished` and `interrupted`: the turn ended and
 * no result was linked to the card, so the card does not claim success.
 */
export type ApprovalOutcome = 'completed' | 'failed' | 'not_run' | 'finished' | 'interrupted';

/** One action inside a multi-action approval card (COC-1933). */
export interface ApprovalBatchMember {
  taskId: string;
  toolName: string;
  description: string;
  toolArgs?: { choices?: string[] };
  payload?: Record<string, unknown>;
  estimatedCredits?: number;
  reflection?: string;
  toolCallId?: string;
  repeat?: 'after_failure';
  /** Server answered `approval_expired` for this member. */
  expired?: boolean;
  outcome?: ApprovalOutcome;
}

export interface ApprovalBatchData {
  batchId: string;
  /** Step order once ready; arrival order before. */
  members: ApprovalBatchMember[];
  /** `approval_batch_ready` arrived; Approve/Deny may be enabled. */
  ready: boolean;
}

export interface ApprovalData {
  taskId: string;
  toolName: string;
  description: string;
  toolArgs?: { choices?: string[] };
  payload?: Record<string, unknown>;
  estimatedCredits?: number;
  responseState?: ApprovalResponseState;
  reflection?: string;
  toolCallId?: string;
  repeat?: 'after_failure';
  outcome?: ApprovalOutcome;
  /** Present when this card groups several gated actions (COC-1933). The
   *  top-level fields mirror the first member. */
  batch?: ApprovalBatchData;
}

export interface CreditEstimateData {
  estimatedCredits: number;
  description: string;
}

export interface BudgetWarningData {
  tier: BudgetTier;
  sessionCostUsd?: number;
  capUsd?: number;
}

export interface InsufficientCreditsData {
  neededCredits: number;
  balance: number;
  upgradeAvailable: boolean;
}

export interface RuntimeErrorData {
  code: string;
  retryable: boolean;
  turnId?: string;
  /** Same-origin settings route for BYOK errors; validated before rendering. */
  settingsPath?: string;
  /** Absolute instant when a BYOK vendor limit resets. */
  resetsAt?: string;
}

export interface CreditPauseData {
  neededCredits: number;
  balance: number;
  resumeAtBalance: number;
  resumable: boolean;
  continueAvailable: boolean;
  turnId?: string;
  upgrade: {
    available: boolean;
    blockedFeature: string;
    currentTier: string;
    upgradeUrl: string;
  };
}

export interface EntitlementDeniedData {
  feature: string;
  currentTier: string;
  requiredTier: string;
  upgrade: EntitlementUpgradePayload;
}

export interface AutonomousActionData {
  summary: string;
  assumption?: string;
  actionClass: string;
  toolName: string;
  outcome: 'ok' | 'error';
  reversible: boolean;
  undoRef?: Record<string, unknown> | null;
  reflection?: string;
  suppressed?: boolean;
}

// -- Inline onboarding-card UI state --
//
// These shapes live on UIMessage so a single rendering pass in Coco.tsx
// can switch on which card is present. The `cardId` echoes back to the
// server so re-renders of the same card (e.g. server confirming a pick)
// can find and update the existing message.

export interface ScrapeConfirmData {
  cardId: string;
  profile: ScrapeConfirmMessage['profile'];
}

export interface ChoiceCardData {
  cardId: string;
  question: ChoiceCardMessage['question'];
  /** Filled once the user picks; dims unselected options and freezes
   *  further picks until the server confirms. */
  pickedId?: string;
}

export interface TextQuestionData {
  cardId: string;
  question: TextQuestionMessage['question'];
  answer?: string;
}

export interface MultiSelectAnswerData {
  selectedIds: string[];
  primaryId?: string;
}

export interface MultiSelectCardData {
  cardId: string;
  question: MultiSelectCardMessage['question'];
  answer?: MultiSelectAnswerData;
}

export interface CompositeCardData {
  cardId: string;
  question: CompositeCardMessage['question'];
  values?: CompositeResponseValues;
}

export interface StrategyOptionsData {
  cardId: string;
  prompt: string;
  options: StrategyOptionsMessage['options'];
  pickedId?: string;
}

export interface SaveStrategyData {
  cardId: string;
  strategyTitle: string;
}

export interface StrategySavedData {
  cardId: string;
  strategyTitle: string;
}

/** Phase 7 — agent-emitted structured strategy awaiting whole-plan approval.
 *  Distinct from `strategyOptions` (pick one of N) and `saveStrategy`
 *  (post-pick "save for recurring runs?" prompt). */
export interface StrategyDraftData {
  /** Opaque, one-time task ID used only for the approval_response frame. */
  taskId: string;
  strategyId: string;
  version: number;
  draft: StrategyDraftPayload;
  responseState?: 'approved' | 'rejected' | 'cancelled';
  responseActivationMode?: StrategyActivationMode;
}

export interface MetaReviewData {
  cardId: string;
  proposalId: string;
  proposal: MetaReviewProposalPayload;
  responseState?: 'approved' | 'rejected' | 'cancelled';
}

export interface BeliefReviewData {
  cardId: string;
  proposalId: string;
  proposal: BeliefReviewProposalPayload;
  responseState?: 'approved' | 'rejected' | 'cancelled';
}

export interface UIMessage {
  id: string;
  role: MessageRole;
  content: string;
  timestamp: Date;
  attachments?: FileAttachment[];
  artifacts?: ArtifactMetadata[];
  isStreaming?: boolean;
  /** Index in `content` where the text after the last step starts. */
  answerStart?: number;
  /** Set when an error cut this assistant reply short; retry replaces it. */
  interrupted?: boolean;
  toolActivity?: ToolActivity[];
  approval?: ApprovalData;
  creditEstimate?: CreditEstimateData;
  insufficientCredits?: InsufficientCreditsData;
  runtimeError?: RuntimeErrorData;
  creditPause?: CreditPauseData;
  entitlementDenied?: EntitlementDeniedData;
  budgetWarning?: BudgetWarningData;
  autonomousAction?: AutonomousActionData;
  scrapeConfirm?: ScrapeConfirmData;
  choiceCard?: ChoiceCardData;
  textQuestion?: TextQuestionData;
  multiSelectCard?: MultiSelectCardData;
  compositeCard?: CompositeCardData;
  strategyOptions?: StrategyOptionsData;
  saveStrategy?: SaveStrategyData;
  strategySaved?: StrategySavedData;
  strategyDraft?: StrategyDraftData;
  metaReview?: MetaReviewData;
  beliefReview?: BeliefReviewData;
}

let messageCounter = 0;

export function createUIMessage(
  role: MessageRole,
  content: string,
  isStreaming?: boolean,
  metadata?: { attachments?: FileAttachment[]; artifacts?: ArtifactMetadata[] },
): UIMessage {
  return {
    id: `msg-${Date.now()}-${++messageCounter}`,
    role,
    content,
    timestamp: new Date(),
    attachments: metadata?.attachments,
    artifacts: metadata?.artifacts,
    isStreaming,
    toolActivity: role === 'assistant' ? [] : undefined,
  };
}
