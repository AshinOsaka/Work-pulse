/** Mirrors backend schemas in backend/app/schemas. Keep in sync. */

export const ROLES = ['SUPER_ADMIN', 'COMPANY_ADMIN', 'MANAGER', 'TEAM_LEAD', 'EMPLOYEE'] as const
export type Role = (typeof ROLES)[number]

export const PERMISSIONS = [
  'EMPLOYEE_VIEW',
  'EMPLOYEE_MANAGE',
  'LIVE_STREAM_VIEW',
  'SCREENSHOT_VIEW',
  'ACTIVITY_VIEW',
  'REPORT_VIEW',
  'REPORT_EXPORT',
  'TASK_MANAGE',
  'TIME_CLAIM_MANAGE',
  'PROJECT_MANAGE',
  'POLICY_MANAGE',
  'USER_MANAGE',
  'AUDIT_LOG_VIEW',
] as const
export type Permission = (typeof PERMISSIONS)[number]

export type UserStatus = 'active' | 'invited' | 'suspended' | 'deactivated'
export type CompanyStatus = 'trial' | 'active' | 'suspended'
export type CompanyPlan = 'trial' | 'starter' | 'business' | 'enterprise'

/** Where a widget sits on the dashboard: the top row, the wide main column or the narrow side column. */
export type DashboardArea = 'top' | 'main' | 'side'

/** One widget on a person's dashboard: which one, its area and an optional own title. */
export interface DashboardWidgetPref {
  id: string
  area: DashboardArea
  title?: string | null
}

export interface User {
  id: string
  company_id: string
  email: string
  full_name: string
  role: Role
  status: UserStatus
  email_verified: boolean
  last_login_at: string | null
  created_at: string
  employee_id: string | null
  /** Two-step verification (authenticator app) is on for this account. */
  mfa_enabled: boolean
  /** True once the person has acknowledged that this company device is monitored. */
  monitoring_acknowledged: boolean
  /** Dashboard sections an admin has hidden from this person; the UI omits them from their own view. */
  hidden_sections: string[]
  /** The person's own dashboard arrangement; null means the standard layout. */
  dashboard_layout?: DashboardWidgetPref[] | null
  /** The assigned role's key (built-in or custom); resolve its name from the roles list. */
  role_key: string
}

export interface Company {
  id: string
  name: string
  slug: string
  status: CompanyStatus
  plan: CompanyPlan
  timezone: string
  industry: string | null
  size: string | null
  trial_ends_at: string | null
  created_at: string
  /** ISO weekdays that are working days (Monday = 1 … Sunday = 7). Other days are holidays. */
  work_days: number[]
  /** Holiday dates ("YYYY-MM-DD") on top of the weekly days off. */
  holidays: string[]
  /** Required working minutes per weekday, Monday first (0 = no requirement). Used by the attendance report. */
  required_minutes: number[]
  /** Logged meeting time per person per day that counts without approval, in minutes (0 = always ask). */
  time_claim_auto_minutes: number
  /** Start-of-day check: alert when a computer hasn't reported by the start time plus the grace minutes. */
  start_check_enabled: boolean
  start_check_time: string
  start_check_grace_minutes: number
  /** Customer-facing systems (CRM, ticketing, telephony); foreground time in them is reported as customer time. */
  customer_systems: CustomerSystem[]
  /** Automatic report e-mails (two per working day) and the daily unproductive-time alert. */
  auto_reports: AutoReports
}

export interface AutoReports {
  enabled: boolean
  /** Twice a day (both) or once (one of them). Without the mid-day report, the evening one covers the whole day. */
  midday_enabled: boolean
  evening_enabled: boolean
  /** "HH:MM" (company time zone): the mid-day report covers the day until then. */
  midday_time: string
  /** "HH:MM": the evening report covers the afternoon since the mid-day report, plus the whole day. */
  evening_time: string
  /** Each manager (or team lead) gets one digest for the people who report to them. */
  send_to_managers: boolean
  /** Who receives each person's report and alerts; falls back to the manager, then the team lead. */
  route_by: 'manager' | 'department_head' | 'team_lead'
  /** Extra people (HR, a director): chosen departments/teams (none = everyone) and chosen reports. */
  extra_recipients: ExtraRecipient[]
  /** What the report shows (at least one); the employee's name is always there. */
  sections: ReportSection[]
  /** Write the summary with AI when the server has a key; otherwise from the numbers. */
  ai_summary: boolean
  unproductive_alert_enabled: boolean
  /** The day's total Unproductive time passes `unproductive_alert_minutes` (once a day). */
  unproductive_total_enabled: boolean
  unproductive_alert_minutes: number
  /** One unbroken stretch of Unproductive time reaches `unproductive_continuous_minutes` (once per stretch). */
  unproductive_continuous_enabled: boolean
  unproductive_continuous_minutes: number
  /** Each employee also gets their own report (free summary, never AI). */
  employee_reports_enabled: boolean
  employee_midday: boolean
  employee_evening: boolean
  employee_sections: ReportSection[]
  /** Employees' own summaries written by AI too (needs the server's AI key). */
  employee_ai_summary: boolean
  /** Per-employee exceptions: switched off, or their own content (null = default). */
  employee_settings: { employee_id: string; enabled: boolean; sections: ReportSection[] | null }[]
}

