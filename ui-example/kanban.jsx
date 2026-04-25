/* global React, ReactDOM, useTweaks, TweaksPanel, TweakSection, TweakRadio, TweakToggle, TweakSlider */
const { useState, useEffect, useRef, useMemo, useCallback } = React;

// ---------- Seed data ----------
const SEED_TICKETS = [
  {
    id: "TICKET-1",
    title: "Optimize website performance",
    description:
      "First, create a realistic but deliberately unoptimized landing page, website at /demo-site. Include render-blocking scripts, unbatched DOM writes, and oversized hero images.",
    priority: "HIGH",
    tag: "Performance",
    tagColor: "rose",
    column: "backlog",
  },
  {
    id: "TICKET-2",
    title: "SaaS pricing audit and weekly report",
    description:
      "Track pricing and plan changes across the SaaS tools our company uses. Search the web, compile a short weekly memo, and file it in Memory Store.",
    priority: "MEDIUM",
    tag: "Research",
    tagColor: "indigo",
    column: "backlog",
  },
  {
    id: "TICKET-3",
    title: "Incident response: API latency spike",
    description:
      "ALERT: P1 — API response times spiked to 4200ms (threshold: 500ms) at 2026-04-24 08:47 UTC. Pull traces from the last hour, compare to baseline, propose rollback.",
    priority: "HIGH",
    tag: "Incident",
    tagColor: "red",
    column: "backlog",
  },
  {
    id: "TICKET-4",
    title: "Customer churn post-mortem",
    description:
      "Cross-reference cancellation reasons from the last 30 days against product usage signals. Summarize top 3 friction points and link to the offending flows.",
    priority: "MEDIUM",
    tag: "Research",
    tagColor: "indigo",
    column: "backlog",
  },
  {
    id: "TICKET-5",
    title: "Refactor auth session handling",
    description:
      "Replace legacy cookie parser with the shared middleware. Preserve rolling-expiry behaviour and emit a deprecation metric for the old path.",
    priority: "LOW",
    tag: "Engineering",
    tagColor: "slate",
    column: "backlog",
  },
];

// ---------- Column config ----------
const COLUMNS = [
  { id: "backlog", label: "BACKLOG", dot: "#9ca3af", empty: null },
  {
    id: "in_progress",
    label: "IN PROGRESS",
    dot: "#3b82f6",
    empty: "Drag tickets here to start agents",
  },
  { id: "review", label: "REVIEW", dot: "#f59e0b", empty: "No tasks" },
  { id: "done", label: "DONE", dot: "#10b981", empty: "No tasks" },
];

// ---------- Tag palette ----------
const TAG_STYLES = {
  rose: { bg: "#fee2e2", fg: "#b91c1c" },
  red: { bg: "#dc2626", fg: "#ffffff" },
  indigo: { bg: "#e0e7ff", fg: "#4338ca" },
  slate: { bg: "#e2e8f0", fg: "#334155" },
  emerald: { bg: "#d1fae5", fg: "#047857" },
};

const PRIORITY_STYLES = {
  HIGH: { bg: "#dc2626", fg: "#ffffff" },
  MEDIUM: { bg: "#dbeafe", fg: "#1d4ed8" },
  LOW: { bg: "#f1f5f9", fg: "#475569" },
};

