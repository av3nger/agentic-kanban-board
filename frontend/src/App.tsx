import { useEffect, useMemo, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronUp, Folder, MessageCircle, Scale, TriangleAlert } from 'lucide-react'
import { toast } from 'sonner'

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import {
  Select as UISelect,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { Toaster } from '@/components/ui/sonner'

import {
  API_BASE,
  AgentEvent,
  AgentDecision,
  AgentRun,
  FileChange,
  Project,
  ProjectSummary,
  ReviewFinding,
  TicketComment,
  WorkItem,
  WorkItemStatus,
  api,
} from './api'

type BoardColumnId = 'backlog' | 'development' | 'review' | 'done'

const COLUMNS: Array<{ id: BoardColumnId; label: string; dot: string; empty: string }> = [
  { id: 'backlog', label: 'Backlog', dot: '#9ca3af', empty: 'Plan and approve work here' },
  { id: 'development', label: 'Development', dot: '#3b82f6', empty: 'Agents plan, build, review, and adjust here' },
  { id: 'review', label: 'Review', dot: '#8b5cf6', empty: 'Ready for human approval' },
  { id: 'done', label: 'Done', dot: '#14b8a6', empty: 'Human-approved work' },
]

const POST_DEVELOPMENT_REVISION_LIMIT = 2

const EXECUTION_NODE_METADATA: Record<string, { label: string; description: string }> = {
  cto_decision: { label: 'Route Decision', description: 'Workflow router chooses the next action' },
  guardrails: { label: 'Guardrails', description: 'Backend validates safety and workflow constraints' },
  prepare_worktree: { label: 'Prepare Worktree', description: 'Create isolated branch and checkout' },
  claude_plan: { label: 'Plan', description: 'Claude proposes approach, risks, files, and questions' },
  codex_plan_review: { label: 'Plan Review', description: 'Codex critiques the plan before code changes' },
  questions: { label: 'Questions', description: 'Pause if agents need human input' },
  claude_development: { label: 'Develop', description: 'Claude implements or revises the change' },
  review_response: { label: 'Review Response', description: 'Claude evaluates reviewer feedback, up to two passes' },
  collect_file_changes: { label: 'Collect Files', description: 'Record changed files after implementation' },
  agent_review: { label: 'Agent Review', description: 'Codex reviews the implementation' },
  route_review: { label: 'Route Review', description: 'Route review outcome to adjust, block, or human review' },
  adjust: { label: 'Adjust', description: 'Legacy review-fix phase' },
  human_review: { label: 'Human Review', description: 'Waiting on final operator decision' },
}

type ExecutionNodeStatus = 'running' | 'success' | 'error' | 'skipped'
type ExecutionPayloadStatus = ExecutionNodeStatus | 'output'

interface ExecutionTraceStep {
  key: string
  nodeId: string
  agentRunId: number | null
  label: string
  description: string
  attemptNumber: number
  status: ExecutionNodeStatus
  message: string
  output: string[]
  artifact: ExecutionArtifact | null
  routeNotes: string[]
  repeatCount: number
  startedAt: string | null
  completedAt: string | null
}

interface ExecutionArtifact {
  type: string
  data: Record<string, unknown>
  text: string
}

type TaskTone = 'ready' | 'running' | 'review' | 'blocked' | 'success' | 'warning' | 'idle'
type ArtifactStatus = ExecutionNodeStatus | 'pending' | 'attention'

interface TaskPhase {
  label: string
  detail: string
  tone: TaskTone
}

interface TranscriptItem {
  key: string
  speaker: string
  body: string
  time: string
  tone: string
}

const STATUS_LABELS: Record<WorkItemStatus, string> = {
  backlog: 'Backlog',
  planning: 'Planning',
  ready: 'Ready',
  in_development: 'Development',
  agent_review: 'Agent Review',
  human_review: 'Review',
  done: 'Done',
  blocked: 'Development Blocked',
}

function visibleColumnForStatus(status: WorkItemStatus): BoardColumnId {
  if (status === 'human_review') return 'review'
  if (status === 'done') return 'done'
  if (status === 'in_development' || status === 'agent_review' || status === 'blocked') return 'development'
  return 'backlog'
}

type View = 'projects' | 'settings' | 'board' | 'ticket'

interface PersistedNavigationState {
  view: View
  selectedProjectId: number | null
  selectedTicketId: number | null
}

const NAVIGATION_STATE_KEY = 'kanban:navigation-state'
const DEFAULT_NAVIGATION_STATE: PersistedNavigationState = {
  view: 'projects',
  selectedProjectId: null,
  selectedTicketId: null,
}

function isView(value: unknown): value is View {
  return value === 'projects' || value === 'settings' || value === 'board' || value === 'ticket'
}

function optionalPositiveInteger(value: unknown) {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null
}

function positiveIntegerFromRoute(value: string | undefined) {
  if (!value) return null
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

function normalizeNavigationState(state: PersistedNavigationState): PersistedNavigationState {
  if (state.view === 'projects') {
    return { view: 'projects', selectedProjectId: state.selectedProjectId, selectedTicketId: null }
  }
  if (!state.selectedProjectId) {
    return { ...DEFAULT_NAVIGATION_STATE }
  }
  if (state.view === 'ticket') {
    if (!state.selectedTicketId) {
      return { view: 'board', selectedProjectId: state.selectedProjectId, selectedTicketId: null }
    }
    return state
  }
  return { ...state, selectedTicketId: null }
}

function readHashNavigationState(): PersistedNavigationState | null {
  if (typeof window === 'undefined') return null
  const segments = window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  if (segments.length === 0) return null
  if (segments[0] === 'projects') {
    const persisted = readNavigationState()
    return { view: 'projects', selectedProjectId: persisted.selectedProjectId, selectedTicketId: null }
  }
  if (segments[0] !== 'project') return null

  const selectedProjectId = positiveIntegerFromRoute(segments[1])
  if (!selectedProjectId) return null
  const route = segments[2]
  if (route === 'settings') return { view: 'settings', selectedProjectId, selectedTicketId: null }
  if (route === 'ticket') {
    const selectedTicketId = positiveIntegerFromRoute(segments[3])
    if (!selectedTicketId) return null
    return { view: 'ticket', selectedProjectId, selectedTicketId }
  }
  return { view: 'board', selectedProjectId, selectedTicketId: null }
}

function routeForNavigationState(state: PersistedNavigationState) {
  const normalized = normalizeNavigationState(state)
  if (normalized.view === 'projects' || !normalized.selectedProjectId) return '#/projects'
  if (normalized.view === 'settings') return `#/project/${normalized.selectedProjectId}/settings`
  if (normalized.view === 'ticket' && normalized.selectedTicketId) {
    return `#/project/${normalized.selectedProjectId}/ticket/${normalized.selectedTicketId}`
  }
  return `#/project/${normalized.selectedProjectId}/board`
}

function readNavigationState(): PersistedNavigationState {
  if (typeof window === 'undefined') return DEFAULT_NAVIGATION_STATE
  try {
    const stored = window.localStorage.getItem(NAVIGATION_STATE_KEY)
    if (!stored) return DEFAULT_NAVIGATION_STATE
    const parsed = JSON.parse(stored) as Partial<PersistedNavigationState>
    const selectedTicketId = optionalPositiveInteger(parsed.selectedTicketId)
    const view = isView(parsed.view) ? parsed.view : DEFAULT_NAVIGATION_STATE.view
    return normalizeNavigationState({
      view: view === 'ticket' && !selectedTicketId ? 'board' : view,
      selectedProjectId: optionalPositiveInteger(parsed.selectedProjectId),
      selectedTicketId,
    })
  } catch {
    return DEFAULT_NAVIGATION_STATE
  }
}

function readInitialNavigationState() {
  return readHashNavigationState() ?? readNavigationState()
}

function writeNavigationState(state: PersistedNavigationState) {
  if (typeof window === 'undefined') return
  window.localStorage.setItem(NAVIGATION_STATE_KEY, JSON.stringify(state))
}

function formatDate(value?: string | null) {
  if (!value) return 'Not set'
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(new Date(value))
}

function useFlash() {
  function flash(next: string) {
    toast(next)
  }
  return { flash }
}

function invalidateTicket(queryClient: ReturnType<typeof useQueryClient>, workItemId?: number, projectId?: number) {
  if (projectId) queryClient.invalidateQueries({ queryKey: ['work-items', projectId] })
  if (workItemId) {
    queryClient.invalidateQueries({ queryKey: ['work-item', workItemId] })
    queryClient.invalidateQueries({ queryKey: ['comments', workItemId] })
    queryClient.invalidateQueries({ queryKey: ['events', workItemId] })
    queryClient.invalidateQueries({ queryKey: ['findings', workItemId] })
    queryClient.invalidateQueries({ queryKey: ['decisions', workItemId] })
    queryClient.invalidateQueries({ queryKey: ['runs', workItemId] })
    queryClient.invalidateQueries({ queryKey: ['files', workItemId] })
  }
  queryClient.invalidateQueries({ queryKey: ['projects'] })
}

function App() {
  const queryClient = useQueryClient()
  const { flash } = useFlash()
  const [initialNavigationState] = useState(readInitialNavigationState)
  const [view, setView] = useState<View>(initialNavigationState.view)
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(initialNavigationState.selectedProjectId)
  const [selectedTicketId, setSelectedTicketId] = useState<number | null>(initialNavigationState.selectedTicketId)

  const projectsQuery = useQuery({ queryKey: ['projects'], queryFn: api.listProjects })
  const projects = projectsQuery.data ?? []

  function applyNavigationState(nextState: PersistedNavigationState) {
    const normalized = normalizeNavigationState(nextState)
    setView(normalized.view)
    setSelectedProjectId(normalized.selectedProjectId)
    setSelectedTicketId(normalized.selectedTicketId)
  }

  function navigate(nextState: PersistedNavigationState) {
    const normalized = normalizeNavigationState(nextState)
    const route = routeForNavigationState(normalized)
    if (typeof window !== 'undefined' && window.location.hash !== route) {
      window.history.pushState(null, '', route)
    }
    applyNavigationState(normalized)
  }

  function navigateToView(nextView: View) {
    if (nextView === 'projects') {
      navigate({ view: 'projects', selectedProjectId, selectedTicketId: null })
      return
    }
    if (!selectedProjectId) return
    navigate({ view: nextView, selectedProjectId, selectedTicketId: nextView === 'ticket' ? selectedTicketId : null })
  }

  useEffect(() => {
    const state = normalizeNavigationState({ view, selectedProjectId, selectedTicketId })
    writeNavigationState(state)
    if (typeof window !== 'undefined') {
      const route = routeForNavigationState(state)
      if (window.location.hash !== route) window.history.replaceState(null, '', route)
    }
  }, [selectedProjectId, selectedTicketId, view])

  useEffect(() => {
    function handleBrowserNavigation() {
      const nextState = readHashNavigationState()
      if (nextState) applyNavigationState(nextState)
    }

    if (!readHashNavigationState() && typeof window !== 'undefined') {
      window.history.replaceState(null, '', routeForNavigationState(initialNavigationState))
    }
    window.addEventListener('popstate', handleBrowserNavigation)
    window.addEventListener('hashchange', handleBrowserNavigation)
    return () => {
      window.removeEventListener('popstate', handleBrowserNavigation)
      window.removeEventListener('hashchange', handleBrowserNavigation)
    }
  }, [initialNavigationState])

  useEffect(() => {
    if (projectsQuery.isLoading) return
    if (projects.length === 0) {
      if (selectedProjectId !== null) setSelectedProjectId(null)
      if (view !== 'projects') setView('projects')
      return
    }
    if (selectedProjectId === null) {
      setSelectedProjectId(projects[0].id)
    }
  }, [projects, projectsQuery.isLoading, selectedProjectId, view])

  const selectedProject = projects.find((project) => project.id === selectedProjectId) ?? null

  function openTicket(ticketId: number) {
    navigate({ view: 'ticket', selectedProjectId, selectedTicketId: ticketId })
  }

  return (
    <div className="app-shell">
      <Sidebar
        projects={projects}
        selectedProjectId={selectedProjectId}
        view={view}
        onSelectProject={(projectId) => {
          navigate({ view: 'board', selectedProjectId: projectId, selectedTicketId: null })
        }}
        onNavigate={navigateToView}
      />
      <main className="main">
        <Topbar selectedProject={selectedProject} showProjectContext={view !== 'projects'} />
        <div className="content">
          {view === 'projects' && (
            <ProjectList
              projects={projects}
              loading={projectsQuery.isLoading}
              onOpen={(projectId) => {
                navigate({ view: 'board', selectedProjectId: projectId, selectedTicketId: null })
              }}
              onCreated={(project) => {
                queryClient.setQueryData<ProjectSummary[]>(['projects'], (current = []) => {
                  if (current.some((item) => item.id === project.id)) return current
                  return [
                    {
                      ...project,
                      repo_configured: Boolean(project.repo_path),
                      active_ticket_count: 0,
                      human_review_count: 0,
                      blocked_count: 0,
                    },
                    ...current,
                  ]
                })
                navigate({ view: 'settings', selectedProjectId: project.id, selectedTicketId: null })
                queryClient.invalidateQueries({ queryKey: ['projects'] })
                flash('Project created')
              }}
            />
          )}
          {view === 'settings' && selectedProjectId && (
            <ProjectSettings
              projectId={selectedProjectId}
              onSaved={() => {
                queryClient.invalidateQueries({ queryKey: ['projects'] })
                flash('Project settings saved')
              }}
            />
          )}
          {view === 'board' && selectedProjectId && (
            <Board
              project={selectedProject}
              projectId={selectedProjectId}
              onOpenTicket={openTicket}
              onChanged={(ticketId) => {
                invalidateTicket(queryClient, ticketId, selectedProjectId)
                flash('Board updated')
              }}
              onError={flash}
            />
          )}
          {view === 'ticket' && selectedTicketId && (
            <TicketDetail
              workItemId={selectedTicketId}
              onBack={() => navigate({ view: 'board', selectedProjectId, selectedTicketId: null })}
              onProjectResolved={(projectId) => {
                if (projectId !== selectedProjectId) setSelectedProjectId(projectId)
              }}
              onChanged={(ticket) => {
                invalidateTicket(queryClient, ticket.id, ticket.project_id)
                flash('Ticket updated')
              }}
              onError={flash}
            />
          )}
          {view !== 'projects' && !selectedProjectId && <EmptyState title="No project selected" body="Create a project to start configuring repo settings and tickets." />}
        </div>
      </main>
      <Toaster position="bottom-center" />
    </div>
  )
}

function Sidebar({
  projects,
  selectedProjectId,
  view,
  onSelectProject,
  onNavigate,
}: {
  projects: ProjectSummary[]
  selectedProjectId: number | null
  view: View
  onSelectProject: (projectId: number) => void
  onNavigate: (view: View) => void
}) {
  return (
    <aside className="sidebar">
      <button className="brand" onClick={() => onNavigate('projects')}>
        <span className="brand-mark">AP</span>
        <span>
          <span className="brand-name">Agentic Board</span>
          <span className="brand-sub">local control loop</span>
        </span>
      </button>
      <nav className="nav">
        <button className={`nav-item ${view === 'projects' ? 'nav-item--active' : ''}`} onClick={() => onNavigate('projects')}>
          Projects
        </button>
        <button className={`nav-item ${view === 'board' ? 'nav-item--active' : ''}`} onClick={() => onNavigate('board')} disabled={!selectedProjectId}>
          Board
        </button>
        <button className={`nav-item ${view === 'settings' ? 'nav-item--active' : ''}`} onClick={() => onNavigate('settings')} disabled={!selectedProjectId}>
          Settings
        </button>
      </nav>
      <div className="sidebar-section">
        <div className="sidebar-label">Projects</div>
        <div className="project-switcher">
          {projects.map((project) => (
            <button
              key={project.id}
              className={`project-pill ${project.id === selectedProjectId ? 'project-pill--active' : ''}`}
              onClick={() => onSelectProject(project.id)}
            >
              <span>{project.name}</span>
              <small>{project.repo_configured ? 'repo ready' : 'repo missing'}</small>
            </button>
          ))}
          {projects.length === 0 && <div className="muted-box">No projects yet</div>}
        </div>
      </div>
      <div className="sidebar-footer">
        <span className="status-dot" />
        Local mode
      </div>
    </aside>
  )
}

function Topbar({ selectedProject, showProjectContext }: { selectedProject: ProjectSummary | null; showProjectContext: boolean }) {
  return (
    <header className="topbar">
      <div className="search-shell">
        <span className="search-icon">⌘</span>
        <Input readOnly value={selectedProject ? selectedProject.name : 'Create or select a project'} />
      </div>
      {showProjectContext && selectedProject && (
        <div className="topbar-right">
          <span className={`repo-chip ${selectedProject.repo_configured ? 'repo-chip--ready' : ''}`}>
            {selectedProject.repo_configured ? 'Repo configured' : 'Repo not configured'}
          </span>
          <span className="workspace-chip">LOCAL</span>
        </div>
      )}
    </header>
  )
}

function ProjectList({
  projects,
  loading,
  onOpen,
  onCreated,
}: {
  projects: ProjectSummary[]
  loading: boolean
  onOpen: (projectId: number) => void
  onCreated: (project: Project) => void
}) {
  const [name, setName] = useState('')
  const createMutation = useMutation({ mutationFn: api.createProject, onSuccess: onCreated })

  function submit(event: FormEvent) {
    event.preventDefault()
    createMutation.mutate({ name })
    setName('')
  }

  return (
    <section>
      <PageHead
        title="Projects"
        subtitle="Configure a repository once, then run tickets through Claude, Codex, and human approval."
        action={<span className="status-chip"><span className="status-chip__dot" />Agents controlled locally</span>}
      />
      <div className="split-layout">
        <form className="panel form-panel" onSubmit={submit}>
          <h2>Create Project</h2>
          <label>
            Name
            <Input value={name} onChange={(event) => setName(event.target.value)} placeholder="Internal app" required />
          </label>
          <Button type="submit" disabled={createMutation.isPending || !name.trim()}>
            Create Project
          </Button>
          {createMutation.error && <p className="error-text">{createMutation.error.message}</p>}
        </form>
        <div className="project-grid">
          {loading && <SkeletonCard />}
          {projects.map((project) => (
            <button className="project-card" key={project.id} onClick={() => onOpen(project.id)}>
              <div className="project-card__head">
                <span className="ticket-id">PRJ-{project.id}</span>
                <span className={`repo-chip ${project.repo_configured ? 'repo-chip--ready' : ''}`}>
                  {project.repo_configured ? 'ready' : 'settings'}
                </span>
              </div>
              <h3>{project.name}</h3>
              <p>{project.description || 'No description yet.'}</p>
              <div className="metric-row">
                <Metric label="Active" value={project.active_ticket_count} />
                <Metric label="Human Review" value={project.human_review_count} />
                <Metric label="Blocked" value={project.blocked_count} />
              </div>
            </button>
          ))}
          {!loading && projects.length === 0 && <EmptyState title="No projects" body="Create your first project and point it at a local git repository." />}
        </div>
      </div>
    </section>
  )
}

function ProjectSettings({ projectId, onSaved }: { projectId: number; onSaved: () => void }) {
  const queryClient = useQueryClient()
  const projectQuery = useQuery({ queryKey: ['project', projectId], queryFn: () => api.getProject(projectId) })
  const project = projectQuery.data
  const branchesQuery = useQuery({
    queryKey: ['project-branches', projectId, project?.repo_path],
    queryFn: () => api.listProjectBranches(projectId),
    enabled: Boolean(project?.repo_path),
  })
  const [form, setForm] = useState<Partial<Project>>({})
  const updateMutation = useMutation({
    mutationFn: (payload: Partial<Project>) => api.updateProject(projectId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      queryClient.invalidateQueries({ queryKey: ['project-branches', projectId] })
      onSaved()
    },
  })

  useEffect(() => {
    if (project) setForm(project)
  }, [project])

  function setField<K extends keyof Project>(key: K, value: Project[K]) {
    setForm((current) => ({ ...current, [key]: value }))
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    updateMutation.mutate(form)
  }

  if (projectQuery.isLoading) return <SkeletonCard />
  if (!project) return <EmptyState title="Project not found" body="Select another project from the sidebar." />

  const branchOptions = branchesQuery.data?.branches ?? []
  const repoPathChanged = (form.repo_path ?? '') !== (project.repo_path ?? '')
  const branchSelectDisabled = !project.repo_path || repoPathChanged || branchesQuery.isLoading || branchOptions.length === 0
  const selectedBranchMissing = form.base_branch && !branchOptions.includes(form.base_branch)

  return (
    <section>
      <PageHead title="Project Settings" subtitle="Repository isolation and base branch for agent runs." />
      <form className="panel settings-form" onSubmit={submit}>
        <div className="settings-section">
          <div className="settings-field">
            <label className="settings-label" htmlFor="project-name">Name</label>
            <Input id="project-name" value={form.name ?? ''} onChange={(event) => setField('name', event.target.value)} required />
          </div>
          <div className="settings-field">
            <label className="settings-label" htmlFor="project-description">Description</label>
            <Textarea id="project-description" value={form.description ?? ''} onChange={(event) => setField('description', event.target.value)} rows={3} />
          </div>
        </div>

        <div className="settings-section repo-settings">
          <div className="settings-field settings-field--wide">
            <label className="settings-label" htmlFor="project-repo-path">Repository Directory</label>
            <div className="repo-path-picker">
              <Input id="project-repo-path" value={form.repo_path ?? ''} readOnly placeholder="Select a local repository directory" />
              <DirectoryPicker
                value={form.repo_path ?? null}
                onChange={(path) => setForm((current) => ({ ...current, repo_path: path, base_branch: null, agent_write_access_enabled: false }))}
              />
            </div>
            <p className="field-hint">Browse to the local git repository root. Save settings before loading branches from a newly selected path.</p>
          </div>

          <div className="settings-field settings-field--wide">
            <label className="settings-label">Base Branch</label>
            <div className="branch-picker-row">
              <UISelect value={form.base_branch ?? ''} onValueChange={(value) => setField('base_branch', value)} disabled={branchSelectDisabled}>
                <SelectTrigger>
                  <SelectValue placeholder={project.repo_path ? 'Select a branch' : 'Save repo path first'} />
                </SelectTrigger>
                <SelectContent>
                  {selectedBranchMissing && <SelectItem value={form.base_branch ?? ''}>{form.base_branch}</SelectItem>}
                  {branchOptions.map((branch) => (
                    <SelectItem value={branch} key={branch}>{branch}</SelectItem>
                  ))}
                </SelectContent>
              </UISelect>
              <Button variant="outline" type="button" disabled={!project.repo_path || repoPathChanged || branchesQuery.isFetching} onClick={() => branchesQuery.refetch()}>
                {branchesQuery.isFetching ? 'Loading' : 'Refresh'}
              </Button>
            </div>
            {repoPathChanged && <p className="field-hint">Save settings to load branches from the new repo path.</p>}
            {branchesQuery.error && <p className="error-text">{branchesQuery.error.message}</p>}
          </div>
        </div>

        <div className="settings-section permission-settings">
          <div className="settings-field settings-field--wide">
            <label className="settings-check">
              <input
                type="checkbox"
                checked={Boolean(form.agent_write_access_enabled)}
                onChange={(event) => setField('agent_write_access_enabled', event.target.checked)}
              />
              <span>
                Allow Claude to edit isolated worktrees for this project
                <small>Claude can write inside generated worktrees under ~/.agentic-project-board, not your main repository checkout.</small>
              </span>
            </label>
            <p className="field-hint">
              Required before implementation can run. Planning remains read-only/plan mode, and Codex review stays read-only.
              {project.agent_write_access_approved_at ? ` Approved ${formatDate(project.agent_write_access_approved_at)}.` : ''}
            </p>
          </div>
        </div>

        <div className="settings-actions">
          <Button type="submit" disabled={updateMutation.isPending}>Save Settings</Button>
        </div>
        {updateMutation.error && <p className="error-text">{updateMutation.error.message}</p>}
      </form>
    </section>
  )
}

function DirectoryPicker({ value, onChange }: { value: string | null; onChange: (path: string) => void }) {
  const [open, setOpen] = useState(false)
  const [browsePath, setBrowsePath] = useState<string | null>(value)
  const directoriesQuery = useQuery({
    queryKey: ['filesystem-directories', browsePath ?? 'home'],
    queryFn: () => api.listDirectories(browsePath),
    enabled: open,
  })
  const listing = directoriesQuery.data

  useEffect(() => {
    if (open) setBrowsePath(value)
  }, [open, value])

  function choose(path: string) {
    onChange(path)
    setOpen(false)
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" type="button">Browse</Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Select Repository Directory</DialogTitle>
          <DialogDescription>Choose the local git repository root for this project.</DialogDescription>
        </DialogHeader>
        <div className="directory-browser">
          <div className="directory-browser__toolbar">
            <Button
              variant="outline"
              type="button"
              disabled={!listing?.parent_path || directoriesQuery.isFetching}
              onClick={() => setBrowsePath(listing?.parent_path ?? null)}
            >
              <ChevronUp className="size-4" />
              Up
            </Button>
            <code>{listing?.path ?? browsePath ?? 'Home'}</code>
          </div>
          {directoriesQuery.error && <p className="error-text">{directoriesQuery.error.message}</p>}
          {directoriesQuery.isLoading && <Skeleton className="directory-browser__skeleton" />}
          {listing && (
            <div className="directory-browser__list">
              {listing.directories.map((directory) => (
                <button
                  className="directory-row"
                  key={directory.path}
                  type="button"
                  onClick={() => setBrowsePath(directory.path)}
                >
                  <Folder className="size-4" />
                  <span>{directory.name}</span>
                  <small>{directory.path}</small>
                </button>
              ))}
              {listing.directories.length === 0 && <div className="empty">No child directories</div>}
            </div>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" type="button" onClick={() => setOpen(false)}>Cancel</Button>
          <Button type="button" disabled={!listing?.path} onClick={() => listing?.path && choose(listing.path)}>
            Use This Directory
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function Board({
  project,
  projectId,
  onOpenTicket,
  onChanged,
  onError,
}: {
  project: ProjectSummary | null
  projectId: number
  onOpenTicket: (ticketId: number) => void
  onChanged: (ticketId: number) => void
  onError: (message: string) => void
}) {
  const [draggingId, setDraggingId] = useState<number | null>(null)
  const [dragOver, setDragOver] = useState<BoardColumnId | null>(null)
  useProjectSse(projectId, onError)
  const itemsQuery = useQuery({ queryKey: ['work-items', projectId], queryFn: () => api.listWorkItems(projectId) })
  const items = itemsQuery.data ?? []
  const moveMutation = useMutation({ mutationFn: ({ id, status }: { id: number; status: WorkItemStatus }) => api.moveWorkItem(id, status) })
  const startMutation = useMutation({ mutationFn: api.startImplementation })
  const resumeMutation = useMutation({ mutationFn: api.resumeWorkflow })
  const answerQuestionsMutation = useMutation({ mutationFn: ({ id, answer }: { id: number; answer: string }) => api.answerQuestions(id, answer) })
  const grantPermissionsMutation = useMutation({ mutationFn: api.grantPermissions })

  const byColumn = useMemo(() => {
    const grouped = Object.fromEntries(COLUMNS.map((column) => [column.id, [] as WorkItem[]])) as Record<BoardColumnId, WorkItem[]>
    for (const item of items) grouped[visibleColumnForStatus(item.status)].push(item)
    return grouped
  }, [items])

  async function drop(columnId: BoardColumnId) {
    if (!draggingId) return
    const ticket = items.find((item) => item.id === draggingId)
    if (!ticket) return
    try {
      if (columnId === visibleColumnForStatus(ticket.status)) return
      if (columnId === 'development') {
        if (ticket.status === 'human_review') throw new Error('Reject from the ticket detail to send work back to Development.')
        if (ticket.status === 'done') throw new Error('Done tickets cannot be restarted from the board.')
        if (ticket.can_resume_workflow) {
          await resumeMutation.mutateAsync(draggingId)
        } else {
          await startMutation.mutateAsync(draggingId)
        }
      } else if (columnId === 'backlog') {
        await moveMutation.mutateAsync({ id: draggingId, status: 'backlog' })
      } else if (columnId === 'review') {
        throw new Error('Review is entered automatically after agents pass review.')
      } else {
        throw new Error('Approve Done from the ticket detail.')
      }
      onChanged(draggingId)
    } catch (error) {
      onError(error instanceof Error ? error.message : 'Move failed')
    } finally {
      setDraggingId(null)
      setDragOver(null)
    }
  }

  async function answerQuestions(ticketId: number, answer: string) {
    try {
      await answerQuestionsMutation.mutateAsync({ id: ticketId, answer })
      onChanged(ticketId)
    } catch (error) {
      onError(error instanceof Error ? error.message : 'Answer failed')
      throw error
    }
  }

  async function grantPermissions(ticketId: number) {
    try {
      await grantPermissionsMutation.mutateAsync(ticketId)
      onChanged(ticketId)
    } catch (error) {
      onError(error instanceof Error ? error.message : 'Permission grant failed')
      throw error
    }
  }

  return (
    <section>
      <PageHead
        title="Development Board"
        subtitle={project ? project.name : 'Loading project'}
        action={<CreateTicket projectId={projectId} onCreated={(ticket) => onChanged(ticket.id)} />}
      />
      <div className="board">
        {COLUMNS.map((column) => (
          <div
            key={column.id}
            className={`column ${dragOver === column.id ? 'column--over' : ''}`}
            onDragOver={(event) => {
              event.preventDefault()
              setDragOver(column.id)
            }}
            onDragLeave={(event) => {
              if (!event.currentTarget.contains(event.relatedTarget as Node)) setDragOver(null)
            }}
            onDrop={(event) => {
              event.preventDefault()
              drop(column.id)
            }}
          >
            <div className="column__head">
              <span className="column__dot" style={{ background: column.dot }} />
              <span className="column__label">{column.label}</span>
              <span className="column__count">{byColumn[column.id].length}</span>
            </div>
            <div className="column__body">
              {byColumn[column.id].map((ticket) => (
                <TicketCard
                  key={ticket.id}
                  ticket={ticket}
                  dragging={draggingId === ticket.id}
                  onOpen={() => onOpenTicket(ticket.id)}
                  onDragStart={() => setDraggingId(ticket.id)}
                  onDragEnd={() => {
                    setDraggingId(null)
                    setDragOver(null)
                  }}
                  onAnswerQuestions={(answer) => answerQuestions(ticket.id, answer)}
                  onGrantPermissions={() => grantPermissions(ticket.id)}
                />
              ))}
              {byColumn[column.id].length === 0 && <div className="empty">{column.empty}</div>}
            </div>
          </div>
        ))}
      </div>
      {itemsQuery.error && <p className="error-text">{itemsQuery.error.message}</p>}
    </section>
  )
}

function CreateTicket({ projectId, onCreated }: { projectId: number; onCreated: (ticket: WorkItem) => void }) {
  const [open, setOpen] = useState(false)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const createMutation = useMutation({ mutationFn: () => api.createWorkItem(projectId, { title, description }) })

  async function submit(event: FormEvent) {
    event.preventDefault()
    const ticket = await createMutation.mutateAsync()
    setTitle('')
    setDescription('')
    setOpen(false)
    onCreated(ticket)
  }

  if (!open) return <Button type="button" onClick={() => setOpen(true)}>New Ticket</Button>

  return (
    <form className="inline-create" onSubmit={submit}>
      <Input value={title} onChange={(event) => setTitle(event.target.value)} placeholder="Ticket title" required />
      <Input value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Short description" />
      <Button type="submit" disabled={createMutation.isPending}>Create</Button>
      <Button variant="outline" type="button" onClick={() => setOpen(false)}>Cancel</Button>
    </form>
  )
}

function TicketCard({
  ticket,
  dragging,
  onOpen,
  onDragStart,
  onDragEnd,
  onAnswerQuestions,
  onGrantPermissions,
}: {
  ticket: WorkItem
  dragging: boolean
  onOpen: () => void
  onDragStart: () => void
  onDragEnd: () => void
  onAnswerQuestions: (answer: string) => Promise<void>
  onGrantPermissions: () => Promise<void>
}) {
  const [answer, setAnswer] = useState('')
  const [submittingAnswer, setSubmittingAnswer] = useState(false)
  const [grantingPermission, setGrantingPermission] = useState(false)
  const active = ticket.status === 'in_development' || ticket.status === 'agent_review'
  const blocked = ticket.status === 'blocked'
  const cardPhase = taskPhase(ticket)
  const pendingQuestions = ticket.pending_human_input?.type === 'questions' ? ticket.pending_human_input.questions : []
  const pendingPermission = ticket.pending_human_input?.type === 'permission_request' ? ticket.pending_human_input : null
  const blocker = ticket.open_blocking_finding_preview[0]

  async function submitAnswer(event: FormEvent) {
    event.preventDefault()
    event.stopPropagation()
    if (!answer.trim()) return
    setSubmittingAnswer(true)
    try {
      await onAnswerQuestions(answer.trim())
      setAnswer('')
    } finally {
      setSubmittingAnswer(false)
    }
  }

  async function grantPermission(event: FormEvent) {
    event.preventDefault()
    event.stopPropagation()
    setGrantingPermission(true)
    try {
      await onGrantPermissions()
    } finally {
      setGrantingPermission(false)
    }
  }

  return (
    <article
      className={`card ${dragging ? 'card--dragging' : ''} ${active ? 'card--agent' : ''} ${blocked ? 'card--blocked' : ''} ${pendingQuestions.length > 0 || pendingPermission ? 'card--hitl' : ''}`}
      draggable={pendingQuestions.length === 0 && !pendingPermission}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      onClick={onOpen}
    >
      {(active || blocked) && (
        <svg className="agent-trace" aria-hidden="true">
          <rect className="agent-trace__path" x="0.75" y="0.75" width="calc(100% - 1.5px)" height="calc(100% - 1.5px)" rx="11.25" ry="11.25" pathLength="100" />
        </svg>
      )}
      <div className="card__head">
        <span className="ticket-id">TICKET-{ticket.id}</span>
        <span className="card-metrics" aria-label="Ticket activity metrics">
          <MetricBadge
            icon={<MessageCircle aria-hidden="true" />}
            value={ticket.comment_count}
            label={pluralize(ticket.comment_count, 'comment')}
          />
          <MetricBadge
            icon={<TriangleAlert aria-hidden="true" />}
            value={ticket.review_finding_count}
            label={findingMetricLabel(ticket.review_finding_count, ticket.open_blocking_finding_count)}
            danger={ticket.open_blocking_finding_count > 0}
          />
          <MetricBadge
            icon={<Scale aria-hidden="true" />}
            value={ticket.blocking_decision_count}
            label={pluralize(ticket.blocking_decision_count, 'blocking decision')}
            danger={ticket.blocking_decision_count > 0}
          />
        </span>
      </div>
      <h3 className="card__title">{ticket.title}</h3>
      <p className="card__desc">{ticket.description || 'No description provided.'}</p>
      <div className={`live-line live-line--${cardPhase.tone}`}>
        <span className="agent-dot" />
        {ticket.current_agent_status || ticket.latest_event_summary || cardPhase.label}
      </div>
      {pendingPermission && (
        <form
          className="hitl-card hitl-card--permission"
          onSubmit={grantPermission}
          onClick={(event) => event.stopPropagation()}
          onMouseDown={(event) => event.stopPropagation()}
        >
          <div className="hitl-card__head">
            <strong>Claude Needs Permission</strong>
            <span>write access</span>
          </div>
          <p>{String(pendingPermission.payload_json?.message || 'Allow Claude to edit this ticket\'s isolated worktree.')}</p>
          {typeof pendingPermission.payload_json?.worktree_path === 'string' && (
            <p className="hitl-card__path">{pendingPermission.payload_json.worktree_path}</p>
          )}
          <Button type="submit" disabled={grantingPermission} size="sm">
            Grant Permission & Resume
          </Button>
        </form>
      )}
      {!pendingPermission && blocker && (
        <div className="blocker-preview">
          <strong>Human Review blocked by: {blocker.title}</strong>
          {blocker.suggested_fix && <span>{blocker.suggested_fix}</span>}
        </div>
      )}
      {pendingQuestions.length > 0 && (
        <form
          className="hitl-card"
          onSubmit={submitAnswer}
          onClick={(event) => event.stopPropagation()}
          onMouseDown={(event) => event.stopPropagation()}
        >
          <div className="hitl-card__head">
            <strong>Agent Needs Input</strong>
            <span>{pendingQuestions.length} question{pendingQuestions.length === 1 ? '' : 's'}</span>
          </div>
          <ul>
            {pendingQuestions.map((question, index) => (
              <li key={`${ticket.id}-question-${index}`}>{question}</li>
            ))}
          </ul>
          <Textarea
            value={answer}
            onChange={(event) => setAnswer(event.target.value)}
            placeholder="Answer so agents can continue"
            rows={3}
          />
          <div className="action-row compact">
            <Button disabled={!answer.trim() || submittingAnswer} type="submit">
              Answer & Resume
            </Button>
            <Button variant="outline" type="button" onClick={onOpen}>
              Open Details
            </Button>
          </div>
        </form>
      )}
    </article>
  )
}

function MetricBadge({
  icon,
  value,
  label,
  danger = false,
}: {
  icon: ReactNode
  value: number
  label: string
  danger?: boolean
}) {
  return (
    <span className={`metric-badge ${danger ? 'metric-badge--danger' : ''}`} title={label} aria-label={label}>
      {icon}
      <span>{value}</span>
    </span>
  )
}

function pluralize(count: number, singular: string) {
  return `${count} ${singular}${count === 1 ? '' : 's'}`
}

function findingMetricLabel(openFindings: number, openBlockingFindings: number) {
  const findingLabel = pluralize(openFindings, 'open review finding')
  if (openBlockingFindings === 0) return findingLabel
  return `${findingLabel}, ${pluralize(openBlockingFindings, 'blocking finding')}`
}

function useProjectSse(projectId: number, onError: (message: string) => void) {
  const queryClient = useQueryClient()
  useEffect(() => {
    const source = new EventSource(`${API_BASE}/projects/${projectId}/events/stream`)
    const handleEvent = (event: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(event.data) as AgentEvent
        if (parsed.event_type !== 'graph_node_output') {
          queryClient.invalidateQueries({ queryKey: ['work-items', projectId] })
          queryClient.invalidateQueries({ queryKey: ['work-item', parsed.work_item_id] })
          queryClient.invalidateQueries({ queryKey: ['projects'] })
        }
      } catch {
        queryClient.invalidateQueries({ queryKey: ['work-items', projectId] })
        queryClient.invalidateQueries({ queryKey: ['projects'] })
      }
    }
    const handleError = () => onError('Live board stream disconnected; board data still reloads from persisted state.')
    source.addEventListener('agent_event', handleEvent)
    source.addEventListener('error', handleError)
    return () => {
      source.removeEventListener('agent_event', handleEvent)
      source.removeEventListener('error', handleError)
      source.close()
    }
  }, [onError, projectId, queryClient])
}

function useTicketSse(workItemId: number, projectId: number | undefined, onError: (message: string) => void) {
  const queryClient = useQueryClient()
  useEffect(() => {
    const source = new EventSource(`${API_BASE}/work-items/${workItemId}/events/stream`)
    const handleEvent = (event: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(event.data) as AgentEvent
        queryClient.setQueryData<AgentEvent[]>(['events', workItemId], (current = []) => {
          if (current.some((item) => item.id === parsed.id)) return current
          return [...current, parsed].sort((a, b) => a.id - b.id)
        })
        if (parsed.event_type !== 'graph_node_output') {
          invalidateTicket(queryClient, workItemId, projectId)
        }
      } catch {
        invalidateTicket(queryClient, workItemId, projectId)
      }
    }
    const handleError = () => onError('Live event stream disconnected; history still reloads from persisted events.')
    source.addEventListener('agent_event', handleEvent)
    source.addEventListener('error', handleError)
    return () => {
      source.removeEventListener('agent_event', handleEvent)
      source.removeEventListener('error', handleError)
      source.close()
    }
  }, [onError, projectId, queryClient, workItemId])
}

function TicketDetail({
  workItemId,
  onBack,
  onProjectResolved,
  onChanged,
  onError,
}: {
  workItemId: number
  onBack: () => void
  onProjectResolved: (projectId: number) => void
  onChanged: (ticket: WorkItem) => void
  onError: (message: string) => void
}) {
  const queryClient = useQueryClient()
  const ticketQuery = useQuery({ queryKey: ['work-item', workItemId], queryFn: () => api.getWorkItem(workItemId) })
  const ticket = ticketQuery.data
  useTicketSse(workItemId, ticket?.project_id, onError)

  useEffect(() => {
    if (ticket) onProjectResolved(ticket.project_id)
  }, [onProjectResolved, ticket])

  const commentsQuery = useQuery({ queryKey: ['comments', workItemId], queryFn: () => api.listComments(workItemId) })
  const eventsQuery = useQuery({ queryKey: ['events', workItemId], queryFn: () => api.listEvents(workItemId) })
  const findingsQuery = useQuery({ queryKey: ['findings', workItemId], queryFn: () => api.listReviewFindings(workItemId) })
  const decisionsQuery = useQuery({ queryKey: ['decisions', workItemId], queryFn: () => api.listDecisions(workItemId) })
  const runsQuery = useQuery({ queryKey: ['runs', workItemId], queryFn: () => api.listAgentRuns(workItemId) })
  const filesQuery = useQuery({ queryKey: ['files', workItemId], queryFn: () => api.listFileChanges(workItemId) })
  const [brief, setBrief] = useState('')
  const [comment, setComment] = useState('')
  const [approvalComment, setApprovalComment] = useState('')
  const [rejectComment, setRejectComment] = useState('')

  useEffect(() => {
    if (ticket) setBrief(ticket.execution_brief ?? '')
  }, [ticket?.id])

  const saveBrief = useMutation({ mutationFn: () => api.updateWorkItem(workItemId, { execution_brief: brief }) })
  const approveBrief = useMutation({ mutationFn: () => api.approveBrief(workItemId) })
  const start = useMutation({ mutationFn: () => api.startImplementation(workItemId) })
  const resume = useMutation({ mutationFn: () => api.resumeWorkflow(workItemId) })
  const addComment = useMutation({ mutationFn: () => api.addComment(workItemId, comment) })
  const approveDone = useMutation({ mutationFn: () => api.approveDone(workItemId, approvalComment) })
  const reject = useMutation({ mutationFn: () => api.reject(workItemId, rejectComment) })
  const cancelRun = useMutation({ mutationFn: api.cancelRun })
  const resetAgenticWork = useMutation({ mutationFn: () => api.resetAgenticWork(workItemId) })
  const grantPermissions = useMutation({ mutationFn: () => api.grantPermissions(workItemId) })

  async function handleMutation<T>(mutation: { mutateAsync: () => Promise<T> }, done?: (data: T) => void) {
    try {
      const data = await mutation.mutateAsync()
      if (ticket) invalidateTicket(queryClient, workItemId, ticket.project_id)
      done?.(data)
    } catch (error) {
      onError(error instanceof Error ? error.message : 'Action failed')
    }
  }

  if (ticketQuery.isLoading) return <SkeletonCard />
  if (!ticket) return <EmptyState title="Ticket not found" body="Return to the board and select another ticket." />

  const comments = commentsQuery.data ?? []
  const events = eventsQuery.data ?? []
  const findings = findingsQuery.data ?? []
  const decisions = decisionsQuery.data ?? []
  const runs = runsQuery.data ?? []
  const files = filesQuery.data ?? []
  const activeRun = runs.find((run) => run.status === 'running' || run.status === 'queued')
  const trace = buildExecutionTrace(events, runs)
  const transcript = buildTranscript(comments, decisions, events)
  const reviewRoundLimit = effectiveReviewRoundLimit(ticket)

  return (
    <section>
      <PageHead
        title={ticket.title}
        subtitle={`TICKET-${ticket.id} · ${STATUS_LABELS[ticket.status]} · review round ${ticket.review_round}/${reviewRoundLimit}`}
        action={<Button variant="outline" type="button" onClick={onBack}>Back to Board</Button>}
      />
      <TaskHero ticket={ticket} activeRun={activeRun} trace={trace} findings={findings} files={files} />
      <div className="ticket-layout">
        <div className="ticket-main">
          <HumanGate
            ticket={ticket}
            activeRun={activeRun}
            startPending={start.isPending}
            resumePending={resume.isPending}
            grantPermissionPending={grantPermissions.isPending}
            resetPending={resetAgenticWork.isPending}
            approvalComment={approvalComment}
            rejectComment={rejectComment}
            setApprovalComment={setApprovalComment}
            setRejectComment={setRejectComment}
            onStart={() => handleMutation(start, (data) => onChanged(data.work_item))}
            onResume={() => handleMutation(resume, (data) => onChanged(data.work_item))}
            onGrantPermissions={() => handleMutation(grantPermissions, onChanged)}
            onApproveDone={() => handleMutation(approveDone, onChanged)}
            onReject={() => handleMutation(reject, onChanged)}
            onCancelRun={() => activeRun && cancelRun.mutate(activeRun.id)}
            onReset={() => handleMutation(resetAgenticWork, onChanged)}
          />

          <Panel title="Run Progress" aside={executionSummaryFromTrace(trace)}>
            <RunProgress trace={trace} />
          </Panel>

          <Panel title="Execution Brief" aside={ticket.brief_approved_at ? `Approved ${formatDate(ticket.brief_approved_at)}` : 'Not approved'}>
            <Textarea className="brief-editor" value={brief} onChange={(event) => setBrief(event.target.value)} rows={12} placeholder={briefPlaceholder} />
            <div className="action-row">
              <Button type="button" onClick={() => handleMutation(saveBrief, onChanged)}>Save Brief</Button>
              <Button variant="outline" type="button" disabled={!brief.trim()} onClick={() => handleMutation(approveBrief, onChanged)}>Approve Brief</Button>
            </div>
          </Panel>

          <Panel title="Conversation" aside={`${transcript.length} items`}>
            <form
              className="comment-form"
              onSubmit={(event) => {
                event.preventDefault()
                handleMutation(addComment, () => {
                  setComment('')
                  invalidateTicket(queryClient, workItemId, ticket.project_id)
                })
              }}
            >
              <Textarea value={comment} onChange={(event) => setComment(event.target.value)} rows={3} placeholder="Add human context, feedback, or approval notes" required />
              <Button type="submit" disabled={!comment.trim()}>Add Comment</Button>
            </form>
            <AgentTranscript items={transcript} />
          </Panel>

          <details className="debug-panel">
            <summary>
              Raw Agent Activity
              <span>{events.length} events</span>
            </summary>
            <Timeline items={events.map((item) => ({ id: item.id, title: item.event_type.replace(/_/g, ' '), body: item.message, time: item.created_at, tone: item.severity }))} />
            <RunHistory runs={runs} />
          </details>
        </div>

        <aside className="ticket-side">
          <Panel title="Artifacts" aside="live state">
            <ArtifactRail ticket={ticket} trace={trace} files={files} findings={findings} />
          </Panel>
          <Panel title="Review Findings" aside={`${findings.filter((finding) => finding.status === 'open').length} open`}>
            <FindingList findings={findings} onChanged={() => invalidateTicket(queryClient, workItemId, ticket.project_id)} onError={onError} />
          </Panel>
          <Panel title="Decisions" aside={`${decisions.filter((decision) => decision.blocking).length} blocking`}>
            <DecisionList decisions={decisions} />
          </Panel>
          <Panel title="Files Changed" aside={`${files.length} files`}>
            <FileList files={files} />
          </Panel>
        </aside>
      </div>
    </section>
  )
}

function TaskHero({
  ticket,
  activeRun,
  trace,
  findings,
  files,
}: {
  ticket: WorkItem
  activeRun?: AgentRun
  trace: ExecutionTraceStep[]
  findings: ReviewFinding[]
  files: FileChange[]
}) {
  const phase = taskPhase(ticket, activeRun)
  const lastStep = trace.length > 0 ? trace[trace.length - 1] : null
  const openBlockers = findings.filter((finding) => finding.status === 'open' && finding.blocking).length
  const reviewRoundLimit = effectiveReviewRoundLimit(ticket)
  return (
    <section className={`task-hero task-hero--${phase.tone}`}>
      <div className="task-hero__copy">
        <span className="task-hero__eyebrow">TICKET-{ticket.id} · {STATUS_LABELS[ticket.status]}</span>
        <h2>{phase.label}</h2>
        <p>{phase.detail}</p>
        <div className="task-hero__now">
          <span>Now</span>
          <strong>{ticket.current_agent_status || lastStep?.message || nextAction(ticket)}</strong>
        </div>
        {ticket.description && <p className="task-hero__description">{ticket.description}</p>}
      </div>
      <div className="task-hero__facts">
        <HeroFact label="Status" value={STATUS_LABELS[ticket.status]} />
        <HeroFact label="Review Round" value={`${ticket.review_round}/${reviewRoundLimit}`} />
        <HeroFact label="Branch" value={ticket.branch_name || 'Not created'} />
        <HeroFact label="Worktree" value={ticket.worktree_path || 'Not created'} wide />
      </div>
      <div className="task-hero__signals">
        <HeroSignal label="Trace Steps" value={trace.length.toString()} />
        <HeroSignal label="Files" value={files.length.toString()} />
        <HeroSignal label="Open Blockers" value={openBlockers.toString()} danger={openBlockers > 0} />
      </div>
    </section>
  )
}

function HumanGate({
  ticket,
  activeRun,
  startPending,
  resumePending,
  grantPermissionPending,
  resetPending,
  approvalComment,
  rejectComment,
  setApprovalComment,
  setRejectComment,
  onStart,
  onResume,
  onGrantPermissions,
  onApproveDone,
  onReject,
  onCancelRun,
  onReset,
}: {
  ticket: WorkItem
  activeRun?: AgentRun
  startPending: boolean
  resumePending: boolean
  grantPermissionPending: boolean
  resetPending: boolean
  approvalComment: string
  rejectComment: string
  setApprovalComment: (value: string) => void
  setRejectComment: (value: string) => void
  onStart: () => void
  onResume: () => void
  onGrantPermissions: () => void
  onApproveDone: () => void
  onReject: () => void
  onCancelRun: () => void
  onReset: () => void
}) {
  const gate = humanGateState(ticket, activeRun)
  const canStart = Boolean(ticket.brief_approved_at) && !activeRun && ticket.status === 'ready' && !ticket.can_resume_workflow
  const canResume = ticket.can_resume_workflow && !activeRun
  const pendingPermission = ticket.pending_human_input?.type === 'permission_request' ? ticket.pending_human_input : null
  const blocker = ticket.open_blocking_finding_preview[0]
  const canReset = ticket.status !== 'done'
  return (
    <Panel title="Human Gate" aside={gate.aside}>
      <div className={`human-gate human-gate--${gate.tone}`}>
        <div>
          <strong>{gate.title}</strong>
          <p>{gate.body}</p>
        </div>
        {activeRun && (
          <Button variant="destructive" type="button" onClick={onCancelRun}>
            Cancel Run #{activeRun.id}
          </Button>
        )}
      </div>
      {pendingPermission && (
        <div className="permission-callout">
          <strong>Claude needs write permission</strong>
          <p>{String(pendingPermission.payload_json?.message || 'Allow Claude to edit this ticket\'s isolated worktree.')}</p>
          {typeof pendingPermission.payload_json?.worktree_path === 'string' && <code>{pendingPermission.payload_json.worktree_path}</code>}
          <Button type="button" disabled={grantPermissionPending} onClick={onGrantPermissions}>
            Grant Permission & Resume
          </Button>
        </div>
      )}
      {!pendingPermission && blocker && (
        <div className="permission-callout permission-callout--blocked">
          <strong>Human Review blocked by: {blocker.title}</strong>
          {blocker.file_path && <code>{blocker.file_path}</code>}
          {blocker.suggested_fix && <p>{blocker.suggested_fix}</p>}
        </div>
      )}
      {ticket.status === 'human_review' ? (
        <div className="human-review-box">
          <Input value={approvalComment} onChange={(event) => setApprovalComment(event.target.value)} placeholder="Optional approval note" />
          <div className="action-row compact">
            <Button variant="success" type="button" onClick={onApproveDone}>Approve Done</Button>
          </div>
          <Textarea value={rejectComment} onChange={(event) => setRejectComment(event.target.value)} placeholder="Required rejection reason" rows={3} />
          <Button variant="destructive" type="button" disabled={!rejectComment.trim()} onClick={onReject}>
            Reject and Revise
          </Button>
        </div>
      ) : (
        <div className="action-row">
          {canStart && (
            <Button type="button" disabled={startPending} onClick={onStart}>
              Start Work
            </Button>
          )}
          {canResume && (
            <Button type="button" disabled={resumePending} onClick={onResume}>
              Resume Workflow
            </Button>
          )}
          {canReset && (
            <AlertDialog>
              <AlertDialogTrigger asChild>
                <Button variant="outline" type="button" disabled={resetPending || Boolean(activeRun)}>
                  Reset Agent Work
                </Button>
              </AlertDialogTrigger>
              <AlertDialogContent>
                <AlertDialogHeader>
                  <AlertDialogTitle>Reset agent work?</AlertDialogTitle>
                  <AlertDialogDescription>
                    This permanently clears all agent work, comments, run history, findings, decisions, file changes, and discards isolated worktree changes. The execution brief remains.
                  </AlertDialogDescription>
                </AlertDialogHeader>
                <AlertDialogFooter>
                  <AlertDialogCancel>Cancel</AlertDialogCancel>
                  <AlertDialogAction onClick={onReset}>Reset Agent Work</AlertDialogAction>
                </AlertDialogFooter>
              </AlertDialogContent>
            </AlertDialog>
          )}
        </div>
      )}
    </Panel>
  )
}

function RunProgress({ trace }: { trace: ExecutionTraceStep[] }) {
  const completed = trace.filter((step) => step.status === 'success' || step.status === 'skipped').length
  const running = trace.filter((step) => step.status === 'running').length
  const failed = trace.filter((step) => step.status === 'error').length
  return (
    <>
      <div className="trace-summary">
        <HeroSignal label="Visible Steps" value={trace.length.toString()} />
        <HeroSignal label="Completed" value={completed.toString()} />
        <HeroSignal label="Running" value={running.toString()} />
        <HeroSignal label="Failed" value={failed.toString()} danger={failed > 0} />
      </div>
      <AgentExecutionTrace trace={trace} />
    </>
  )
}

function AgentTranscript({ items }: { items: TranscriptItem[] }) {
  if (items.length === 0) return <p className="muted">No conversation or major agent milestones yet.</p>
  return (
    <div className="transcript">
      {items.map((item) => (
        <div className={`transcript-item transcript-item--${item.tone}`} key={item.key}>
          <div className="transcript-item__head">
            <strong>{item.speaker}</strong>
            <span>{formatDate(item.time)}</span>
          </div>
          <p>{item.body}</p>
        </div>
      ))}
    </div>
  )
}

function ArtifactRail({
  ticket,
  trace,
  files,
  findings,
}: {
  ticket: WorkItem
  trace: ExecutionTraceStep[]
  files: FileChange[]
  findings: ReviewFinding[]
}) {
  const openFindings = findings.filter((finding) => finding.status === 'open').length
  const openBlockers = findings.filter((finding) => finding.status === 'open' && finding.blocking).length
  return (
    <div className="artifact-grid">
      <ArtifactCard title="Brief" status={ticket.brief_approved_at ? 'success' : 'attention'} detail={ticket.brief_approved_at ? `Approved ${formatDate(ticket.brief_approved_at)}` : 'Needs approval before agents run'} />
      <ArtifactCard title="Worktree" status={ticket.worktree_path ? 'success' : statusForNode(trace, 'prepare_worktree')} detail={ticket.worktree_path || 'Not created'} />
      <ArtifactCard title="Plan" status={statusForNode(trace, 'claude_plan')} detail={messageForNode(trace, 'claude_plan') || 'Waiting for planning'} />
      <ArtifactCard title="Plan Review" status={statusForNode(trace, 'codex_plan_review')} detail={messageForNode(trace, 'codex_plan_review') || 'Waiting for critique'} />
      <ArtifactCard title="Implementation" status={statusForNode(trace, 'claude_development')} detail={messageForNode(trace, 'claude_development') || 'No implementation run yet'} />
      <ArtifactCard title="Files" status={files.length > 0 ? 'success' : 'pending'} detail={`${files.length} changed file${files.length === 1 ? '' : 's'}`} />
      <ArtifactCard title="Review" status={openBlockers > 0 ? 'attention' : statusForNode(trace, 'agent_review')} detail={openBlockers > 0 ? `${openBlockers} blocking finding${openBlockers === 1 ? '' : 's'}` : `${openFindings} open finding${openFindings === 1 ? '' : 's'}`} />
    </div>
  )
}

function HeroFact({ label, value, wide = false }: { label: string; value: string; wide?: boolean }) {
  return (
    <div className={`hero-fact ${wide ? 'hero-fact--wide' : ''}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  )
}

function HeroSignal({ label, value, danger = false }: { label: string; value: string; danger?: boolean }) {
  return (
    <span className={`hero-signal ${danger ? 'hero-signal--danger' : ''}`}>
      <strong>{value}</strong>
      <small>{label}</small>
    </span>
  )
}

function ArtifactCard({ title, status, detail }: { title: string; status: ArtifactStatus; detail: string }) {
  return (
    <div className={`artifact-card artifact-card--${status}`}>
      <div>
        <strong>{title}</strong>
        <p>{detail}</p>
      </div>
      <span>{status}</span>
    </div>
  )
}

function nextAction(ticket: WorkItem) {
  if (!ticket.execution_brief) return 'Write execution brief'
  if (!ticket.brief_approved_at) return 'Approve execution brief'
  if (ticket.status === 'ready') return 'Start implementation'
  if (ticket.status === 'human_review') return 'Approve Done or reject'
  if (ticket.status === 'blocked') return 'Inspect failure and retry'
  if (ticket.status === 'done') return 'Complete'
  return ticket.current_agent_status || 'Monitor activity'
}

function taskPhase(ticket: WorkItem, activeRun?: AgentRun): TaskPhase {
  if (!ticket.execution_brief) {
    return { label: 'Needs execution brief', detail: 'Define the goal, acceptance criteria, and test instructions before agents run.', tone: 'warning' }
  }
  if (!ticket.brief_approved_at) {
    return { label: 'Brief awaiting approval', detail: 'Approve the brief to unlock planning and implementation.', tone: 'warning' }
  }
  if (activeRun) {
    return { label: 'Agent run active', detail: `${activeRun.agent_type} is ${activeRun.status}. Live graph events will appear below.`, tone: 'running' }
  }
  if (ticket.status === 'human_review') {
    return { label: 'Human review required', detail: 'Agents have finished their pass. Approve the task or reject it with revision feedback.', tone: 'review' }
  }
  if (ticket.status === 'blocked') {
    if (ticket.pending_human_input?.type === 'permission_request') {
      return { label: 'Claude needs write permission', detail: 'Grant isolated worktree edit access to continue implementation.', tone: 'warning' }
    }
    const blocker = ticket.open_blocking_finding_preview[0]
    if (blocker) {
      return { label: 'Human Review blocked', detail: blocker.title, tone: 'blocked' }
    }
    return { label: 'Blocked', detail: ticket.latest_event_summary || 'The workflow needs operator attention before it can continue.', tone: 'blocked' }
  }
  if (ticket.status === 'done') {
    return { label: 'Done', detail: 'The task was human-approved and is complete.', tone: 'success' }
  }
  if (ticket.status === 'ready') {
    return { label: 'Ready for agents', detail: 'Start work to create an isolated worktree and run the agent graph.', tone: 'ready' }
  }
  if (ticket.status === 'in_development' || ticket.status === 'agent_review') {
    return { label: 'Agent workflow in progress', detail: ticket.current_agent_status || 'Waiting for the next graph event.', tone: 'running' }
  }
  return { label: STATUS_LABELS[ticket.status], detail: nextAction(ticket), tone: 'idle' }
}

function humanGateState(ticket: WorkItem, activeRun?: AgentRun): { title: string; body: string; aside: string; tone: TaskTone } {
  if (!ticket.execution_brief) {
    return { title: 'Write the brief', body: 'Agents need a precise goal, acceptance criteria, and test instructions before they can operate safely.', aside: 'blocked', tone: 'warning' }
  }
  if (!ticket.brief_approved_at) {
    return { title: 'Approve the brief', body: 'Review the execution brief below, then approve it to make this task runnable.', aside: 'waiting', tone: 'warning' }
  }
  if (activeRun) {
    return { title: 'Agents are working', body: 'The current run is live. You can cancel it, but the graph trace and artifacts are updating automatically.', aside: `run #${activeRun.id}`, tone: 'running' }
  }
  if (ticket.pending_human_input?.type === 'permission_request') {
    return { title: 'Claude needs permission', body: 'Implementation is paused until Claude can edit the isolated worktree for this project.', aside: 'permission', tone: 'warning' }
  }
  if (ticket.status === 'human_review') {
    return { title: 'Final human decision', body: 'Approve only if the implementation meets the brief. Reject with concrete feedback to send it back through the graph.', aside: 'action required', tone: 'review' }
  }
  if (ticket.status === 'blocked') {
    const blocker = ticket.open_blocking_finding_preview[0]
    if (blocker) {
      return { title: 'Human Review blocked', body: `${blocker.title}${blocker.suggested_fix ? `: ${blocker.suggested_fix}` : ''}`, aside: 'blocked', tone: 'blocked' }
    }
    return { title: 'Blocked by workflow', body: ticket.latest_event_summary || 'Inspect findings and decisions, then resume or reset agent work.', aside: 'blocked', tone: 'blocked' }
  }
  if (ticket.status === 'ready') {
    return { title: 'Ready to start', body: 'The brief is approved. Starting work will create or reuse the isolated worktree and run the graph.', aside: 'ready', tone: 'ready' }
  }
  if (ticket.status === 'done') {
    return { title: 'No action needed', body: 'This task has already been approved as done.', aside: 'complete', tone: 'success' }
  }
  return { title: 'Monitor workflow', body: ticket.current_agent_status || 'No human action is required right now.', aside: 'monitoring', tone: 'idle' }
}

function buildTranscript(comments: TicketComment[], decisions: AgentDecision[], events: AgentEvent[]): TranscriptItem[] {
  const commentItems = comments.map((comment) => ({
    key: `comment-${comment.id}`,
    speaker: comment.author_type,
    body: comment.body,
    time: comment.created_at,
    tone: comment.author_type,
  }))
  const decisionItems = decisions.map((decision) => ({
    key: `decision-${decision.id}`,
    speaker: `Decision · ${decision.source}`,
    body: decision.rationale ? `${decision.summary}\n${decision.rationale}` : decision.summary,
    time: decision.created_at,
    tone: decision.blocking ? 'warning' : 'system',
  }))
  const eventItems = events.filter(isTranscriptEvent).map((event) => ({
    key: `event-${event.id}`,
    speaker: event.event_type.replace(/_/g, ' '),
    body: event.message,
    time: event.created_at,
    tone: event.severity,
  }))
  return [...commentItems, ...decisionItems, ...eventItems].sort((a, b) => Date.parse(a.time) - Date.parse(b.time))
}

function isTranscriptEvent(event: AgentEvent) {
  if (event.event_type === 'graph_node_output') return false
  if (event.event_type === 'graph_node_started') return false
  if (event.event_type === 'graph_node_completed') return false
  return event.severity !== 'info' || event.event_type.includes('blocked') || event.event_type.includes('failed') || event.event_type.includes('skipped')
}

function latestStepForNode(trace: ExecutionTraceStep[], nodeId: string) {
  for (let index = trace.length - 1; index >= 0; index -= 1) {
    if (trace[index].nodeId === nodeId) return trace[index]
  }
  return null
}

function statusForNode(trace: ExecutionTraceStep[], nodeId: string): ArtifactStatus {
  return latestStepForNode(trace, nodeId)?.status ?? 'pending'
}

const FRIENDLY_COMPLETION_MESSAGES: Record<string, string> = {
  claude_plan: 'Plan ready',
  codex_plan_review: 'Plan reviewed',
  claude_development: 'Implementation complete',
  agent_review: 'Review complete',
}

const CONTROL_PLANE_NODES = new Set(['cto_decision', 'guardrails'])
const COLLAPSIBLE_REPEAT_NODES = new Set(['collect_file_changes'])
const ARTIFACT_ONLY_OUTPUT_NODES = new Set(['claude_plan', 'codex_plan_review'])

function messageForNode(trace: ExecutionTraceStep[], nodeId: string) {
  const message = latestStepForNode(trace, nodeId)?.message ?? ''
  if (/ completed with exit code 0$/i.test(message)) {
    return FRIENDLY_COMPLETION_MESSAGES[nodeId] ?? 'Complete'
  }
  return message
}

function isExecutionPayloadStatus(status: string): status is ExecutionPayloadStatus {
  return status === 'running' || status === 'output' || status === 'success' || status === 'error' || status === 'skipped'
}

function humanizeNodeId(nodeId: string) {
  return nodeId
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (letter) => letter.toUpperCase())
}

function compactRouteMessage(message: string) {
  const match = message.match(/^Guardrails routed to `([^`]+)`\.\s*(.*)$/)
  if (!match) return null
  const target = humanizeNodeId(match[1])
  const reason = match[2]?.trim()
  if (!reason || reason === 'CTO action allowed.' || reason === 'Route action allowed.') return `Routed to ${target}`
  return `Routed to ${target} · ${reason}`
}

function routeNoteForControlEvent(event: AgentEvent, payload: NonNullable<ReturnType<typeof graphPayload>>) {
  if (payload.node_id !== 'guardrails' || payload.status !== 'success') return null
  return compactRouteMessage(event.message)
}

function shouldPromoteOutputMessage(message: string, chunk: string | undefined) {
  const trimmed = message.trim()
  if (!trimmed) return false
  if (trimmed.length > 180 || trimmed.includes('\n')) return false
  if (chunk && chunk.length > 1000) return false
  if (trimmed.startsWith('Running `')) return false
  return true
}

function appendTraceOutput(step: ExecutionTraceStep, chunk: string | undefined) {
  if (!chunk) return
  const displayChunk = chunk.length > 3000 ? `${chunk.slice(0, 3000)}\n...[truncated]` : chunk
  step.output = [...step.output, displayChunk].slice(-4)
}

function shouldSkipRawOutput(payload: NonNullable<ReturnType<typeof graphPayload>>) {
  if (payload.status !== 'output' || !ARTIFACT_ONLY_OUTPUT_NODES.has(payload.node_id)) return false
  if (payload.artifact) return false
  return true
}

function addRouteNotes(step: ExecutionTraceStep, routeNotes: string[]) {
  if (routeNotes.length === 0) return
  const seen = new Set(step.routeNotes)
  for (const note of routeNotes) {
    if (!seen.has(note)) {
      seen.add(note)
      step.routeNotes.push(note)
    }
  }
}

function graphPayload(event: AgentEvent) {
  if (!event.event_type.startsWith('graph_node_')) return null
  const payload = event.payload_json
  if (!payload || typeof payload !== 'object') return null
  const nodeId = payload.node_id
  const status = payload.status
  if (typeof nodeId !== 'string' || typeof status !== 'string' || !isExecutionPayloadStatus(status)) return null
  return {
    node_id: nodeId,
    node_label: typeof payload.node_label === 'string' ? payload.node_label : undefined,
    status,
    chunk: typeof payload.chunk === 'string' ? payload.chunk : undefined,
    display: typeof payload.display === 'string' ? payload.display : undefined,
    streams: Array.isArray(payload.streams) ? payload.streams.filter((stream): stream is string => typeof stream === 'string') : [],
    artifact: typeof payload.artifact_type === 'string' && payload.artifact && typeof payload.artifact === 'object'
      ? {
          type: payload.artifact_type,
          data: payload.artifact as Record<string, unknown>,
          text: typeof payload.chunk === 'string' ? payload.chunk : '',
        }
      : null,
  }
}

function traceStepKey(nodeId: string, agentRunId: number | null) {
  return `${nodeId}:${agentRunId ?? 'none'}`
}

function metadataForNode(payload: NonNullable<ReturnType<typeof graphPayload>>) {
  const metadata = EXECUTION_NODE_METADATA[payload.node_id]
  return {
    label: payload.node_label || metadata?.label || humanizeNodeId(payload.node_id),
    description: metadata?.description || 'Runtime graph node',
  }
}

function createTraceStep(
  event: AgentEvent,
  payload: NonNullable<ReturnType<typeof graphPayload>>,
  status: ExecutionNodeStatus,
  attemptNumber: number,
): ExecutionTraceStep {
  const metadata = metadataForNode(payload)
  return {
    key: `${event.id}-${payload.node_id}`,
    nodeId: payload.node_id,
    agentRunId: event.agent_run_id,
    label: metadata.label,
    description: metadata.description,
    attemptNumber,
    status,
    message: event.message,
    output: [],
    artifact: payload.artifact,
    routeNotes: [],
    repeatCount: 1,
    startedAt: status === 'running' ? event.created_at : null,
    completedAt: status === 'success' || status === 'error' || status === 'skipped' ? event.created_at : null,
  }
}

function latestOpenTraceStep(trace: ExecutionTraceStep[], nodeId: string, agentRunId: number | null) {
  for (let index = trace.length - 1; index >= 0; index -= 1) {
    const step = trace[index]
    if (step.nodeId === nodeId && step.agentRunId === agentRunId && !step.completedAt) return step
  }
  return null
}

function buildExecutionTrace(events: AgentEvent[], runs: AgentRun[] = []): ExecutionTraceStep[] {
  const trace: ExecutionTraceStep[] = []
  const activeSteps = new Map<string, ExecutionTraceStep>()
  const latestStepsByEpisode = new Map<string, ExecutionTraceStep>()
  const episodeCountsByNode = new Map<string, number>()
  let pendingRouteNotes: string[] = []

  for (const event of [...events].sort((a, b) => a.id - b.id)) {
    const payload = graphPayload(event)
    if (!payload) continue

    if (CONTROL_PLANE_NODES.has(payload.node_id)) {
      const routeNote = routeNoteForControlEvent(event, payload)
      if (routeNote) pendingRouteNotes = [...pendingRouteNotes, routeNote]
      continue
    }

    if (shouldSkipRawOutput(payload)) continue

    const activeKey = traceStepKey(payload.node_id, event.agent_run_id)

    if (payload.status === 'running') {
      const existingStep = activeSteps.get(activeKey)
      if (existingStep) {
        addRouteNotes(existingStep, pendingRouteNotes)
        pendingRouteNotes = []
        if (!existingStep.message || shouldPromoteOutputMessage(event.message, payload.chunk)) {
          existingStep.message = event.message
        }
        if (!existingStep.startedAt) existingStep.startedAt = event.created_at
        continue
      }

      const previousStep = trace[trace.length - 1]
      if (
        previousStep &&
        COLLAPSIBLE_REPEAT_NODES.has(payload.node_id) &&
        previousStep.nodeId === payload.node_id &&
        previousStep.status === 'success'
      ) {
        previousStep.repeatCount += 1
        previousStep.completedAt = null
        previousStep.status = 'running'
        addRouteNotes(previousStep, pendingRouteNotes)
        pendingRouteNotes = []
        activeSteps.set(activeKey, previousStep)
        continue
      }

      const attemptNumber = (episodeCountsByNode.get(payload.node_id) ?? 0) + 1
      episodeCountsByNode.set(payload.node_id, attemptNumber)
      const step = createTraceStep(event, payload, 'running', attemptNumber)
      addRouteNotes(step, pendingRouteNotes)
      pendingRouteNotes = []
      activeSteps.set(activeKey, step)
      latestStepsByEpisode.set(activeKey, step)
      trace.push(step)
      continue
    }

    const existingStep = activeSteps.get(activeKey) ?? latestOpenTraceStep(trace, payload.node_id, event.agent_run_id)

    if (payload.status === 'output') {
      let step = existingStep
      if (!step) {
        const attemptNumber = (episodeCountsByNode.get(payload.node_id) ?? 0) + 1
        episodeCountsByNode.set(payload.node_id, attemptNumber)
        step = createTraceStep(event, payload, 'running', attemptNumber)
      }
      addRouteNotes(step, pendingRouteNotes)
      pendingRouteNotes = []
      if (payload.artifact) step.artifact = payload.artifact
      if (shouldPromoteOutputMessage(event.message, payload.chunk)) step.message = event.message
      if (!payload.artifact) appendTraceOutput(step, payload.chunk)
      if (!existingStep) {
        activeSteps.set(activeKey, step)
        latestStepsByEpisode.set(activeKey, step)
        trace.push(step)
      }
      continue
    }

    let step = existingStep
    if (!step) {
      const latestStep = latestStepsByEpisode.get(activeKey)
      if (
        latestStep &&
        latestStep.completedAt &&
        latestStep.status === payload.status &&
        latestStep.message === event.message
      ) {
        step = latestStep
      }
    }
    if (!step) {
      const attemptNumber = (episodeCountsByNode.get(payload.node_id) ?? 0) + 1
      episodeCountsByNode.set(payload.node_id, attemptNumber)
      step = createTraceStep(event, payload, payload.status, attemptNumber)
    }
    addRouteNotes(step, pendingRouteNotes)
    pendingRouteNotes = []
    step.status = payload.status
    step.message = event.message
    step.completedAt = event.created_at
    if (payload.artifact) step.artifact = payload.artifact
    if (!payload.artifact) appendTraceOutput(step, payload.chunk)
    if (!existingStep && !trace.includes(step)) trace.push(step)
    latestStepsByEpisode.set(activeKey, step)
    activeSteps.delete(activeKey)
  }

  return enrichTraceWithRunArtifacts(trace, runs)
}

function runById(runs: AgentRun[]) {
  return new Map(runs.map((run) => [run.id, run]))
}

function artifactDataFromRun(run: AgentRun, step: ExecutionTraceStep): Record<string, unknown> | null {
  const output = run.output_json
  if (!output || typeof output !== 'object') return null
  if (step.nodeId === 'agent_review') {
    const review = output.normalized ?? output.parsed
    return review && typeof review === 'object' && !Array.isArray(review) ? review as Record<string, unknown> : null
  }
  if (step.nodeId === 'claude_development' || step.nodeId === 'review_response') {
    const implementation = output.parsed ?? output.normalized
    return implementation && typeof implementation === 'object' && !Array.isArray(implementation) ? implementation as Record<string, unknown> : null
  }
  return null
}

function artifactTypeForStep(step: ExecutionTraceStep) {
  if (step.nodeId === 'agent_review') return 'implementation_review'
  if (step.nodeId === 'claude_development' || step.nodeId === 'review_response') return 'implementation'
  return null
}

function enrichTraceWithRunArtifacts(trace: ExecutionTraceStep[], runs: AgentRun[]) {
  if (runs.length === 0) return trace
  const runsById = runById(runs)
  return trace.map((step) => {
    if (step.artifact || step.agentRunId == null) return step
    const run = runsById.get(step.agentRunId)
    if (!run) return step
    const type = artifactTypeForStep(step)
    const data = artifactDataFromRun(run, step)
    if (!type || !data) return step
    return { ...step, artifact: { type, data, text: JSON.stringify(data, null, 2) } }
  })
}

function effectiveReviewRoundLimit(ticket: WorkItem) {
  return Math.min(ticket.max_review_rounds, POST_DEVELOPMENT_REVISION_LIMIT)
}

function executionSummaryFromTrace(trace: ExecutionTraceStep[]) {
  if (trace.length === 0) return 'No trace yet'
  const running = [...trace].reverse().find((step) => step.status === 'running')
  if (running) return `${executionStepLabel(running)} running`
  const failed = [...trace].reverse().find((step) => step.status === 'error')
  if (failed) return `${executionStepLabel(failed)} failed`
  return `${trace.length} visible steps`
}

function executionTime(step: ExecutionTraceStep) {
  if (step.startedAt && step.completedAt) return `Started ${formatDate(step.startedAt)} · Finished ${formatDate(step.completedAt)}`
  if (step.startedAt) return `Started ${formatDate(step.startedAt)}`
  if (step.completedAt) return `Recorded ${formatDate(step.completedAt)}`
  return 'Recorded'
}

function executionStepLabel(step: ExecutionTraceStep) {
  return step.attemptNumber > 1 ? `${step.label} #${step.attemptNumber}` : step.label
}

function artifactStringList(value: unknown) {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0) : []
}

function artifactRecordList(value: unknown) {
  return Array.isArray(value)
    ? value.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object' && !Array.isArray(item))
    : []
}

function artifactRecordText(item: Record<string, unknown>) {
  const title = String(item.title || item.summary || item.type || 'Item')
  const detail = String(item.description || item.rationale || item.suggested_fix || '')
  return detail ? `${title}: ${detail}` : title
}

function artifactMixedList(value: unknown) {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => {
      if (typeof item === 'string') return item
      if (item && typeof item === 'object' && !Array.isArray(item)) return artifactRecordText(item as Record<string, unknown>)
      return ''
    })
    .filter((item) => item.trim().length > 0)
}

function ArtifactSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="ai-artifact__section">
      <h5>{title}</h5>
      {children}
    </section>
  )
}