export type ReportSection =
  | 'summary'
  | 'start_time'
  | 'active_idle'
  | 'categories'
  | 'productive_share'
  | 'customer_time'
  | 'top_apps'
  | 'focus'
  | 'required_hours'
  | 'average'
  | 'last_sign_out'
  | 'late_start'
  | 'meetings'
  | 'tasks'
  | 'screenshots'
  | 'highlights'
  | 'action_items'
  | 'overtime'
  | 'week'
  | 'week_compare'
  | 'long_breaks'
  | 'team_totals'

export interface ExtraRecipient {
  email: string
  /** Empty = all departments. */
  department_ids: string[]
  /** Empty = all teams (of the chosen departments). */
  team_ids: string[]
  midday: boolean
  evening: boolean
}

export interface AutoReportOverview {
  emails_today: number
  email_daily_cap: number
  departments: {
    id: string | null
    name: string
    head: { name: string; email: string } | null
    employees: number
    teams: { id: string; name: string; lead: { name: string; email: string } | null; employees: number }[]
  }[]
  employees: {
    id: string
    name: string
    department: string
    team: string
    report_to: { name: string; email: string } | null
    extra_recipients: string[]
    reports_7d: number
    alerts_7d: number
    last_report_at: string | null
  }[]
  not_covered: string[]
  recipients: {
    email: string
    name: string
    sent: number
    failed: number
    over_limit: number
    reports: number
    alerts: number
    last_sent_at: string | null
  }[]
}

export interface UnproductiveAlertRow {
  at: string
  day: string
  employee_id: string
  employee: string
  department: string
  team: string
  /** Manager (or team lead) who was e-mailed. */
  manager: string
  kind: 'total' | 'continuous'
  minutes: number | null
  where: string
  /** "10:05 to 10:27" for a continuous stretch. */
  span: string
}

export interface AutoReportRun {
  day: string
  slot: 'midday' | 'evening'
  status: 'running' | 'done' | 'failed'
  people: number | null
  sent: number | null
  failed: number | null
  ai: number | null
}

export interface AutoReportStatus {
  ai_available: boolean
  ai_model: string
  email_ready: boolean
  runs: AutoReportRun[]
}

export interface CustomerSystem {
  label: string
  kind: 'app' | 'website'
  pattern: string
  /** Departments for grouping and filtering; empty = All departments. Does not affect customer-time crediting. */
  department_ids: string[]
  /** Line of business, for grouping and filtering; null for older systems. */
  service_type?: ServiceType | null
}

export type ServiceType = 'visa' | 'ticketing' | 'insurance' | 'forex'

export interface AgentRelease {
  version: string
  /** Direct link to the signed Windows installer, or null until an admin publishes one. */
  download_url: string | null
  /** The API base to point the agent at for this workspace (e.g. https://app.example.com/api). */
  api_base: string
}

export interface SessionResponse {
  user: User
  company: Company
  permissions: Permission[]
}

export interface AuthResponse extends SessionResponse {
  access_token: string
  token_type: 'bearer'
  expires_in: number
}

/** Sign-in answer for accounts with two-step verification: finish at /auth/mfa/verify. */
export interface MfaChallengeResponse {
  mfa_required: true
  challenge: string
  expires_in: number
}

export const isMfaChallenge = (r: AuthResponse | MfaChallengeResponse): r is MfaChallengeResponse => 'mfa_required' in r

export interface MessageResponse {
  message: string
}

export interface HealthResponse {
  status: 'ok' | 'degraded'
  service: string
  version: string
  environment: string
  timestamp: string
  checks: Record<string, { status: 'ok' | 'unavailable'; latency_ms: number | null }>
}

export interface PermissionInfo {
  key: Permission
  name: string
  description: string
  category: string
}

export interface RoleInfo {
  key: string
  name: string
  description: string
  level: number
  /** The built-in access level this role grants (for built-in roles this equals key). */
  base_level: Role
  is_system: boolean
  permissions: Permission[]
  /** The level's standard permissions (what "Reset" goes back to). */
  default_permissions: Permission[]
  /** A built-in role whose permissions this company changed. */
  customized: boolean
  /** Whether this company may change the role's permissions (never Company Admin). */
  editable: boolean
}

export interface RolesResponse {
  roles: RoleInfo[]
  permissions: PermissionInfo[]
}

export interface ApiErrorBody {
  error: { code: string; message: string; details: unknown }
  request_id: string | null
}

export interface FieldErrorDetail {
  field: string | null
  message: string
  type: string
}

// --------------------------------------------------------------------------- Phase 2: organisation

export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  pages: number
}

export type EmployeeStatus = 'active' | 'on_leave' | 'terminated'
export type EmploymentType = 'full_time' | 'part_time' | 'contractor'
export type AccessState = 'none' | 'invited' | 'active' | 'suspended' | 'deactivated'
export type EmployeeSort = 'full_name' | 'job_title' | 'status' | 'employee_code' | 'hired_on' | 'created_at'

export interface Ref {
  id: string
  name: string
}

export interface EmployeeRef {
  id: string
  full_name: string
  email: string
  job_title: string | null
  status: EmployeeStatus
}

export interface Account {
  user_id: string
  role: Role
  /** The assigned role's key (built-in or custom); resolve its name from the roles list. */
  role_key: string
  status: UserStatus
  email_verified: boolean
  last_login_at: string | null
}