// ---------- Icons ----------
const Icon = ({ name, size = 18, stroke = 1.75, color = "currentColor" }) => {
  const props = {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: color,
    strokeWidth: stroke,
    strokeLinecap: "round",
    strokeLinejoin: "round",
  };
  switch (name) {
    case "search":
      return (
        <svg {...props}>
          <circle cx="11" cy="11" r="7" />
          <path d="m20 20-3.5-3.5" />
        </svg>
      );
    case "bell":
      return (
        <svg {...props}>
          <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
          <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        </svg>
      );
    case "terminal":
      return (
        <svg {...props}>
          <path d="m4 17 6-6-6-6" />
          <path d="M12 19h8" />
        </svg>
      );
    case "sessions":
      return (
        <svg {...props}>
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M3 10h18" />
          <path d="M8 4v6" />
        </svg>
      );
    case "board":
      return (
        <svg {...props}>
          <rect x="3" y="3" width="7" height="18" rx="1.5" />
          <rect x="14" y="3" width="7" height="10" rx="1.5" />
        </svg>
      );
    case "memory":
      return (
        <svg {...props}>
          <rect x="4" y="4" width="16" height="16" rx="2" />
          <path d="M9 9h6v6H9z" />
          <path d="M9 2v2M15 2v2M9 20v2M15 20v2M2 9h2M2 15h2M20 9h2M20 15h2" />
        </svg>
      );
    case "settings":
      return (
        <svg {...props}>
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h0a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h0a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v0a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
        </svg>
      );
    case "docs":
      return (
        <svg {...props}>
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
          <path d="M14 2v6h6" />
          <path d="M8 13h8M8 17h5" />
        </svg>
      );
    case "support":
      return (
        <svg {...props}>
          <circle cx="12" cy="12" r="9" />
          <path d="M9.1 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
          <path d="M12 17h.01" />
        </svg>
      );
    case "grip":
      return (
        <svg {...props}>
          <circle cx="9" cy="6" r="1" fill={color} stroke="none" />
          <circle cx="9" cy="12" r="1" fill={color} stroke="none" />
          <circle cx="9" cy="18" r="1" fill={color} stroke="none" />
          <circle cx="15" cy="6" r="1" fill={color} stroke="none" />
          <circle cx="15" cy="12" r="1" fill={color} stroke="none" />
          <circle cx="15" cy="18" r="1" fill={color} stroke="none" />
        </svg>
      );
    case "plus":
      return (
        <svg {...props}>
          <path d="M12 5v14M5 12h14" />
        </svg>
      );
    case "sparkle":
      return (
        <svg {...props}>
          <path d="M12 3v4M12 17v4M3 12h4M17 12h4M5.6 5.6l2.8 2.8M15.6 15.6l2.8 2.8M5.6 18.4l2.8-2.8M15.6 8.4l2.8-2.8" />
        </svg>
      );
    default:
      return null;
  }
};

// ---------- Sidebar ----------
const Sidebar = ({ active = "board" }) => {
  const items = [
    { id: "sessions", label: "Sessions", icon: "sessions" },
    { id: "board", label: "Board", icon: "board" },
    { id: "memory", label: "Memory Store", icon: "memory" },
    { id: "settings", label: "Settings", icon: "settings" },
  ];
  const footer = [
    { id: "docs", label: "API Docs", icon: "docs" },
    { id: "support", label: "Support", icon: "support" },
  ];

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="white" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <rect x="3" y="3" width="7" height="18" rx="1.5" />
            <rect x="14" y="3" width="7" height="10" rx="1.5" />
          </svg>
        </div>
        <div className="brand-text">
          <div className="brand-name">Managed Agents</div>
          <div className="brand-sub">kanban-demo</div>
        </div>
      </div>

      <nav className="nav">
        {items.map((it) => (
          <button
            key={it.id}
            className={`nav-item ${active === it.id ? "nav-item--active" : ""}`}
          >
            <Icon name={it.icon} size={17} />
            <span>{it.label}</span>
          </button>
        ))}
      </nav>

      <div className="nav nav--footer">
        {footer.map((it) => (
          <button key={it.id} className="nav-item">
            <Icon name={it.icon} size={17} />
            <span>{it.label}</span>
          </button>
        ))}
      </div>
    </aside>
  );
};

// ---------- Topbar ----------
const Topbar = () => (
  <div className="topbar">
    <div className="search">
      <Icon name="search" size={16} color="#9ca3af" />
      <input placeholder="Search tasks, sessions, or IDs…" />
      <span className="kbd">⌘K</span>
    </div>
    <div className="topbar-right">
      <button className="icon-btn" aria-label="Notifications">
        <Icon name="bell" size={18} />
        <span className="pulse-dot" />
      </button>
      <button className="icon-btn" aria-label="Terminal">
        <Icon name="terminal" size={18} />
      </button>
      <div className="workspace">DEMO-001</div>
      <div className="avatar">MA</div>
    </div>
  </div>
);