function ArtifactList({ items, ordered = false }: { items: string[]; ordered?: boolean }) {
  if (items.length === 0) return null
  const ListTag = ordered ? 'ol' : 'ul'
  return (
    <ListTag className="ai-artifact__list">
      {items.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}
    </ListTag>
  )
}

function ArtifactChips({ items }: { items: string[] }) {
  if (items.length === 0) return null
  return (
    <div className="ai-artifact__chips">
      {items.map((item) => <span key={item}>{item}</span>)}
    </div>
  )
}

function PlanArtifactView({ artifact }: { artifact: ExecutionArtifact }) {
  const data = artifact.data
  const steps = artifactStringList(data.steps)
  const files = artifactStringList(data.files_likely_touched)
  const assumptions = artifactStringList(data.assumptions)
  const risks = artifactStringList(data.risks)
  const tests = artifactStringList(data.test_plan)
  const questions = artifactStringList(data.questions_for_user)
  return (
    <div className="ai-artifact ai-artifact--plan">
      <div className="ai-artifact__header">
        <div>
          <span className="ai-artifact__eyebrow">Agent Artifact · Plan</span>
          <h4>Execution Plan</h4>
        </div>
        <span className="ai-artifact__badge">structured</span>
      </div>
      <p className="ai-artifact__summary">{String(data.summary || 'Plan ready.')}</p>
      {steps.length > 0 && <ArtifactSection title="Steps"><ArtifactList items={steps} ordered /></ArtifactSection>}
      {files.length > 0 && <ArtifactSection title="Likely Files"><ArtifactChips items={files} /></ArtifactSection>}
      {assumptions.length > 0 && <ArtifactSection title="Assumptions"><ArtifactList items={assumptions} /></ArtifactSection>}
      {risks.length > 0 && <ArtifactSection title="Risks"><ArtifactList items={risks} /></ArtifactSection>}
      {tests.length > 0 && <ArtifactSection title="Test Plan"><ArtifactList items={tests} ordered /></ArtifactSection>}
      {questions.length > 0 && <ArtifactSection title="Questions"><ArtifactList items={questions} /></ArtifactSection>}
    </div>
  )
}

