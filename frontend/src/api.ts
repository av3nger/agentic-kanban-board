export const API_BASE = import.meta.env.VITE_API_URL ?? 'http://127.0.0.1:8000'

export type WorkItemStatus =
  | 'backlog'
  | 'planning'
  | 'ready'
  | 'in_development'
  | 'agent_review'
  | 'human_review'
  | 'done'
  | 'blocked'
export type CommentAuthorType = 'human' | 'agent' | 'system'
export type EventSeverity = 'info' | 'warning' | 'error' | 'success'
export type AgentType = 'claude' | 'codex' | 'system'
export type AgentRunStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
export type FindingSeverity = 'low' | 'medium' | 'high' | 'critical'
export type FindingStatus = 'open' | 'resolved' | 'dismissed'
export type DecisionType =
  | 'assumption'
  | 'implementation_choice'
  | 'test_choice'
  | 'review_finding'
  | 'unresolved_question'
  | 'human_override'
export type DecisionSource = 'planning' | 'claude' | 'codex' | 'human' | 'system'
export type FileChangeType = 'added' | 'modified' | 'deleted' | 'renamed'

export interface Project {
  id: number
  name: string
  description: string | null
  repo_path: string | null
  base_branch: string | null
  agent_write_access_enabled: boolean
  agent_write_access_approved_at: string | null
  created_at: string
  updated_at: string
}

export interface ProjectSummary extends Project {
  repo_configured: boolean
  active_ticket_count: number
  human_review_count: number
  blocked_count: number
}

export interface WorkItem {
  id: number
  project_id: number
  title: string
  description: string | null
  status: WorkItemStatus
  execution_brief: string | null
  brief_approved_at: string | null
  current_agent_status: string | null
  latest_event_summary: string | null
  review_round: number
  max_review_rounds: number
  branch_name: string | null
  worktree_path: string | null
  created_at: string
  updated_at: string
  comment_count: number
  review_finding_count: number
  blocking_decision_count: number
  open_blocking_finding_count: number
  open_blocking_finding_preview: BlockingFindingPreview[]
  can_resume_workflow: boolean
  pending_human_input: PendingHumanInput | null
}

export interface BlockingFindingPreview {
  id: number
  title: string
  severity: FindingSeverity
  file_path: string | null
  suggested_fix: string | null
}

export interface PendingHumanInput {
  id: number
  type: string
  questions: string[]
  payload_json: Record<string, unknown> | null
  created_at: string
}

export interface DirectoryEntry {
  name: string
  path: string
}

export interface DirectoryListing {
  path: string
  parent_path: string | null
  directories: DirectoryEntry[]
}

export interface TicketComment {
  id: number
  work_item_id: number
  author_type: CommentAuthorType
  body: string
  created_at: string
  updated_at: string
}

export interface AgentEvent {
  id: number
  work_item_id: number
  agent_run_id: number | null
  event_type: string
  severity: EventSeverity
  message: string
  payload_json: Record<string, unknown> | null
  created_at: string
}

export interface AgentRun {
  id: number
  work_item_id: number
  agent_type: AgentType
  status: AgentRunStatus
  input_json: Record<string, unknown> | null
  output_json: Record<string, unknown> | null
  error_text: string | null
  process_pid: number | null
  started_at: string | null
  completed_at: string | null
  created_at: string
  updated_at: string
}

export interface ReviewFinding {
  id: number
  work_item_id: number
  agent_run_id: number | null
  title: string
  description: string
  severity: FindingSeverity
  blocking: boolean
  status: FindingStatus
  file_path: string | null
  line_number: number | null
  suggested_fix: string | null
  created_at: string
  updated_at: string
}

export interface AgentDecision {
  id: number
  work_item_id: number
  agent_run_id: number | null
  decision_type: DecisionType
  summary: string
  rationale: string | null
  source: DecisionSource
  blocking: boolean
  created_at: string
  updated_at: string
}

export interface FileChange {
  id: number
  work_item_id: number
  agent_run_id: number | null
  file_path: string
  change_type: FileChangeType
  diff_summary: string | null
  created_at: string
  updated_at: string
}