export interface Employee {
  id: string
  full_name: string
  email: string
  employee_code: string | null
  job_title: string | null
  employment_type: EmploymentType
  status: EmployeeStatus
  timezone: string
  location: string | null
  hired_on: string | null
  terminated_at: string | null
  department: Ref | null
  team: Ref | null
  manager: EmployeeRef | null
  account: Account | null
  access: AccessState
  created_at: string
  updated_at: string
}

export interface EmployeeDetail extends Employee {
  direct_reports: EmployeeRef[]
  device_count: number
  permissions: Permission[]
  /** Dashboard sections an admin has hidden from this person (keys from the section catalog). */
  hidden_sections: string[]
}

export interface EmployeeInput {
  full_name?: string
  email?: string
  employee_code?: string | null
  job_title?: string | null
  department_id?: string | null
  team_id?: string | null
  manager_employee_id?: string | null
  employment_type?: EmploymentType
  timezone?: string
  location?: string | null
  hired_on?: string | null
  invite?: boolean
  /** Role key to grant on invite (built-in or custom). */
  role?: string
}

export interface EmployeeListParams {
  search?: string
  status?: EmployeeStatus[]
  department_id?: string
  team_id?: string
  manager_id?: string
  sort?: EmployeeSort
  order?: 'asc' | 'desc'
  page?: number
  page_size?: number
}

export interface PeopleSummary {
  total: number
  by_status: Record<EmployeeStatus, number>
  pending_invitations: number
  departments: { id: string | null; name: string; count: number }[]
  recent: EmployeeRef[]
}

export interface Department {
  id: string
  name: string
  description: string | null
  head: EmployeeRef | null
  employee_count: number
  team_count: number
  created_at: string
}

export interface Team {
  id: string
  name: string
  description: string | null
  department: Ref | null
  lead: EmployeeRef | null
  member_count: number
  created_at: string
}

export type DeviceOs = 'windows' | 'macos' | 'linux'
export type DeviceStatus = 'pending' | 'active' | 'inactive' | 'revoked'

export interface Device {
  id: string
  employee_id: string
  name: string
  hostname: string | null
  os: DeviceOs
  os_version: string | null
  agent_version: string | null
  /** The employee's own choice: record private/incognito windows (null: older agent, not reported). */
  private_browsing?: boolean | null
  status: DeviceStatus
  enrollment_expires_at: string | null
  enrolled_at: string | null
  /** When the set-up e-mail (download link + enrolment code) was last sent. */
  welcome_sent_at?: string | null
  last_seen_at: string | null
  revoked_at: string | null
  created_at: string
}

export interface DeviceRegistered extends Device {
  enrollment_code: string
}

export type UserAdmin = User

export interface InvitationPreview {
  email: string
  full_name: string
  company_name: string
  expires_at: string
}

// --------------------------------------------------------------------------- Phase 5: activity tracking

export type DeviceKind = 'storage' | 'phone' | 'mouse' | 'keyboard' | 'camera' | 'audio'

export interface AllowedDevice {
  key: string
  name: string
  kind: string
}

export interface DeviceConnectionRow {
  id: string
  employee_id: string
  employee: string
  department: string
  team: string
  /** The employee's computer. */
  laptop: string
  device_key: string
  kind: DeviceKind
  name: string
  /** Name with size, volume name and maker, e.g. 'SanDisk Cruzer Blade (32 GB, "DATA")'. */
  title: string
  hardware_id: string | null
  size_bytes: number | null
  connected_at: string
  disconnected_at: string | null
  /** Found when WorkPulse started (plugged in while it wasn't running). */
  at_start: boolean
  allowed: boolean
  file_counts: Record<string, number>
  bytes_to_usb: number
  bytes_from_usb: number
}

export interface UsbFileRow {
  action: 'added' | 'changed' | 'deleted' | 'renamed' | 'copied_to_computer' | 'copied_to_phone' | 'copied_from_phone' | 'more'
  path: string
  size: number | null
  at: string
  previous: string | null
}

export interface AutomationCheckRow {
  id: string
  employee_id: string
  employee: string
  department: string
  team: string
  laptop: string
  kind: 'hardware' | 'software'
  status: 'answered' | 'unanswered' | 'stopped' | 'asking' | 'software'
  started_at: string
  asked_at: string | null
  ended_at: string | null
  minutes: number
  max_span_px: number
  apps: string[]
  /** Minutes counted as idle because the check wasn't answered (0 until it has ended). */
  idle_minutes: number
}

export type AgentVersionStatus = 'latest' | 'waiting' | 'failed' | 'old' | 'manual' | 'unknown'

export interface AgentVersionRow {
  device_id: string
  employee_id: string
  employee: string
  department: string
  computer: string
  version: string | null
  status: AgentVersionStatus
  last_seen_at: string | null
  /** When this computer started reporting its current version (installed or updated). */
  updated_at: string | null
  update_reason: string | null
}

export interface AgentVersions {
  /** The version published for automatic updates, or null when none is published. */
  latest: string | null
  download_url: string | null
  auto_update: boolean
  computers: AgentVersionRow[]
}