function PlanReviewArtifactView({ artifact }: { artifact: ExecutionArtifact }) {
  const data = artifact.data
  const risks = artifactStringList(data.risks)
  const recommendations = artifactStringList(data.recommendations)
  const questions = artifactStringList(data.questions_for_user)
  const verdict = String(data.verdict || 'needs_user')
  return (
    <div className={`ai-artifact ai-artifact--review ai-artifact--verdict-${verdict}`}>
      <div className="ai-artifact__header">
        <div>
          <span className="ai-artifact__eyebrow">Agent Artifact · Review</span>
          <h4>Plan Review</h4>
        </div>
        <span className="ai-artifact__badge">{verdict}</span>
      </div>
      <p className="ai-artifact__summary">{String(data.summary || 'Plan reviewed.')}</p>
      {risks.length > 0 && <ArtifactSection title="Risks"><ArtifactList items={risks} /></ArtifactSection>}
      {recommendations.length > 0 && <ArtifactSection title="Recommendations"><ArtifactList items={recommendations} ordered /></ArtifactSection>}
      {questions.length > 0 && <ArtifactSection title="Questions"><ArtifactList items={questions} /></ArtifactSection>}
    </div>
  )
}

function ImplementationArtifactView({ artifact }: { artifact: ExecutionArtifact }) {
  const data = artifact.data
  const addressed = artifactStringList(data.findings_addressed)
  const pushedBack = artifactMixedList(data.findings_pushed_back)
  const files = artifactStringList(data.files_changed ?? data.files)
  const commands = artifactStringList(data.commands_run)
  const checks = artifactStringList(data.checks_run ?? data.checks)
  return (
    <div className="ai-artifact ai-artifact--implementation">
      <div className="ai-artifact__header">
        <div>
          <span className="ai-artifact__eyebrow">Agent Artifact · Implementation</span>
          <h4>Implementation Summary</h4>
        </div>
        <span className="ai-artifact__badge">completed</span>
      </div>
      <p className="ai-artifact__summary">{String(data.summary || 'Implementation completed.')}</p>
      {addressed.length > 0 && <ArtifactSection title="Findings Addressed"><ArtifactList items={addressed} /></ArtifactSection>}
      {pushedBack.length > 0 && <ArtifactSection title="Findings Pushed Back"><ArtifactList items={pushedBack} /></ArtifactSection>}
      {files.length > 0 && <ArtifactSection title="Files Changed"><ArtifactChips items={files} /></ArtifactSection>}
      {commands.length > 0 && <ArtifactSection title="Commands Run"><ArtifactList items={commands} /></ArtifactSection>}
      {checks.length > 0 && <ArtifactSection title="Checks Run"><ArtifactList items={checks} /></ArtifactSection>}
    </div>
  )
}