// ---------- Ticket card ----------
const TicketCard = ({ ticket, onDragStart, onDragEnd, dragging, agent }) => {
  const tagStyle = TAG_STYLES[ticket.tagColor] || TAG_STYLES.slate;
  const priStyle = PRIORITY_STYLES[ticket.priority] || PRIORITY_STYLES.LOW;

  return (
    <div
      className={`card ${dragging ? "card--dragging" : ""} ${
        agent ? "card--agent" : ""
      }`}
      draggable
      onDragStart={(e) => onDragStart(e, ticket.id)}
      onDragEnd={onDragEnd}
    >
      {agent && (
        <div className="agent-strip">
          <div
            className="agent-strip__fill"
            style={{ width: `${agent.progress}%` }}
          />
        </div>
      )}
      <div className="card__head">
        <span className="ticket-id">{ticket.id}</span>
        <span
          className="priority"
          style={{ background: priStyle.bg, color: priStyle.fg }}
        >
          {ticket.priority}
        </span>
      </div>
      <div className="card__title">{ticket.title}</div>
      <div className="card__desc">{ticket.description}</div>
      <div className="card__foot">
        <span
          className="tag"
          style={{ background: tagStyle.bg, color: tagStyle.fg }}
        >
          {ticket.tag}
        </span>
        {agent ? (
          <span className="agent-meta">
            <span className="agent-dot" />
            {agent.status}
          </span>
        ) : (
          <span className="grip">
            <Icon name="grip" size={14} color="#9ca3af" />
          </span>
        )}
      </div>
    </div>
  );
};

// ---------- Column ----------
const Column = ({
  column,
  tickets,
  agents,
  onDragStart,
  onDragEnd,
  onDragOver,
  onDragLeave,
  onDrop,
  dragOverColumn,
  draggingId,
  compact,
}) => {
  const count = tickets.length;
  const isOver = dragOverColumn === column.id;

  return (
    <div
      className={`column ${isOver ? "column--over" : ""} ${
        compact ? "column--compact" : ""
      }`}
      onDragOver={(e) => onDragOver(e, column.id)}
      onDragLeave={(e) => onDragLeave(e, column.id)}
      onDrop={(e) => onDrop(e, column.id)}
    >
      <div className="column__head">
        <span className="column__dot" style={{ background: column.dot }} />
        <span className="column__label">{column.label}</span>
        <span className="column__count">{count}</span>
      </div>

      <div className="column__body">
        {tickets.map((t) => (
          <TicketCard
            key={t.id}
            ticket={t}
            onDragStart={onDragStart}
            onDragEnd={onDragEnd}
            dragging={draggingId === t.id}
            agent={agents[t.id]}
          />
        ))}

        {tickets.length === 0 && column.empty && (
          <div className={`empty ${isOver ? "empty--over" : ""}`}>
            {column.empty}
          </div>
        )}
        {tickets.length === 0 && !column.empty && (
          <div className={`empty-spacer ${isOver ? "empty--over" : ""}`} />
        )}
      </div>
    </div>
  );
};