export interface ActivityPolicy {
  track_applications: boolean
  /** Off by default; never applied to password managers, private browsing, messaging or e-mail. */
  capture_window_titles: boolean
  /** Domain of the active browser tab only; off by default. */
  track_websites: boolean
  /** Count keyboard/mouse events (how much, never content); off by default. Feeds an engagement signal. */
  track_input_metrics: boolean
  /** Managed mode: continuous tracking; only an administrator can stop the agent or sign it out. */
  managed_monitoring: boolean
  /** Desktop agents install new versions by themselves (verified by fingerprint). On by default. */
  agent_auto_update: boolean
  excluded_apps: string[]
  /** Input made by software (mouse-mover apps, remote control) doesn't count as active (agent 1.0.2+). */
  ignore_software_input: boolean
  /** Ask "Are you still working?" when the mouse moves with no click or typing; report software-only input. */
  detect_automation: boolean
  presence_check_minutes: number
  /** Record devices plugged in (USB drives, phones, mice...). */
  track_devices: boolean
  /** Record names/sizes of files copied to or from USB drives (needs track_devices). */
  track_usb_files: boolean
  device_alert_kinds: DeviceKind[]
  usb_file_alerts: boolean
  allowed_devices: AllowedDevice[]
}

export interface AppUsage {
  app_id: string
  app_name: string
  seconds: number
  active_seconds: number
  employees: number
}

export interface ApplicationUsageReport {
  start: string
  end: string
  timezone: string
  total_seconds: number
  active_seconds: number
  applications: AppUsage[]
}

export interface PresenceCounts {
  online: number
  active: number
  idle: number
  offline: number
}

export interface PresenceRow {
  employee: EmployeeRef
  team: Ref | null
  status: 'active' | 'idle' | 'offline'
  connected: boolean
  since: string | null
  session_started_at: string | null
  current_app: string | null
  device: { id: string; name: string; os: 'windows' | 'macos' | 'linux'; agent_version: string | null; last_seen_at: string | null } | null
}

export interface PresenceOverview {
  employees: PresenceRow[]
  counts: PresenceCounts
  as_of: string
}

export interface WebsiteUsage {
  domain: string
  seconds: number
  active_seconds: number
  employees: number
}

export interface WebsiteUsageReport {
  start: string
  end: string
  timezone: string
  /** False when the workspace does not track websites; the list is then empty. */
  tracking_enabled: boolean
  total_seconds: number
  active_seconds: number
  websites: WebsiteUsage[]
}

export interface AttendanceDay {
  day: string
  /** A weekly day off or a company holiday: nobody is expected, so `away` is 0. */
  holiday: boolean
  present: number
  away: number
}

export interface AttendanceSummary {
  start: string
  end: string
  timezone: string
  expected: number
  days: AttendanceDay[]
}

export interface ActivitySegment {
  app_id: string
  app_name: string
  window_title: string | null
  started_at: string
  ended_at: string
  duration_seconds: number
  active_seconds: number
  activity_level: number
  /** Keyboard/mouse event counts (how many, never what); null when input metrics are off. */
  key_events?: number | null
  mouse_events?: number | null
}

export interface EmployeeActivityDay {
  employee_id: string
  day: string
  timezone: string
  tracked_seconds: number
  active_seconds: number
  applications: AppUsage[]
  segments: ActivitySegment[]
  truncated: boolean
}

// --------------------------------------------------------------------------- Phase 6: screenshot monitoring

export interface ScreenshotPolicy {
  enabled: boolean
  interval_minutes: number
  work_hours_only: boolean
  /** 24-hour "HH:MM", in each employee's own timezone. */
  work_start: string
  work_end: string
  /** ISO weekdays: 1 = Monday … 7 = Sunday. */
  work_days: number[]
  retention_days: number
}

export type ScreenshotMode = 'inherit' | 'enabled' | 'disabled'

export interface EffectiveScreenshotPolicy extends ScreenshotPolicy {
  timezone: string
  source: 'workspace' | 'employee'
}

export interface EmployeeScreenshotSettings {
  employee_id: string
  mode: ScreenshotMode
  interval_minutes: number | null
  effective: EffectiveScreenshotPolicy
}

export interface ScreenshotItem {
  id: string
  employee: EmployeeRef
  captured_at: string
  width: number
  height: number
  /** Short-lived, viewer-bound signed URL. */
  thumbnail_url: string
}

export interface ScreenshotPage {
  items: ScreenshotItem[]
  next_before: string | null
  day: string
  timezone: string
}

export interface ScreenshotDetail extends ScreenshotItem {
  image_url: string
  device_name: string | null
  application: string | null
  size_bytes: number
  expires_at: string
  url_expires_in: number
}

export interface ScreenshotTimeline {
  day: string
  timezone: string
  total: number
  buckets: { hour: number; count: number }[]
  captures: { id: string; captured_at: string }[] | null
}

export type ScreenshotRequestStatus =
  | 'queued'
  | 'preparing'
  | 'packaging'
  | 'ready'
  | 'empty'
  | 'failed'
  | 'expired'

export interface ScreenshotRequest {
  id: string
  employee_id: string
  employee_name: string
  requested_by_name: string
  day: string
  status: ScreenshotRequestStatus
  progress: number
  screenshot_count: number | null
  filename: string | null
  size_bytes: number | null
  error: string | null
  created_at: string
  finished_at: string | null
  expires_at: string | null
  download_url: string | null
}

/** One person on the Screenshots member grid: who they are and whether their agent is online now. */
export interface ScreenshotMember {
  employee: EmployeeRef
  team: Ref | null
  status: 'active' | 'idle' | 'offline'
  connected: boolean
  current_app: string | null
}

export interface MonitoringStatus {
  has_employee_record: boolean
  agent_connected: boolean
  session_active: boolean
  track_applications: boolean
  capture_window_titles: boolean
  screenshots:
    | (Omit<ScreenshotPolicy, 'retention_days'> & {
        retention_days: number
        timezone: string
        in_schedule_now: boolean
        last_captured_at: string | null
      })
    | null
  monitoring_active: boolean
  live_view_enabled: boolean
  live_viewer: string | null
}