function ImplementationReviewArtifactView({ artifact }: { artifact: ExecutionArtifact }) {
  const data = artifact.data
  const verdict = String(data.verdict || 'needs_human')
  const findings = artifactRecordList(data.findings)
  const decisions = artifactMixedList(data.decisions)
  return (
    <div className={`ai-artifact ai-artifact--implementation-review ai-artifact--verdict-${verdict}`}>
      <div className="ai-artifact__header">
        <div>
          <span className="ai-artifact__eyebrow">Agent Artifact · Implementation Review</span>
          <h4>Codex Review</h4>
        </div>
        <span className="ai-artifact__badge">{verdict}</span>
      </div>
      <p className="ai-artifact__summary">{String(data.summary || 'Review complete.')}</p>
      {findings.length > 0 && (
        <ArtifactSection title="Findings">
          <div className="ai-artifact__findings">
            {findings.map((finding, index) => (
              <div className="ai-artifact__finding" key={`${finding.title || finding.summary || 'finding'}-${index}`}>
                <strong>{String(finding.title || 'Review finding')}</strong>
                <span>{String(finding.severity || 'medium')}{finding.blocking ? ' · blocking' : ''}</span>
                <p>{String(finding.description || finding.suggested_fix || 'No description provided.')}</p>
              </div>
            ))}
          </div>
        </ArtifactSection>
      )}
      {decisions.length > 0 && <ArtifactSection title="Decisions"><ArtifactList items={decisions} /></ArtifactSection>}
    </div>
  )
}

