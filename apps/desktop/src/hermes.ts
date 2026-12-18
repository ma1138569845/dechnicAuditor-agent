// The desktop REST/WS client, split by domain under src/api/. This module is
// the compatibility barrel: every helper keeps its historical `@/hermes`
// import path while the implementations live in focused files.
// client is the one module with internals: profileScoped / connectionScoped /
// capabilityScoped are shared across api/ but must not reach call sites, or
// request scoping stops having a single owner.
export {
  getApiRequestConnection,
  getApiRequestProfile,
  hermesApi,
  HermesGateway,
  profileScopeKey,
  PROMPT_SUBMIT_REQUEST_TIMEOUT_MS,
  resolveOwnerNow,
  setApiRequestConnection,
  setApiRequestProfile,
  STARTUP_REQUEST_TIMEOUT_MS
} from './api/client'
import { profileScoped } from './api/client'
export type { ProfileScope, ResolvedOwner } from './api/client'
export * from './api/config'
export * from './api/cron'
export * from './api/delegation'
export * from './api/knowledge'
export * from './api/local-models'
export * from './api/mcp'
export * from './api/messaging'
export * from './api/models'
export * from './api/plugins'
export * from './api/profiles'
export * from './api/sessions'
export * from './api/skills'
export * from './api/system'
export * from './api/toolsets'
export * from './api/webapp-access'

export type {
  AutomationBlueprint,
  AutomationBlueprintField,
  AutomationBlueprintPrefill,
  CronDeliveryTarget,
  CronJob,
  CronJobCreatePayload,
  CronJobSchedule,
  CronJobUpdates
} from '@/types/cron'

export type {
  ActionResponse,
  ActionStatusResponse,
  AnalyticsDailyEntry,
  AnalyticsModelEntry,
  AnalyticsResponse,
  AnalyticsSkillEntry,
  AnalyticsSkillsSummary,
  AnalyticsTotals,
  AudioSpeakResponse,
  AudioTranscriptionResponse,
  AudioTtsLeaseResponse,
  AuxiliaryModelsResponse,
  AuxiliaryTaskAssignment,
  BackendUpdateCheckResponse,
  CancelUpdateResponse,
  ComputerUseCheck,
  ComputerUsePermissionSource,
  ComputerUseStatus,
  ConfigFieldSchema,
  ConfigSchemaResponse,
  CuratorStatusResponse,
  CustomEndpoint,
  CustomEndpointsResponse,
  CustomEndpointUpdate,
  CustomEndpointValidationResponse,
  DebugShareResponse,
  ElevenLabsVoice,
  ElevenLabsVoicesResponse,
  EnvVarInfo,
  HermesConfig,
  HermesConfigRecord,
  LogsResponse,
  McpServerSummary,
  McpServerTestResponse,
  MemoryProviderConfig,
  MemoryProviderOAuthStatus,
  MemoryStatusResponse,
  MessagingCatalogInstallResponse,
  MessagingCatalogPlatform,
  MessagingEnvVarInfo,
  MessagingHomeChannel,
  MessagingPlatformInfo,
  MessagingPlatformsResponse,
  MessagingPlatformTestResponse,
  MessagingPlatformUpdate,
  MoaConfigResponse,
  MoaModelSlot,
  ModelAssignmentRequest,
  ModelAssignmentResponse,
  ModelInfoResponse,
  PaginatedSessions,
  PairingResponse,
  PairingUser,
  ProfileCreatePayload,
  ProfileDesktopOverlay,
  ProfileInfo,
  ProfileSetupCommand,
  ProfileSoul,
  ProfilesResponse,
  ProjectFolder,
  ProjectInfo,
  ProjectMembershipEdit,
  ProjectsPayload,
  RelayLinkCode,
  RelayLinkCodeState,
  RelayLinkedAccount,
  RelayLinksResponse,
  SessionCreateResponse,
  SessionInfo,
  SessionMessage,
  SessionMessagesResponse,
  SessionResumeResult,
  SessionRuntimeInfo,
  SessionSearchResponse,
  SessionSearchResult,
  SkillInfo,
  StaleAuxAssignment,
  StarmapGraph,
  StatusResponse,
  TelegramOnboardingApplyResponse,
  TelegramOnboardingStartResponse,
  TelegramOnboardingStatusResponse,
  ToolsetConfig,
  ToolsetInfo,
  ToolsetModel,
  ToolsetModelsResponse,
  UpdateActiveWorkResponse,
  UpdateActiveWorkUnit
} from '@/types/hermes'
export type {
  SkillHubInstalledEntry,
  SkillHubPreview,
  SkillHubResult,
  SkillHubScanResult,
  SkillHubSearchResponse,
  SkillHubSource,
  SkillHubSourcesResponse
} from '@/types/skill-hub'
export type {
  WebhookCreatePayload,
  WebhookCreateResponse,
  WebhookEnableResponse,
  WebhookRoute,
  WebhookSignature,
  WebhooksResponse
} from '@/types/webhooks'

// ── Local custom APIs: Office preview & energy-audit (not in upstream) ─────
export function startOfficePreview(
  filePath: string,
  workspace?: string
): Promise<
  | { engine: string; file_id?: string; preview_base_url: string; url: string }
  | { error: string; message: string }