// --------------------------------------------------------------------------- Phase 7: live screen viewing

export interface LivePolicy {
  enabled: boolean
  max_session_minutes: number
}

export type LiveStatus = 'requested' | 'connecting' | 'live' | 'interrupted' | 'ended'
export type LiveAvailability = 'available' | 'offline' | 'not_working' | 'in_session' | 'disabled'

export interface LiveDevice {
  id: string
  name: string
  os: 'windows' | 'macos' | 'linux'
  /** The agent's last heartbeat. */
  last_seen_at?: string | null
}

export interface LiveEmployee {
  employee: EmployeeRef
  department: { id: string; name: string } | null
  team: { id: string; name: string } | null
  device: LiveDevice | null
  online: boolean
  presence: 'active' | 'idle' | null
  current_app: string | null
  status_since: string | null
  live_session: { id: string; status: LiveStatus; viewer_name: string; mine: boolean } | null
  availability: LiveAvailability
}

export interface LiveEmployeeList {
  enabled: boolean
  max_session_minutes: number
  employees: LiveEmployee[]
}

export interface LiveSession {
  id: string
  status: LiveStatus
  employee: EmployeeRef
  device: LiveDevice | null
  viewer_name: string
  created_at: string
  connected_at: string | null
  expires_at: string
  ended_at: string | null
  end_reason: string | null
  duration_seconds: number | null
  reconnects: number
  /** How media was negotiated: 'p2p' today; an SFU route can be added server-side. */
  media_route: string
  /** Where the WebRTC connection stands, derived from the status. */
  connection_state: 'waiting_for_peer' | 'negotiating' | 'connected' | 'reconnecting' | 'closed'
}

export type LiveEventType =
  | 'STREAM_REQUESTED'
  | 'STREAM_AUTHORIZED'
  | 'STREAM_CONNECTING'
  | 'STREAM_STARTED'
  | 'STREAM_DISCONNECTED'
  | 'STREAM_RECONNECTED'
  | 'STREAM_STOPPED'
  | 'STREAM_FAILED'

export interface LiveSessionEvent {
  id: string
  event: LiveEventType
  actor_role: string
  actor_id: string | null
  metadata: Record<string, unknown>
  timestamp: string
}

export interface LiveSessionEventList {
  session_id: string
  items: LiveSessionEvent[]
}

// --------------------------------------------------------------------------- Phase 8: productivity intelligence

export type ProductivityCategory = 'productive' | 'neutral' | 'unproductive'
export type UsageCategory = ProductivityCategory | 'unclassified'
export type RuleKind = 'app' | 'website'
export type RuleScope = 'company' | 'role' | 'department' | 'team' | 'profile'

export interface ProductivityRule {
  id: string
  kind: RuleKind
  pattern: string
  category: ProductivityCategory
  scope: RuleScope
  scope_ref: { id: string; name: string } | null
  role: Role | null
  note: string | null
  created_at: string
}

export interface RuleInput {
  kind: RuleKind
  pattern: string
  category: ProductivityCategory
  scope: RuleScope
  scope_id?: string | null
  role?: Role | null
  note?: string | null
}

export interface UnclassifiedItem {
  kind: RuleKind
  key: string
  name: string
  seconds: number
  employees: number
}

export interface ProductivityMetrics {
  work_seconds: number
  active_seconds: number
  idle_seconds: number
  extended_idle_seconds: number
  away_seconds: number
  tracked_seconds: number
  productive_seconds: number
  neutral_seconds: number
  unproductive_seconds: number
  unclassified_seconds: number
  focus_sessions: number
  focus_seconds: number
  longest_focus_seconds: number
  context_switches: number
  task_seconds: number
  tasks_completed: number
  tasks_due_open: number
  /** Foreground time in the company's customer-facing systems (CRM, ticketing, telephony). */
  customer_seconds: number
  /** Keyboard/mouse event counts (how much, never content); 0 unless the workspace tracks input metrics. */
  key_events: number
  mouse_events: number
}

export interface ProductivityScore {
  key: ScoreKey
  label: string
  value: number | null
  status: 'ok' | 'insufficient_data'
  formula: string
  components: { key: string; label: string; seconds: number }[]
  interpretation: string
  reason?: string | null
  coverage?: number | null
}

export type ScoreKey = 'activity_score' | 'productive_share' | 'focus_score' | 'work_utilization'
export type ProductivityScores = Record<ScoreKey, ProductivityScore>

export interface SummaryLine {
  key: string
  label: string
  value: string
  metrics: string[]
}

export interface ProjectSignal {
  id: string
  name: string
  key: string
  color: ProjectColor
  task_seconds: number
  tasks_completed: number
  progress: number
  total_tasks: number
}

export interface WorkProfile {
  id: string
  name: string
  description: string | null
  template: string | null
  members: EmployeeRef[]
  rule_count: number
  app_aware_idle: boolean
  created_at: string
}

export interface TemplateRule {
  kind: RuleKind
  pattern: string
  category: ProductivityCategory
}

export interface ProfileTemplate {
  key: string
  name: string
  description: string
  rules: TemplateRule[]
  /** One WorkPulse ships with: it can be edited and reset, not deleted. */
  built_in: boolean
  /** A built-in template this company has edited. */
  customized: boolean
}