// ---------- Main App ----------
const App = () => {
  const [tweaks, setTweak] = useTweaks(/*EDITMODE-BEGIN*/{
    "density": "cozy",
    "accent": "indigo",
    "showAgents": true,
    "agentSpeed": 1
  }/*EDITMODE-END*/);

  const [tickets, setTickets] = useState(SEED_TICKETS);
  const [draggingId, setDraggingId] = useState(null);
  const [dragOverColumn, setDragOverColumn] = useState(null);
  const [agents, setAgents] = useState({}); // id -> {progress, status}
  const [toast, setToast] = useState(null);

  // Accent color swap
  useEffect(() => {
    const root = document.documentElement;
    const map = {
      indigo: "#4f46e5",
      emerald: "#059669",
      slate: "#334155",
      rose: "#e11d48",
    };
    root.style.setProperty("--accent", map[tweaks.accent] || map.indigo);
  }, [tweaks.accent]);

  // Agent progress tick
  useEffect(() => {
    if (!tweaks.showAgents) return;
    const iv = setInterval(() => {
      setAgents((prev) => {
        const next = { ...prev };
        let changed = false;
        for (const id of Object.keys(next)) {
          const a = next[id];
          if (a.progress >= 100) continue;
          const step = 2.5 * (tweaks.agentSpeed || 1);
          const p = Math.min(100, a.progress + step);
          let status = a.status;
          if (p < 25) status = "Analyzing…";
          else if (p < 55) status = "Fetching context…";
          else if (p < 85) status = "Drafting solution…";
          else if (p < 100) status = "Finalizing…";
          else status = "Ready for review";
          next[id] = { progress: p, status };
          changed = true;
        }
        return changed ? next : prev;
      });
    }, 220);
    return () => clearInterval(iv);
  }, [tweaks.showAgents, tweaks.agentSpeed]);

  // Auto-move to REVIEW when agent completes
  useEffect(() => {
    const done = Object.entries(agents).filter(([, a]) => a.progress >= 100);
    if (done.length === 0) return;
    const doneIds = new Set(done.map(([id]) => id));
    setTickets((ts) =>
      ts.map((t) => (doneIds.has(t.id) && t.column === "in_progress" ? { ...t, column: "review" } : t))
    );
    // Clear agents for moved tickets after a brief pause
    const tm = setTimeout(() => {
      setAgents((prev) => {
        const next = { ...prev };
        for (const id of doneIds) delete next[id];
        return next;
      });
      flash(`${doneIds.size} ticket${doneIds.size > 1 ? "s" : ""} ready for review`);
    }, 700);
    return () => clearTimeout(tm);
  }, [agents]);

  const flash = useCallback((msg) => {
    setToast(msg);
    setTimeout(() => setToast(null), 2600);
  }, []);

  // ---- DnD ----
  const onDragStart = useCallback((e, id) => {
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", id);
    // Defer so the drag image captures the pre-styled card
    setTimeout(() => setDraggingId(id), 0);
  }, []);

  const onDragEnd = useCallback(() => {
    setDraggingId(null);
    setDragOverColumn(null);
  }, []);

  const onDragOver = useCallback((e, colId) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    setDragOverColumn(colId);
  }, []);

  const onDragLeave = useCallback((e, colId) => {
    // Only clear if we truly left the column (not a child)
    if (e.currentTarget.contains(e.relatedTarget)) return;
    setDragOverColumn((c) => (c === colId ? null : c));
  }, []);

  const onDrop = useCallback(
    (e, colId) => {
      e.preventDefault();
      const id = e.dataTransfer.getData("text/plain") || draggingId;
      if (!id) return;
      setTickets((ts) =>
        ts.map((t) => (t.id === id ? { ...t, column: colId } : t))
      );
      // Start an agent if moved to in_progress
      if (colId === "in_progress" && tweaks.showAgents) {
        setAgents((prev) =>
          prev[id] ? prev : { ...prev, [id]: { progress: 2, status: "Spinning up agent…" } }
        );
        flash(`Agent dispatched for ${id}`);
      } else if (colId !== "in_progress") {
        // Stop any running agent
        setAgents((prev) => {
          if (!prev[id]) return prev;
          const n = { ...prev };
          delete n[id];
          return n;
        });
      }
      setDraggingId(null);
      setDragOverColumn(null);
    },
    [draggingId, tweaks.showAgents, flash]
  );

  const byColumn = useMemo(() => {
    const m = Object.fromEntries(COLUMNS.map((c) => [c.id, []]));
    for (const t of tickets) (m[t.column] || m.backlog).push(t);
    return m;
  }, [tickets]);

  const compact = tweaks.density === "compact";

  return (
    <div className={`app ${compact ? "app--compact" : ""}`}>
      <Sidebar />
      <div className="main">
        <Topbar />
        <div className="content">
          <header className="page-head">
            <div>
              <h1>Development Board</h1>
              <p>Managed Agents — Drag tickets to "In Progress" to start an agent</p>
            </div>
            <div className="status-chip">
              <span className="status-chip__dot" />
              Agents Online
            </div>
          </header>

          <div className="board">
            {COLUMNS.map((col) => (
              <Column
                key={col.id}
                column={col}
                tickets={byColumn[col.id] || []}
                agents={agents}
                onDragStart={onDragStart}
                onDragEnd={onDragEnd}
                onDragOver={onDragOver}
                onDragLeave={onDragLeave}
                onDrop={onDrop}
                dragOverColumn={dragOverColumn}
                draggingId={draggingId}
                compact={compact}
              />
            ))}
          </div>
        </div>
      </div>

      {toast && <div className="toast">{toast}</div>}

      <TweaksPanel title="Tweaks">
        <TweakSection label="Layout" />
        <TweakRadio
          label="Density"
          value={tweaks.density}
          onChange={(v) => setTweak("density", v)}
          options={["cozy", "compact"]}
        />
        <TweakSection label="Accent" />
        <TweakRadio
          label="Theme"
          value={tweaks.accent}
          onChange={(v) => setTweak("accent", v)}
          options={["indigo", "emerald", "slate", "rose"]}
        />
        <TweakSection label="Agents" />
        <TweakToggle
          label="Auto-run on In Progress"
          value={tweaks.showAgents}
          onChange={(v) => setTweak("showAgents", v)}
        />
        <TweakSlider
          label="Agent speed"
          value={tweaks.agentSpeed}
          onChange={(v) => setTweak("agentSpeed", v)}
          min={0.25}
          max={3}
          step={0.25}
          unit="×"
        />
      </TweaksPanel>
    </div>
  );
};

ReactDOM.createRoot(document.getElementById("root")).render(<App />);
