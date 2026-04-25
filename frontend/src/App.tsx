import { useEffect, useMemo, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  API_BASE,
  AgentEvent,
  AgentDecision,
  AgentRun,
  FileChange,
  Priority,
  Project,
  ProjectSummary,
  ReviewFinding,
  TicketComment,
  TestRun,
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

const EXECUTION_NODE_METADATA: Record<string, { label: string; description: string }> = {
  cto_decision: { label: 'CTO Decision', description: 'Supervisor agent chooses the next action' },
  guardrails: { label: 'Guardrails', description: 'Backend validates safety and workflow constraints' },
  prepare_worktree: { label: 'Prepare Worktree', description: 'Create isolated branch and checkout' },
  claude_plan: { label: 'Plan', description: 'Claude proposes approach, risks, files, and questions' },
  codex_plan_review: { label: 'Plan Review', description: 'Codex critiques the plan before code changes' },
  questions: { label: 'Questions', description: 'Pause if agents need human input' },
  claude_development: { label: 'Develop', description: 'Claude implements or revises the change' },
  collect_file_changes: { label: 'Collect Files', description: 'Record changed files after implementation' },
  run_tests: { label: 'Run Tests', description: 'Execute configured test command' },
  agent_review: { label: 'Agent Review', description: 'Codex reviews implementation and test output' },
  route_review: { label: 'Route Review', description: 'Route review outcome to adjust, block, or human review' },
  adjust: { label: 'Adjust', description: 'Claude fixes blocking findings within review limits' },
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
  status: ExecutionNodeStatus
  message: string
  output: string[]
  startedAt: string | null
  completedAt: string | null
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

const PRIORITY_STYLES: Record<Priority, { label: string; className: string }> = {
  low: { label: 'LOW', className: 'priority priority--low' },
  medium: { label: 'MED', className: 'priority priority--medium' },
  high: { label: 'HIGH', className: 'priority priority--high' },
  critical: { label: 'CRIT', className: 'priority priority--critical' },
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
  const [message, setMessage] = useState<string | null>(null)
  function flash(next: string) {
    setMessage(next)
    window.setTimeout(() => setMessage(null), 3200)
  }
  return { message, flash }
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
    queryClient.invalidateQueries({ queryKey: ['tests', workItemId] })
    queryClient.invalidateQueries({ queryKey: ['files', workItemId] })
  }
  queryClient.invalidateQueries({ queryKey: ['projects'] })
}

function App() {
  const queryClient = useQueryClient()
  const { message, flash } = useFlash()
  const [view, setView] = useState<View>('projects')
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(null)
  const [selectedTicketId, setSelectedTicketId] = useState<number | null>(null)

  const projectsQuery = useQuery({ queryKey: ['projects'], queryFn: api.listProjects })
  const projects = projectsQuery.data ?? []

  useEffect(() => {
    if (!selectedProjectId && projects.length > 0) {
      setSelectedProjectId(projects[0].id)
    }
  }, [projects, selectedProjectId])

  const selectedProject = projects.find((project) => project.id === selectedProjectId) ?? null

  function openTicket(ticketId: number) {
    setSelectedTicketId(ticketId)
    setView('ticket')
  }

  return (
    <div className="app-shell">
      <Sidebar
        projects={projects}
        selectedProjectId={selectedProjectId}
        view={view}
        onSelectProject={(projectId) => {
          setSelectedProjectId(projectId)
          setView('board')
        }}
        onNavigate={setView}
      />
      <main className="main">
        <Topbar selectedProject={selectedProject} />
        <div className="content">
          {view === 'projects' && (
            <ProjectList
              projects={projects}
              loading={projectsQuery.isLoading}
              onOpen={(projectId) => {
                setSelectedProjectId(projectId)
                setView('board')
              }}
              onCreated={(project) => {
                setSelectedProjectId(project.id)
                setView('settings')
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
              onBack={() => setView('board')}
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
      {message && <div className="toast">{message}</div>}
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

function Topbar({ selectedProject }: { selectedProject: ProjectSummary | null }) {
  return (
    <header className="topbar">
      <div className="search-shell">
        <span className="search-icon">⌘</span>
        <input readOnly value={selectedProject ? selectedProject.name : 'Create or select a project'} />
      </div>
      <div className="topbar-right">
        <span className={`repo-chip ${selectedProject?.repo_configured ? 'repo-chip--ready' : ''}`}>
          {selectedProject?.repo_configured ? 'Repo configured' : 'Repo not configured'}
        </span>
        <span className="workspace-chip">LOCAL</span>
      </div>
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
  const [projectType, setProjectType] = useState<Project['project_type']>('internal')
  const createMutation = useMutation({ mutationFn: api.createProject, onSuccess: onCreated })

  function submit(event: FormEvent) {
    event.preventDefault()
    createMutation.mutate({ name, project_type: projectType })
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
            <input value={name} onChange={(event) => setName(event.target.value)} placeholder="Internal app" required />
          </label>
          <label>
            Project Type
            <select value={projectType} onChange={(event) => setProjectType(event.target.value as Project['project_type'])}>
              <option value="internal">Internal</option>
              <option value="fixed_scope">Fixed scope</option>
              <option value="maintenance">Maintenance</option>
              <option value="research">Research</option>
              <option value="retainer">Retainer</option>
            </select>
          </label>
          <button className="primary-btn" disabled={createMutation.isPending || !name.trim()}>
            Create Project
          </button>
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
  const [form, setForm] = useState<Partial<Project>>({})
  const updateMutation = useMutation({
    mutationFn: (payload: Partial<Project>) => api.updateProject(projectId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['project', projectId] })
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

  return (
    <section>
      <PageHead title="Project Settings" subtitle="Repository isolation, base branch, test command, and worktree root for agent runs." />
      <form className="panel settings-form" onSubmit={submit}>
        <label>
          Name
          <input value={form.name ?? ''} onChange={(event) => setField('name', event.target.value)} required />
        </label>
        <label>
          Description
          <textarea value={form.description ?? ''} onChange={(event) => setField('description', event.target.value)} rows={3} />
        </label>
        <label>
          Project Type
          <select value={form.project_type ?? 'internal'} onChange={(event) => setField('project_type', event.target.value as Project['project_type'])}>
            <option value="internal">Internal</option>
            <option value="fixed_scope">Fixed scope</option>
            <option value="maintenance">Maintenance</option>
            <option value="research">Research</option>
            <option value="retainer">Retainer</option>
          </select>
        </label>
        <div className="form-grid">
          <label>
            Repo Path
            <input value={form.repo_path ?? ''} onChange={(event) => setField('repo_path', event.target.value)} placeholder="/Users/me/code/app" />
          </label>
          <label>
            Base Branch
            <input value={form.base_branch ?? ''} onChange={(event) => setField('base_branch', event.target.value)} placeholder="main" />
          </label>
          <label>
            Test Command
            <input value={form.test_command ?? ''} onChange={(event) => setField('test_command', event.target.value)} placeholder="npm test" />
          </label>
          <label>
            Worktree Root
            <input value={form.worktree_root ?? ''} onChange={(event) => setField('worktree_root', event.target.value)} placeholder="Optional · defaults to ~/.agentic-project-board/worktrees/project-ID" />
          </label>
        </div>
        <button className="primary-btn" disabled={updateMutation.isPending}>Save Settings</button>
        {updateMutation.error && <p className="error-text">{updateMutation.error.message}</p>}
      </form>
    </section>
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
        await startMutation.mutateAsync(draggingId)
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

  return (
    <section>
      <PageHead
        title="Development Board"
        subtitle={project ? `${project.name} · Backlog → Development → Review → Done.` : 'Loading project'}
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
  const [priority, setPriority] = useState<Priority>('medium')
  const createMutation = useMutation({ mutationFn: () => api.createWorkItem(projectId, { title, description, priority }) })

  async function submit(event: FormEvent) {
    event.preventDefault()
    const ticket = await createMutation.mutateAsync()
    setTitle('')
    setDescription('')
    setPriority('medium')
    setOpen(false)
    onCreated(ticket)
  }

  if (!open) return <button className="primary-btn" onClick={() => setOpen(true)}>New Ticket</button>

  return (
    <form className="inline-create" onSubmit={submit}>
      <input value={title} onChange={(event) => setTitle(event.target.value)} placeholder="Ticket title" required />
      <select value={priority} onChange={(event) => setPriority(event.target.value as Priority)}>
        <option value="low">Low</option>
        <option value="medium">Medium</option>
        <option value="high">High</option>
        <option value="critical">Critical</option>
      </select>
      <input value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Short description" />
      <button className="primary-btn" disabled={createMutation.isPending}>Create</button>
      <button className="ghost-btn" type="button" onClick={() => setOpen(false)}>Cancel</button>
    </form>
  )
}

function TicketCard({
  ticket,
  dragging,
  onOpen,
  onDragStart,
  onDragEnd,
}: {
  ticket: WorkItem
  dragging: boolean
  onOpen: () => void
  onDragStart: () => void
  onDragEnd: () => void
}) {
  const priorityStyle = PRIORITY_STYLES[ticket.priority]
  const active = ticket.status === 'in_development' || ticket.status === 'agent_review'
  const blocked = ticket.status === 'blocked'
  const cardPhase = taskPhase(ticket)
  return (
    <article
      className={`card ${dragging ? 'card--dragging' : ''} ${active ? 'card--agent' : ''} ${blocked ? 'card--blocked' : ''}`}
      draggable
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      onClick={onOpen}
    >
      {(active || blocked) && <div className="agent-strip"><div className="agent-strip__fill" /></div>}
      <div className="card__head">
        <span className="ticket-id">TICKET-{ticket.id}</span>
        <span className={priorityStyle.className}>{priorityStyle.label}</span>
      </div>
      <h3 className="card__title">{ticket.title}</h3>
      <p className="card__desc">{ticket.description || 'No description provided.'}</p>
      <div className={`live-line live-line--${cardPhase.tone}`}>
        <span className="agent-dot" />
        {ticket.current_agent_status || ticket.latest_event_summary || cardPhase.label}
      </div>
      <div className="card__foot">
        <span className="tag">{STATUS_LABELS[ticket.status]}</span>
        <span className="badge-row">
          <Badge label="C" value={ticket.comment_count} />
          <Badge label="F" value={ticket.review_finding_count} danger={ticket.open_blocking_finding_count > 0} />
          <Badge label="D" value={ticket.blocking_decision_count} danger={ticket.blocking_decision_count > 0} />
        </span>
      </div>
    </article>
  )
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
  onChanged,
  onError,
}: {
  workItemId: number
  onBack: () => void
  onChanged: (ticket: WorkItem) => void
  onError: (message: string) => void
}) {
  const queryClient = useQueryClient()
  const ticketQuery = useQuery({ queryKey: ['work-item', workItemId], queryFn: () => api.getWorkItem(workItemId) })
  const ticket = ticketQuery.data
  useTicketSse(workItemId, ticket?.project_id, onError)

  const commentsQuery = useQuery({ queryKey: ['comments', workItemId], queryFn: () => api.listComments(workItemId) })
  const eventsQuery = useQuery({ queryKey: ['events', workItemId], queryFn: () => api.listEvents(workItemId) })
  const findingsQuery = useQuery({ queryKey: ['findings', workItemId], queryFn: () => api.listReviewFindings(workItemId) })
  const decisionsQuery = useQuery({ queryKey: ['decisions', workItemId], queryFn: () => api.listDecisions(workItemId) })
  const runsQuery = useQuery({ queryKey: ['runs', workItemId], queryFn: () => api.listAgentRuns(workItemId) })
  const filesQuery = useQuery({ queryKey: ['files', workItemId], queryFn: () => api.listFileChanges(workItemId) })
  const testsQuery = useQuery({ queryKey: ['tests', workItemId], queryFn: () => api.listTestRuns(workItemId) })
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
  const addComment = useMutation({ mutationFn: () => api.addComment(workItemId, comment) })
  const approveDone = useMutation({ mutationFn: () => api.approveDone(workItemId, approvalComment) })
  const reject = useMutation({ mutationFn: () => api.reject(workItemId, rejectComment) })
  const cancelRun = useMutation({ mutationFn: api.cancelRun })
  const resetAgenticWork = useMutation({ mutationFn: () => api.resetAgenticWork(workItemId) })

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
  const tests = testsQuery.data ?? []
  const activeRun = runs.find((run) => run.status === 'running' || run.status === 'queued')
  const trace = buildExecutionTrace(events)
  const transcript = buildTranscript(comments, decisions, events)

  return (
    <section>
      <PageHead
        title={ticket.title}
        subtitle={`TICKET-${ticket.id} · ${STATUS_LABELS[ticket.status]} · review round ${ticket.review_round}/${ticket.max_review_rounds}`}
        action={<button className="ghost-btn" onClick={onBack}>Back to Board</button>}
      />
      <TaskHero ticket={ticket} activeRun={activeRun} trace={trace} findings={findings} files={files} tests={tests} />
      <div className="ticket-layout">
        <div className="ticket-main">
          <HumanGate
            ticket={ticket}
            activeRun={activeRun}
            startPending={start.isPending}
            resetPending={resetAgenticWork.isPending}
            approvalComment={approvalComment}
            rejectComment={rejectComment}
            setApprovalComment={setApprovalComment}
            setRejectComment={setRejectComment}
            onStart={() => handleMutation(start, (data) => onChanged(data.work_item))}
            onApproveDone={() => handleMutation(approveDone, onChanged)}
            onReject={() => handleMutation(reject, onChanged)}
            onCancelRun={() => activeRun && cancelRun.mutate(activeRun.id)}
            onReset={() => {
              if (!window.confirm('Reset this task and clear all agent-generated work data? Human comments and the execution brief will remain.')) return
              handleMutation(resetAgenticWork, onChanged)
            }}
          />

          <Panel title="Run Progress" aside={executionSummaryFromTrace(trace)}>
            <RunProgress trace={trace} />
          </Panel>

          <Panel title="Execution Brief" aside={ticket.brief_approved_at ? `Approved ${formatDate(ticket.brief_approved_at)}` : 'Not approved'}>
            <textarea className="brief-editor" value={brief} onChange={(event) => setBrief(event.target.value)} rows={12} placeholder={briefPlaceholder} />
            <div className="action-row">
              <button className="primary-btn" onClick={() => handleMutation(saveBrief, onChanged)}>Save Brief</button>
              <button className="ghost-btn" disabled={!brief.trim()} onClick={() => handleMutation(approveBrief, onChanged)}>Approve Brief</button>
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
              <textarea value={comment} onChange={(event) => setComment(event.target.value)} rows={3} placeholder="Add human context, feedback, or approval notes" required />
              <button className="primary-btn" disabled={!comment.trim()}>Add Comment</button>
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
            <ArtifactRail ticket={ticket} trace={trace} files={files} tests={tests} findings={findings} />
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
          <Panel title="Test Runs" aside={`${tests.length} runs`}>
            <TestRunList tests={tests} />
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
  tests,
}: {
  ticket: WorkItem
  activeRun?: AgentRun
  trace: ExecutionTraceStep[]
  findings: ReviewFinding[]
  files: FileChange[]
  tests: TestRun[]
}) {
  const phase = taskPhase(ticket, activeRun)
  const lastStep = trace.length > 0 ? trace[trace.length - 1] : null
  const openBlockers = findings.filter((finding) => finding.status === 'open' && finding.blocking).length
  const latestTest = tests.length > 0 ? tests[tests.length - 1] : null
  return (
    <section className={`task-hero task-hero--${phase.tone}`}>
      <div className="task-hero__copy">
        <span className="task-hero__eyebrow">TICKET-{ticket.id} · {ticket.priority.toUpperCase()}</span>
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
        <HeroFact label="Review Round" value={`${ticket.review_round}/${ticket.max_review_rounds}`} />
        <HeroFact label="Branch" value={ticket.branch_name || 'Not created'} />
        <HeroFact label="Worktree" value={ticket.worktree_path || 'Not created'} wide />
      </div>
      <div className="task-hero__signals">
        <HeroSignal label="Trace Steps" value={trace.length.toString()} />
        <HeroSignal label="Files" value={files.length.toString()} />
        <HeroSignal label="Open Blockers" value={openBlockers.toString()} danger={openBlockers > 0} />
        <HeroSignal label="Latest Test" value={latestTest?.status ?? 'none'} />
      </div>
    </section>
  )
}

function HumanGate({
  ticket,
  activeRun,
  startPending,
  resetPending,
  approvalComment,
  rejectComment,
  setApprovalComment,
  setRejectComment,
  onStart,
  onApproveDone,
  onReject,
  onCancelRun,
  onReset,
}: {
  ticket: WorkItem
  activeRun?: AgentRun
  startPending: boolean
  resetPending: boolean
  approvalComment: string
  rejectComment: string
  setApprovalComment: (value: string) => void
  setRejectComment: (value: string) => void
  onStart: () => void
  onApproveDone: () => void
  onReject: () => void
  onCancelRun: () => void
  onReset: () => void
}) {
  const gate = humanGateState(ticket, activeRun)
  const canStart = Boolean(ticket.brief_approved_at) && !activeRun && (ticket.status === 'ready' || ticket.status === 'blocked')
  const canReset = ticket.status !== 'done'
  return (
    <Panel title="Human Gate" aside={gate.aside}>
      <div className={`human-gate human-gate--${gate.tone}`}>
        <div>
          <strong>{gate.title}</strong>
          <p>{gate.body}</p>
        </div>
        {activeRun && (
          <button className="danger-btn" onClick={onCancelRun}>
            Cancel Run #{activeRun.id}
          </button>
        )}
      </div>
      {ticket.status === 'human_review' ? (
        <div className="human-review-box">
          <input value={approvalComment} onChange={(event) => setApprovalComment(event.target.value)} placeholder="Optional approval note" />
          <div className="action-row compact">
            <button className="primary-btn success" onClick={onApproveDone}>Approve Done</button>
          </div>
          <textarea value={rejectComment} onChange={(event) => setRejectComment(event.target.value)} placeholder="Required rejection reason" rows={3} />
          <button className="danger-btn" disabled={!rejectComment.trim()} onClick={onReject}>
            Reject and Revise
          </button>
        </div>
      ) : (
        <div className="action-row">
          {canStart && (
            <button className="primary-btn" disabled={startPending} onClick={onStart}>
              {ticket.status === 'blocked' ? 'Resume Work' : 'Start Work'}
            </button>
          )}
          {canReset && (
            <button className="ghost-btn" disabled={resetPending || Boolean(activeRun)} onClick={onReset}>
              Reset Agent Work
            </button>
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
        <HeroSignal label="Visited" value={trace.length.toString()} />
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
  tests,
  findings,
}: {
  ticket: WorkItem
  trace: ExecutionTraceStep[]
  files: FileChange[]
  tests: TestRun[]
  findings: ReviewFinding[]
}) {
  const latestTest = tests.length > 0 ? tests[tests.length - 1] : null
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
      <ArtifactCard title="Tests" status={latestTest ? statusForTest(latestTest.status) : statusForNode(trace, 'run_tests')} detail={latestTest ? `${latestTest.status} · exit ${latestTest.exit_code ?? 'n/a'}` : 'No test run recorded'} />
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
  if (ticket.status === 'human_review') {
    return { title: 'Final human decision', body: 'Approve only if the implementation meets the brief. Reject with concrete feedback to send it back through the graph.', aside: 'action required', tone: 'review' }
  }
  if (ticket.status === 'blocked') {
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

function messageForNode(trace: ExecutionTraceStep[], nodeId: string) {
  return latestStepForNode(trace, nodeId)?.message ?? ''
}

function statusForTest(status: TestRun['status']): ArtifactStatus {
  if (status === 'passed') return 'success'
  if (status === 'failed') return 'error'
  if (status === 'running') return 'running'
  return 'skipped'
}

function isExecutionPayloadStatus(status: string): status is ExecutionPayloadStatus {
  return status === 'running' || status === 'output' || status === 'success' || status === 'error' || status === 'skipped'
}

function humanizeNodeId(nodeId: string) {
  return nodeId
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (letter) => letter.toUpperCase())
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
): ExecutionTraceStep {
  const metadata = metadataForNode(payload)
  return {
    key: `${event.id}-${payload.node_id}`,
    nodeId: payload.node_id,
    agentRunId: event.agent_run_id,
    label: metadata.label,
    description: metadata.description,
    status,
    message: event.message,
    output: [],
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

function buildExecutionTrace(events: AgentEvent[]): ExecutionTraceStep[] {
  const trace: ExecutionTraceStep[] = []
  const activeSteps = new Map<string, ExecutionTraceStep>()

  for (const event of [...events].sort((a, b) => a.id - b.id)) {
    const payload = graphPayload(event)
    if (!payload) continue
    const activeKey = traceStepKey(payload.node_id, event.agent_run_id)

    if (payload.status === 'running') {
      const step = createTraceStep(event, payload, 'running')
      activeSteps.set(activeKey, step)
      trace.push(step)
      continue
    }

    const existingStep = activeSteps.get(activeKey) ?? latestOpenTraceStep(trace, payload.node_id, event.agent_run_id)

    if (payload.status === 'output') {
      const step = existingStep ?? createTraceStep(event, payload, 'running')
      step.message = event.message
      if (payload.chunk) step.output = [...step.output, payload.chunk].slice(-8)
      if (!existingStep) {
        activeSteps.set(activeKey, step)
        trace.push(step)
      }
      continue
    }

    const step = existingStep ?? createTraceStep(event, payload, payload.status)
    step.status = payload.status
    step.message = event.message
    step.completedAt = event.created_at
    if (!existingStep) trace.push(step)
    activeSteps.delete(activeKey)
  }

  return trace
}

function executionSummaryFromTrace(trace: ExecutionTraceStep[]) {
  if (trace.length === 0) return 'No trace yet'
  const running = [...trace].reverse().find((step) => step.status === 'running')
  if (running) return `${running.label} running`
  const failed = [...trace].reverse().find((step) => step.status === 'error')
  if (failed) return `${failed.label} failed`
  return `${trace.length} visited`
}

function executionTime(step: ExecutionTraceStep) {
  if (step.startedAt && step.completedAt) return `Started ${formatDate(step.startedAt)} · Finished ${formatDate(step.completedAt)}`
  if (step.startedAt) return `Started ${formatDate(step.startedAt)}`
  if (step.completedAt) return `Recorded ${formatDate(step.completedAt)}`
  return 'Recorded'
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
                <strong>{step.label}</strong>
                <p>{step.description}</p>
              </div>
              <span className="execution-status">{step.status}</span>
            </div>
            <div className="execution-node__message">{step.message}</div>
            {step.output.length > 0 && (
              <details className="execution-output">
                <summary>{step.status === 'running' ? 'Live output' : 'Output'}</summary>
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
              <button className="ghost-btn" onClick={() => resolve.mutate(finding.id, { onError: (error) => onError(error.message) })}>Resolve</button>
              <button className="ghost-btn" onClick={() => dismiss.mutate(finding.id, { onError: (error) => onError(error.message) })}>Dismiss</button>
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

function TestRunList({ tests }: { tests: TestRun[] }) {
  if (tests.length === 0) return <p className="muted">No test runs yet.</p>
  return (
    <div className="stack-list">
      {tests.map((test) => (
        <details className="test-run" key={test.id}>
          <summary>
            <span>{test.command}</span>
            <span className={`mini-badge mini-badge--${test.status}`}>{test.status}</span>
          </summary>
          <pre>{test.stdout || test.stderr || 'No output captured.'}</pre>
          <div className="meta-line">Exit code: {test.exit_code ?? 'n/a'} · {formatDate(test.completed_at)}</div>
        </details>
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
    <section className="panel">
      <div className="panel__head">
        <h2>{title}</h2>
        {aside && <span>{aside}</span>}
      </div>
      {children}
    </section>
  )
}

function Info({ label, value, wide = false }: { label: string; value: string; wide?: boolean }) {
  return (
    <div className={`info ${wide ? 'info--wide' : ''}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  )
}

function Badge({ label, value, danger = false }: { label: string; value: number; danger?: boolean }) {
  return <span className={`count-badge ${danger ? 'count-badge--danger' : ''}`}>{label}:{value}</span>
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
  return <div className="skeleton-card" />
}

export default App