export interface ProductivityGroupRow {
  group: { id: string; name: string } | null
  people: number
  people_with_data: number
  metrics: ProductivityMetrics
  scores: ProductivityScores
  task_completion: number | null
}

export interface ProductivityGroups {
  by: 'department' | 'team'
  start: string
  end: string
  timezone: string
  rows: ProductivityGroupRow[]
  disclaimer: string
}

export interface ProductivityInsight {
  tone: 'positive' | 'info' | 'attention'
  title: string
  detail: string
  metrics: string[]
}

export interface DayProductivity {
  day: string
  /** A weekly day off or a company holiday. */
  holiday?: boolean
  metrics: ProductivityMetrics
  activity_score: number | null
  productive_share: number | null
  focus_score: number | null
  work_utilization: number | null
  /** First and last work-session activity this day (the activity span); null with no sessions. */
  active_from?: string | null
  active_to?: string | null
}

export interface UsageItem {
  kind: RuleKind
  key: string
  name: string
  seconds: number
  category: UsageCategory
  rule_scope: RuleScope | null
  rule_pattern: string | null
}

/** Time per window title inside one application or website ("View more"). */
export interface UsageTitles {
  kind: RuleKind
  key: string
  start: string
  end: string
  /** Whether the workspace records window titles now; titles exist only from when it was switched on. */
  capture_enabled: boolean
  titled_seconds: number
  titles: { title: string; seconds: number }[]
}

export interface FocusSession {
  started_at: string
  ended_at: string
  seconds: number
  productive_seconds: number
  top_apps: string[]
}

interface ProductivityBase {
  start: string
  end: string
  timezone: string
  totals: ProductivityMetrics
  scores: ProductivityScores
  task_completion: {
    available: boolean
    reason: string
    value: number | null
    formula?: string | null
    completed?: number
    due_open?: number
    task_seconds?: number
    interpretation?: string | null
  }
  days: DayProductivity[]
  summary: SummaryLine[]
  projects: ProjectSignal[]
  insights: ProductivityInsight[]
  disclaimer: string
}

export interface EmployeeProductivity extends ProductivityBase {
  employee: EmployeeRef
  work_profile: { id: string; name: string } | null
  usage: UsageItem[]
  focus_sessions: FocusSession[]
}

export interface RowUsage {
  kind: 'app' | 'website'
  name: string
  seconds: number
  category: UsageCategory
}

export interface TeamProductivityRow {
  employee: EmployeeRef
  team: { id: string; name: string } | null
  work_profile: { id: string; name: string } | null
  metrics: ProductivityMetrics
  activity_score: number | null
  productive_share: number | null
  focus_score: number | null
  work_utilization: number | null
  /** The member's top apps/sites by foreground time (most used first). */
  top_usage: RowUsage[]
}

export interface TeamProductivity extends ProductivityBase {
  rows: TeamProductivityRow[]
}

export interface ProductivityTrendPoint {
  start: string
  end: string
  /** Daily trend only: a weekly day off or a company holiday. */
  holiday?: boolean
  productive_share: number | null
  activity_score: number | null
  focus_score: number | null
  work_utilization: number | null
  work_seconds: number
  active_seconds: number
  productive_seconds: number
  classified_seconds: number
  focus_seconds: number
  task_seconds: number
  people: number
}

export interface ProductivityTrend {
  period: 'daily' | 'weekly' | 'monthly'
  timezone: string
  focus_available: boolean
  points: ProductivityTrendPoint[]
}

// --------------------------------------------------------------------------- Phase 9: projects & tasks

export type TaskStatus = 'TODO' | 'IN_PROGRESS' | 'BLOCKED' | 'IN_REVIEW' | 'COMPLETED'
export type TaskPriority = 'low' | 'medium' | 'high' | 'urgent'
export type ProjectColor = 'indigo' | 'blue' | 'teal' | 'green' | 'amber' | 'orange' | 'red' | 'pink' | 'violet' | 'slate'

export interface ProjectStats {
  total: number
  completed: number
  by_status: Record<TaskStatus, number>
  overdue: number
  time_spent_seconds: number
  progress: number
}

export interface Project {
  id: string
  name: string
  key: string
  description: string | null
  color: ProjectColor
  status: 'active' | 'archived'
  owner: EmployeeRef | null
  members: EmployeeRef[]
  due_date: string | null
  stats: ProjectStats
  created_at: string
  can_manage: boolean
  can_manage_tasks: boolean
}

export interface Task {
  id: string
  project_id: string
  project_key: string
  reference: string
  title: string
  description: string | null
  status: TaskStatus
  priority: TaskPriority
  assignees: EmployeeRef[]
  parent_id: string | null
  due_date: string | null
  start_date: string | null
  labels: string[]
  milestone_id: string | null
  overdue: boolean
  rank: number
  estimate_minutes: number | null
  completed_at: string | null
  created_at: string
  updated_at: string
  time_spent_seconds: number
  comment_count: number
  attachment_count: number
  subtask_total: number
  subtask_done: number
  timer_running: boolean
  can_edit: boolean
}

export interface Milestone {
  id: string
  project_id: string
  name: string
  description: string | null
  due_date: string | null
  closed: boolean
  closed_at: string | null
  total: number
  completed: number
  progress: number
  overdue: boolean
  can_manage: boolean
}

export interface LabelCount {
  name: string
  count: number
}