export interface WorkflowMetrics {
  work_item_id: number
  agent_run_count: number
  agent_runtime_seconds: number
  agent_runtime_seconds_by_type: Record<AgentType, number>
  event_count: number
  raw_output_event_count: number
}

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (!headers.has('Content-Type') && options.body) {
    headers.set('Content-Type', 'application/json')
  }
  const response = await fetch(`${API_BASE}${path}`, { ...options, headers })
  if (!response.ok) {
    let message = response.statusText
    try {
      const data = (await response.json()) as { detail?: unknown }
      message = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    } catch {
      message = await response.text()
    }
    throw new ApiError(response.status, message || 'Request failed')
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export const api = {
  listDirectories: (path?: string | null) => {
    const query = path ? `?path=${encodeURIComponent(path)}` : ''
    return request<DirectoryListing>(`/filesystem/directories${query}`)
  },
  listProjects: () => request<ProjectSummary[]>('/projects'),
  createProject: (payload: Partial<Project>) =>
    request<Project>('/projects', { method: 'POST', body: JSON.stringify(payload) }),
  getProject: (projectId: number) => request<Project>(`/projects/${projectId}`),
  listProjectBranches: (projectId: number) => request<{ branches: string[] }>(`/projects/${projectId}/branches`),
  updateProject: (projectId: number, payload: Partial<Project>) =>
    request<Project>(`/projects/${projectId}`, { method: 'PATCH', body: JSON.stringify(payload) }),

  listWorkItems: (projectId: number) => request<WorkItem[]>(`/projects/${projectId}/work-items`),
  createWorkItem: (projectId: number, payload: Partial<WorkItem>) =>
    request<WorkItem>(`/projects/${projectId}/work-items`, { method: 'POST', body: JSON.stringify(payload) }),
  getWorkItem: (workItemId: number) => request<WorkItem>(`/work-items/${workItemId}`),
  updateWorkItem: (workItemId: number, payload: Partial<WorkItem>) =>
    request<WorkItem>(`/work-items/${workItemId}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  moveWorkItem: (workItemId: number, status: WorkItemStatus) =>
    request<WorkItem>(`/work-items/${workItemId}/move`, {
      method: 'POST',
      body: JSON.stringify({ status }),
    }),
  approveBrief: (workItemId: number) =>
    request<WorkItem>(`/work-items/${workItemId}/approve-brief`, { method: 'POST' }),
  startImplementation: (workItemId: number) =>
    request<{ work_item: WorkItem; message: string }>(`/work-items/${workItemId}/start-implementation`, {
      method: 'POST',
    }),
  resumeWorkflow: (workItemId: number) =>
    request<{ work_item: WorkItem; message: string }>(`/work-items/${workItemId}/resume-workflow`, {
      method: 'POST',
    }),
  approveDone: (workItemId: number, comment?: string) =>
    request<WorkItem>(`/work-items/${workItemId}/approve-done`, {
      method: 'POST',
      body: JSON.stringify({ comment: comment || null }),
    }),
  reject: (workItemId: number, comment: string) =>
    request<WorkItem>(`/work-items/${workItemId}/reject`, {
      method: 'POST',
      body: JSON.stringify({ comment }),
    }),
  answerQuestions: (workItemId: number, answer: string) =>
    request<WorkItem>(`/work-items/${workItemId}/answer-questions`, {
      method: 'POST',
      body: JSON.stringify({ answer }),
    }),
  grantPermissions: (workItemId: number) =>
    request<WorkItem>(`/work-items/${workItemId}/grant-permissions`, { method: 'POST' }),
  resetAgenticWork: (workItemId: number) =>
    request<WorkItem>(`/work-items/${workItemId}/reset-agentic-work`, { method: 'POST' }),

  listComments: (workItemId: number) => request<TicketComment[]>(`/work-items/${workItemId}/comments`),
  addComment: (workItemId: number, body: string, author_type: CommentAuthorType = 'human') =>
    request<TicketComment>(`/work-items/${workItemId}/comments`, {
      method: 'POST',
      body: JSON.stringify({ body, author_type }),
    }),

  listEvents: (workItemId: number) => request<AgentEvent[]>(`/work-items/${workItemId}/events`),
  listReviewFindings: (workItemId: number) =>
    request<ReviewFinding[]>(`/work-items/${workItemId}/review-findings`),
  resolveFinding: (findingId: number) =>
    request<ReviewFinding>(`/review-findings/${findingId}/resolve`, { method: 'POST' }),
  dismissFinding: (findingId: number) =>
    request<ReviewFinding>(`/review-findings/${findingId}/dismiss`, { method: 'POST' }),
  listDecisions: (workItemId: number) => request<AgentDecision[]>(`/work-items/${workItemId}/decisions`),
  listAgentRuns: (workItemId: number) => request<AgentRun[]>(`/work-items/${workItemId}/agent-runs`),
  getWorkflowMetrics: (workItemId: number) =>
    request<WorkflowMetrics>(`/work-items/${workItemId}/workflow-metrics`),
  cancelRun: (agentRunId: number) =>
    request<AgentRun>(`/agent-runs/${agentRunId}/cancel`, { method: 'POST' }),
  listFileChanges: (workItemId: number) => request<FileChange[]>(`/work-items/${workItemId}/file-changes`),
}