function ExecutionArtifactView({ artifact }: { artifact: ExecutionArtifact }) {
  if (artifact.type === 'plan') return <PlanArtifactView artifact={artifact} />
  if (artifact.type === 'plan_review') return <PlanReviewArtifactView artifact={artifact} />
  if (artifact.type === 'implementation') return <ImplementationArtifactView artifact={artifact} />
  if (artifact.type === 'implementation_review') return <ImplementationReviewArtifactView artifact={artifact} />
  return <pre className="ai-artifact__fallback">{artifact.text || JSON.stringify(artifact.data, null, 2)}</pre>
}

function outputLabelForStep(step: ExecutionTraceStep) {
  return ARTIFACT_ONLY_OUTPUT_NODES.has(step.nodeId) ? 'Debug output' : 'Output'
}

function AgentExecutionTrace({ trace }: { trace: ExecutionTraceStep[] }) {
  if (trace.length === 0) {
    return <div className="muted-box">No execution trace yet. Start work to see agent decisions and graph nodes as they happen.</div>
  }
  return (
    <div className="execution-graph">
      {trace.map((step, index) => (
        <div className={`execution-node execution-node--${step.status}`} key={step.key}>
          <div className="execution-node__rail">
            <span className="execution-node__index">{index + 1}</span>
            {index < trace.length - 1 && <span className="execution-node__line" />}
          </div>
          <div className="execution-node__card">
            <div className="execution-node__head">
              <div>
                <strong>{executionStepLabel(step)}</strong>
                <p>{step.description}</p>
              </div>
              <span className="execution-status">{step.status}</span>
            </div>
            {step.routeNotes.length > 0 && (
              <div className="execution-route-notes">
                {step.routeNotes.map((note) => <span key={note}>{note}</span>)}
              </div>
            )}
            <div className="execution-node__message">{step.message}</div>
            {step.repeatCount > 1 && <div className="execution-repeat">Repeated {step.repeatCount} times</div>}
            {step.artifact && <ExecutionArtifactView artifact={step.artifact} />}
            {step.output.length > 0 && (
              <details className="execution-output">
                <summary>{step.status === 'running' ? 'Live output' : outputLabelForStep(step)}</summary>
                <pre>{step.output.join('')}</pre>
              </details>
            )}
            <div className="execution-node__time">{executionTime(step)}</div>
          </div>
        </div>
      ))}
    </div>
  )
}