export interface TaskComment {
  id: string
  author: EmployeeRef | null
  body: string
  created_at: string
  edited_at: string | null
  can_edit: boolean
}

export interface TaskActivityItem {
  id: string
  kind: string
  actor: EmployeeRef | null
  data: Record<string, unknown>
  created_at: string
}

export interface TaskAttachment {
  id: string
  filename: string
  content_type: string
  size_bytes: number
  uploaded_by: EmployeeRef | null
  created_at: string
  download_url: string
  can_delete: boolean
}

export interface TimeEntry {
  id: string
  task_id: string
  employee: EmployeeRef | null
  started_at: string
  ended_at: string | null
  seconds: number
  source: 'timer' | 'manual'
  note: string | null
}

export interface TaskDetail extends Task {
  project_name: string
  subtasks: Task[]
  comments: TaskComment[]
  activity: TaskActivityItem[]
  attachments: TaskAttachment[]
  time_entries: TimeEntry[]
}

export interface TimerState {
  running: boolean
  task: Task | null
  started_at: string | null
  elapsed_seconds: number
  today_seconds: number
}

export interface MyWork {
  has_employee_record: boolean
  timer: TimerState
  current_task: Task | null
  today: Task[]
  overdue: Task[]
  upcoming: Task[]
  assigned: Task[]
  recently_completed: Task[]
  counts: Record<string, number>
}

export interface MemberWorkload {
  employee: EmployeeRef
  open_tasks: number
  in_progress: number
  blocked: number
  overdue: number
  completed_in_period: number
  time_spent_seconds: number
}

export interface WorkSummary {
  start: string
  end: string
  timezone: string
  completed: number
  created: number
  open: number
  overdue: number
  on_time_completed: number
  on_time_rate: number | null
  time_spent_seconds: number
  blocked: number
  members: MemberWorkload[]
  projects: Project[]
  blocked_tasks: Task[]
  overdue_tasks: Task[]
}

// --------------------------------------------------------------------------- Phase 13: reports

export type ReportType =
  | 'attendance'
  | 'work_hours'
  | 'activity'
  | 'applications'
  | 'websites'
  | 'screenshots'
  | 'projects'
  | 'tasks'
  | 'productivity'
  | 'customer_time'
  | 'live_sessions'
export type ReportFormat = 'csv' | 'xlsx' | 'pdf'
export type ReportPeriod = 'daily' | 'weekly' | 'monthly' | 'custom'
export type ReportStatus = 'queued' | 'preparing' | 'generating' | 'ready' | 'failed' | 'expired'
export type ReportFilterKey = 'employee' | 'department' | 'team' | 'role' | 'work_profile' | 'project'

export interface ReportTypeInfo {
  key: ReportType
  label: string
  description: string
  filters: ReportFilterKey[]
  allowed: boolean
  requires: string | null
}

export interface ReportFiltersInput {
  employee_ids?: string[]
  department_id?: string | null
  team_id?: string | null
  role?: Role | null
  work_profile_id?: string | null
  project_id?: string | null
}

export interface ReportRequestInput {
  report_type: ReportType
  format: ReportFormat
  period: ReportPeriod
  start: string
  end: string
  filters: ReportFiltersInput
}

export interface ReportPreview {
  title: string
  columns: { key: string; label: string; kind: string }[]
  rows: Record<string, string>[]
  total_rows: number
  people: number
  notes: string[]
}

export interface ReportJob {
  id: string
  report_type: ReportType
  label: string
  format: ReportFormat
  period: ReportPeriod
  start: string
  end: string
  status: ReportStatus
  progress: number
  row_count: number | null
  filename: string | null
  size_bytes: number | null
  error: string | null
  notes: string[]
  created_at: string
  finished_at: string | null
  expires_at: string | null
  download_url: string | null
}

// --------------------------------------------------------------------------- Phase 14: notifications

export type NotificationType =
  | 'employee_offline'
  | 'device_offline'
  | 'extended_idle'
  | 'shift_started'
  | 'shift_ended'
  | 'task_overdue'
  | 'project_deadline'
  | 'live_session_started'
  | 'live_session_ended'
  | 'screenshot_policy'
  | 'time_claim_logged'
  | 'time_claim_reviewed'
  | 'agent_closed'
  | 'agent_protection'
  | 'not_started'
  | 'unproductive_time'
  | 'device_connected'
  | 'usb_files'
  | 'automation_suspected'
  | 'agent_update_failed'
export type NotificationSeverity = 'info' | 'warning' | 'critical'

export interface AppNotification {
  id: string
  type: NotificationType
  severity: NotificationSeverity
  title: string
  body: string
  employee: { id: string; name: string } | null
  link: string | null
  count: number
  read: boolean
  created_at: string
  last_occurred_at: string
}

export interface NotificationPage {
  items: AppNotification[]
  total: number
  unread: number
  page: number
  page_size: number
}

export interface NotificationChannels {
  in_app: boolean
  email: boolean
}

export interface NotificationPreferences {
  throttle_minutes: number
  email_address: string
  channels: { key: string; label: string; available: boolean }[]
  types: {
    type: NotificationType
    label: string
    description: string
    audience: string
    severity: NotificationSeverity
    applies: boolean
    channels: NotificationChannels
  }[]
}

// ----------------------------------------------------------------------------- attendance report
export type AttendanceDayStatus = 'met' | 'short' | 'in_progress' | 'absent' | 'holiday' | 'no_target' | 'upcoming'