> {
  return window.hermesDesktop.api<
    | { engine: string; file_id?: string; preview_base_url: string; url: string }
    | { error: string; message: string }
  >({
    ...profileScoped(),
    path: '/api/office-preview/start',
    method: 'POST',
    body: { file_path: filePath, workspace }
  })
}

export function stopOfficePreview(filePath: string): Promise<{ ok: boolean }> {
  return window.hermesDesktop.api<{ ok: boolean }>({
    ...profileScoped(),
    path: '/api/office-preview/stop',
    method: 'POST',
    body: { file_path: filePath }
  })
}

export interface EnergyAuditProjectSearchResult {
  id: number
  audited_name: string
  audit_year: string | null
  reference_year: string | null
  customer_id: string | null
}

export interface EnergyAuditProjectSearchResponse {
  ok: boolean
  projects: EnergyAuditProjectSearchResult[]
  error?: string
  message?: string
}

export interface EnergyAuditGenerateResponse {
  ok: boolean
  file_path?: string
  error?: string
  message?: string
}

/** Search energy-audit projects by name, for the composer template form's
 *  autocomplete. Direct REST call — no LLM involvement. */
export function searchEnergyAuditProjects(keyword: string): Promise<EnergyAuditProjectSearchResponse> {
  return window.hermesDesktop.api<EnergyAuditProjectSearchResponse>({
    ...profileScoped(),
    path: '/api/energy-audit/projects',
    method: 'POST',
    body: { keyword }
  })
}

/** Template fill is PG + Word assembly; imitate runs ~8 LLM chapter calls and
 *  can take several minutes. The Electron default REST timeout is 30s, which
 *  aborts long generates with a misleading "Timed out connecting" toast. */
export const ENERGY_AUDIT_GENERATE_TIMEOUT_MS = 180_000
export const ENERGY_AUDIT_IMITATE_TIMEOUT_MS = 900_000

/** Generate an energy-audit report .docx from PG data for a project name.
 *  Returns the on-disk file path on success (for right-rail preview) or an
 *  {error, message} envelope on failure. */
export function generateEnergyAuditReport(params: {
  project_name: string
  audit_type: string
  output_dir?: string
  mode?: 'template' | 'imitate'
  reference_dir?: string
}): Promise<EnergyAuditGenerateResponse> {
  const imitate = params.mode === 'imitate'

  return window.hermesDesktop.api<EnergyAuditGenerateResponse>({
    ...profileScoped(),
    path: '/api/energy-audit/generate',
    method: 'POST',
    body: params,
    timeoutMs: imitate ? ENERGY_AUDIT_IMITATE_TIMEOUT_MS : ENERGY_AUDIT_GENERATE_TIMEOUT_MS
  })
}

export interface EnergyAuditDatabaseValues {
  host: string
  port: string
  database: string
  user: string
  sslmode: string
}

export interface EnergyAuditSettingsResponse {
  profile: string
  values: Partial<EnergyAuditDatabaseValues>
  sources: Record<string, string>
  file?: {
    base_url: string
    source: string
    environment_override: boolean
  }
  password_set: boolean
  env_vars: Record<string, string>
  env_overrides: string[]
}

export interface EnergyAuditSettingsUpdate extends EnergyAuditDatabaseValues {
  password?: string
  file_base_url?: string
}

export interface EnergyAuditConnectionTest {
  ok: boolean
  code: string
  message: string
  stages: Record<string, string>
  settings?: EnergyAuditSettingsResponse
}

export interface EnergyAuditResetResponse extends EnergyAuditSettingsResponse {
  ok: boolean
  password_preserved: boolean
}

function energyAuditScoped(profile?: null | string) {
  return profileScoped(profile)
}

export function getEnergyAuditSettings(profile?: null | string): Promise<EnergyAuditSettingsResponse> {
  return window.hermesDesktop.api<EnergyAuditSettingsResponse>({
    ...energyAuditScoped(profile),
    path: '/api/energy-audit/settings',
    method: 'GET'
  })
}

export function saveEnergyAuditSettings(
  update: EnergyAuditSettingsUpdate,
  profile?: null | string
): Promise<EnergyAuditSettingsResponse> {
  return window.hermesDesktop.api<EnergyAuditSettingsResponse>({
    ...energyAuditScoped(profile),
    path: '/api/energy-audit/settings',
    method: 'PUT',
    body: update
  })
}

export function testEnergyAuditConnection(profile?: null | string): Promise<EnergyAuditConnectionTest> {
  return window.hermesDesktop.api<EnergyAuditConnectionTest>({
    ...energyAuditScoped(profile),
    path: '/api/energy-audit/test-connection',
    method: 'POST',
    timeoutMs: 20_000
  })
}

export function resetEnergyAuditSettings(profile?: null | string): Promise<EnergyAuditResetResponse> {
  return window.hermesDesktop.api<EnergyAuditResetResponse>({
    ...energyAuditScoped(profile),
    path: '/api/energy-audit/reset-settings',
    method: 'POST'
  })
}