const briefPlaceholder = `Goal:
Context:
Acceptance Criteria:
- 
Implementation Notes:
Test Instructions:
Out of Scope:`

function FindingList({ findings, onChanged, onError }: { findings: ReviewFinding[]; onChanged: () => void; onError: (message: string) => void }) {
  const resolve = useMutation({ mutationFn: api.resolveFinding, onSuccess: onChanged })
  const dismiss = useMutation({ mutationFn: api.dismissFinding, onSuccess: onChanged })
  if (findings.length === 0) return <p className="muted">No review findings yet.</p>
  return (
    <div className="stack-list">
      {findings.map((finding) => (
        <div className={`finding finding--${finding.severity}`} key={finding.id}>
          <div className="finding__head">
            <strong>{finding.title}</strong>
            <span className="mini-badge">{finding.status}</span>
          </div>
          <p>{finding.description}</p>
          <div className="meta-line">
            {finding.blocking ? 'Blocking' : 'Advisory'} · {finding.file_path || 'No file'}{finding.line_number ? `:${finding.line_number}` : ''}
          </div>
          {finding.suggested_fix && <p className="suggested-fix">Fix: {finding.suggested_fix}</p>}
          {finding.status === 'open' && (
            <div className="action-row compact">
              <Button variant="outline" type="button" onClick={() => resolve.mutate(finding.id, { onError: (error) => onError(error.message) })}>Resolve</Button>
              <Button variant="outline" type="button" onClick={() => dismiss.mutate(finding.id, { onError: (error) => onError(error.message) })}>Dismiss</Button>
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

function DecisionList({ decisions }: { decisions: AgentDecision[] }) {
  if (decisions.length === 0) return <p className="muted">No decisions recorded yet.</p>
  const blocking = decisions.filter((decision) => decision.blocking)
  const rest = decisions.filter((decision) => !decision.blocking)
  return (
    <div className="stack-list">
      {[...blocking, ...rest].map((decision) => (
        <div className={`decision ${decision.blocking ? 'decision--blocking' : ''}`} key={decision.id}>
          <div className="finding__head">
            <strong>{decision.decision_type.replace(/_/g, ' ')}</strong>
            <span className="mini-badge">{decision.source}</span>
          </div>
          <p>{decision.summary}</p>
          {decision.rationale && <div className="meta-line">{decision.rationale}</div>}
        </div>
      ))}
    </div>
  )
}

function FileList({ files }: { files: FileChange[] }) {
  if (files.length === 0) return <p className="muted">No changed files collected yet.</p>
  return (
    <div className="file-list">
      {files.map((file) => (
        <div className="file-row" key={file.id}>
          <code>{file.file_path}</code>
          <span className="mini-badge">{file.change_type}</span>
        </div>
      ))}
    </div>
  )
}

function RunHistory({ runs }: { runs: AgentRun[] }) {
  if (runs.length === 0) return <p className="muted">No agent runs yet.</p>
  return (
    <div className="run-grid">
      {runs.slice(0, 8).map((run) => (
        <div className="run-chip" key={run.id}>
          <strong>{run.agent_type}</strong>
          <span>{run.status}</span>
          <small>#{run.id}</small>
        </div>
      ))}
    </div>
  )
}

function Timeline({ items }: { items: Array<{ id: number; title: string; body: string; time: string; tone: string }> }) {
  if (items.length === 0) return <p className="muted">Nothing recorded yet.</p>
  return (
    <div className="timeline">
      {items.map((item) => (
        <div className={`timeline-item timeline-item--${item.tone}`} key={`${item.title}-${item.id}`}>
          <div className="timeline-dot" />
          <div>
            <div className="timeline-head">
              <strong>{item.title}</strong>
              <span>{formatDate(item.time)}</span>
            </div>
            <p>{item.body}</p>
          </div>
        </div>
      ))}
    </div>
  )
}

function PageHead({ title, subtitle, action }: { title: string; subtitle: string; action?: ReactNode }) {
  return (
    <header className="page-head">
      <div>
        <h1>{title}</h1>
        <p>{subtitle}</p>
      </div>
      {action}
    </header>
  )
}

function Panel({ title, aside, children }: { title: string; aside?: string; children: ReactNode }) {
  return (
    <Card className="panel">
      <div className="panel__head">
        <h2>{title}</h2>
        {aside && <span>{aside}</span>}
      </div>
      {children}
    </Card>
  )
}

function Metric({ label, value }: { label: string; value: number }) {
  return (
    <span className="metric">
      <strong>{value}</strong>
      <small>{label}</small>
    </span>
  )
}

function EmptyState({ title, body }: { title: string; body: string }) {
  return (
    <div className="empty-state">
      <h2>{title}</h2>
      <p>{body}</p>
    </div>
  )
}

function SkeletonCard() {
  return <Skeleton className="skeleton-card" />
}

export default App