export interface AttendanceSession {
  start: string
  end: string
  open: boolean
}

export interface AttendanceReportDay {
  day: string
  holiday: boolean
  status: AttendanceDayStatus
  expected_seconds: number
  /** Active time — what is compared with the required hours. */
  active_seconds: number
  work_seconds: number
  idle_seconds: number
  /** Idle time with a customer system in front, counted as active (already included in active_seconds). */
  customer_seconds: number
  /** Approved meeting / away-from-computer time counted as active (already included in active_seconds). */
  meeting_seconds: number
  first_in: string | null
  last_out: string | null
  sessions: AttendanceSession[]
}

export interface AttendanceReportRow {
  employee: EmployeeRef
  department_id: string | null
  team_id: string | null
  logged_seconds: number
  work_seconds: number
  expected_seconds: number
  holidays: number
  working_days: number
  untracked_days: number
  days_met: number
  /** Past working days that had work but under the requirement. */
  days_short: number
  /** Customer-system idle time counted as active over the range (already included in logged_seconds). */
  customer_seconds: number
  /** Approved meeting / away-from-computer time counted as active (already included in logged_seconds). */
  meeting_seconds: number
  days: AttendanceReportDay[]
}

export interface AttendanceReport {
  start: string
  end: string
  timezone: string
  required_minutes: number[]
  rows: AttendanceReportRow[]
}

export type TimeClaimKind = 'meeting' | 'client_meeting' | 'field_visit' | 'call' | 'other'
export type TimeClaimStatus = 'approved' | 'pending' | 'rejected'

/** Time an employee logged away from the computer (a meeting, client visit or call). Counts in attendance only. */
export interface TimeClaim {
  id: string
  employee: { id: string; name: string }
  day: string
  started_at: string
  ended_at: string
  minutes: number
  kind: TimeClaimKind
  with_whom: string
  note: string | null
  status: TimeClaimStatus
  /** Counted without a review because it was within the daily limit. */
  auto_approved: boolean
  reviewed_by: string | null
  /** The manager who logged it for this person, if any. */
  added_by: string | null
  reviewed_at: string | null
  review_note: string | null
  created_at: string
  can_review: boolean
  can_delete: boolean
  /** The viewer may change it (its manager, or its owner before review). */
  can_edit: boolean
}

export interface TimeClaimTeamResult {
  created: TimeClaim[]
  skipped: { employee: { id: string; name: string }; reason: string }[]
}

export interface TimeClaimPage {
  items: TimeClaim[]
  total: number
  pending_for_me: number
  /** Minutes per person per day that count without approval (0 = every claim needs approval). */
  auto_minutes: number
  timezone: string
}

// ----------------------------------------------------------------------------- Dialync calls integration
// Mirrors app/schemas/dialync.py. Dates are YYYY-MM-DD in the workspace timezone; times are ISO 8601 UTC.

/** GET/PUT/DELETE /integrations/dialync (POLICY_MANAGE). The API key itself is never returned. */
/** The workspace's Dialync status. Read-only: the integration is configured on the server, never in the app, and no
 *  part of its key is ever sent to the browser. */
export interface DialyncConnection {
  /** The server's integration (DIALYNC_API_URL, DIALYNC_API_KEY, DIALYNC_COMPANY_ID) is set up for this workspace. */
  configured: boolean
  /** Configured, and the last sync succeeded. */
  connected: boolean
  /** When the last successful sync finished. */
  last_sync_at: string | null
  /** Why the last sync failed: unauthorized, not_found, invalid_response, unavailable, rate_limited, rejected,
   *  incomplete or internal_error. Null after a successful sync, and when not configured. */
  last_error: string | null
  /** This workspace's id: what DIALYNC_COMPANY_ID is set to, to configure the integration for it. */
  workspace_id: string
}

/** A synced call of an employee. The customer's number is masked to its last four digits. */
export interface DialyncCall {
  id: string
  dialync_call_id: string
  employee_id: string
  employee_name: string | null
  agent_name: string | null
  /** Dialync's call type: incoming, outgoing, missed, rejected, blocked, unknown (or what the phone reported). */
  call_type: string
  /** The call type, except "unanswered" for an outgoing call with no talk time. */
  outcome: string
  started_at: string | null
  duration_seconds: number
  /** 0 for missed, rejected and blocked calls (their duration is ring time), otherwise the duration. */
  talk_seconds: number
  has_recording: boolean
  channel: string
  contact_name: string | null
  is_group: boolean | null
  remote_number_masked: string | null
}

export interface DialyncCallDay {
  employee_id: string
  employee_name: string | null
  day: string
  call_count: number
  talk_seconds: number
  inbound_count: number
  outbound_count: number
  /** Missed or rejected calls. */
  missed_count: number
}

export interface DialyncCallSummary {
  date_from: string
  date_to: string
  /** The workspace timezone the days are cut in. */
  timezone: string
  /** One row per employee and day that had calls; newest day first. */
  rows: DialyncCallDay[]
}

/** no_code: the employee has no employee code. connected: the integration is on and the last sync matched a Dialync
 *  agent to this employee by their current code. not_connected: otherwise. */
export type DialyncEmployeeStateValue = 'no_code' | 'connected' | 'not_connected'

export interface DialyncEmployeeState {
  employee_id: string
  state: DialyncEmployeeStateValue
  /** The workspace connection's last successful sync (null when not connected or never synced). */
  last_sync_at: string | null
}
