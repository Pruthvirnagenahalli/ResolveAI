const TOKEN_KEY = "resolveai_token";

const state = {
  user: null,
  agents: [],
  currentView: "dashboard",
  selectedTicketId: null,
  page: 1,
  pageSize: 10,
  filters: {
    search: "",
    status: "",
    category: "",
    priority: "",
    assigned_to: "",
    overdue_only: false,
  },
};

function getToken() {
  return localStorage.getItem(TOKEN_KEY);
}

function setToken(token) {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

function showToast(message) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3500);
}

function resetSessionState() {
  setToken(null);
  state.user = null;
  state.agents = [];
  state.selectedTicketId = null;
  state.page = 1;
  state.filters = {
    search: "",
    status: "",
    category: "",
    priority: "",
    assigned_to: "",
    overdue_only: false,
  };
  const filterForm = document.getElementById("filter-form");
  if (filterForm) filterForm.reset();
}

async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, { ...options, headers });
  if (response.status === 401 && !path.includes("/auth/login")) {
    resetSessionState();
    renderAuthState();
  }

  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const data = await response.json();
      if (typeof data.detail === "string") {
        detail = data.detail;
      } else if (Array.isArray(data.detail)) {
        detail = data.detail.map((err) => err.msg || "Validation error").join("; ");
      }
    } catch {
      // Ignore non-JSON error body
    }
    throw new Error(detail);
  }

  if (response.status === 204) {
    return null;
  }
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return response.json();
  }
  return response.text();
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}

function formatDate(isoString) {
  if (!isoString) return "-";
  return new Date(isoString).toLocaleString();
}

function priorityPillClass(priority) {
  switch (priority) {
    case "Critical":
      return "pill-danger";
    case "High":
      return "pill-warning";
    case "Medium":
      return "pill-info";
    default:
      return "pill-muted";
  }
}

function statusPillClass(status) {
  switch (status) {
    case "Resolved":
    case "Closed":
      return "pill-success";
    case "In Progress":
      return "pill-warning";
    case "Pending":
      return "pill-muted";
    default:
      return "pill-info";
  }
}

function buildFilterQueryString(includePagination = true) {
  const params = new URLSearchParams();
  if (includePagination) {
    params.set("page", String(state.page));
    params.set("page_size", String(state.pageSize));
  }
  if (state.filters.search) params.set("search", state.filters.search);
  if (state.filters.status) params.set("status", state.filters.status);
  if (state.filters.category) params.set("category", state.filters.category);
  if (state.filters.priority) params.set("priority", state.filters.priority);
  if (state.filters.assigned_to && state.user?.role === "admin") {
    params.set("assigned_to", state.filters.assigned_to);
  }
  if (state.filters.overdue_only) params.set("overdue_only", "true");
  return params.toString();
}

async function checkDbHealth() {
  const pill = document.getElementById("db-pill");
  try {
    const res = await fetch("/health/db");
    if (res.ok) {
      pill.textContent = "DB: Connected";
      pill.className = "pill pill-success";
    } else {
      pill.textContent = "DB: Unavailable";
      pill.className = "pill pill-danger";
    }
  } catch {
    pill.textContent = "DB: Unavailable";
    pill.className = "pill pill-danger";
  }
}

function showView(viewName) {
  state.currentView = viewName;
  document.querySelectorAll(".view").forEach((el) => el.classList.add("hidden"));
  const target = document.getElementById(`${viewName}-view`);
  if (target) target.classList.remove("hidden");

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
}

function renderAuthState() {
  const isAuthed = Boolean(state.user);
  document.getElementById("auth-view").classList.toggle("hidden", isAuthed);
  document.getElementById("main-nav").classList.toggle("hidden", !isAuthed);
  document.getElementById("user-badge").classList.toggle("hidden", !isAuthed);

  if (!isAuthed) {
    document.querySelectorAll(".view").forEach((el) => el.classList.add("hidden"));
    return;
  }

  document.getElementById("user-name").textContent = state.user.full_name;
  document.getElementById("user-role").textContent = state.user.role;
  const isAdmin = state.user.role === "admin";
  document.getElementById("filter-agent-wrap").classList.toggle("hidden", !isAdmin);

  const dashTitle = document.getElementById("dashboard-title");
  const dashSub = document.getElementById("dashboard-subtitle");
  if (state.user.role === "admin") {
    dashTitle.textContent = "Admin Dashboard";
    dashSub.textContent = "Organization-wide support metrics, SLA alerts, and ticket distribution.";
  } else if (state.user.role === "agent") {
    dashTitle.textContent = "Agent Dashboard";
    dashSub.textContent = "Overview of support tickets assigned to you and active SLA deadlines.";
  } else {
    dashTitle.textContent = "My Support Dashboard";
    dashSub.textContent = "Track your submitted support requests and resolution progress.";
  }
}

function renderBreakdown(containerId, counts, total) {
  const container = document.getElementById(containerId);
  const entries = Object.entries(counts || {});
  if (!entries.length) {
    container.innerHTML = `<p class="muted">No data yet.</p>`;
    return;
  }
  container.innerHTML = entries
    .map(([label, count]) => {
      const pct = total > 0 ? Math.round((count / total) * 100) : 0;
      return `
        <div class="breakdown-row">
          <div class="breakdown-meta">
            <span>${escapeHtml(label)}</span>
            <span>${count} (${pct}%)</span>
          </div>
          <div class="bar-track">
            <div class="bar-fill" style="width: ${pct}%"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderTicketTable(containerId, tickets) {
  const container = document.getElementById(containerId);
  if (!tickets.length) {
    container.innerHTML = `<div class="empty-state">No tickets match the current view.</div>`;
    return;
  }

  const rows = tickets
    .map((ticket) => {
      const slaClass = ticket.sla.is_overdue
        ? "pill-danger"
        : ticket.status === "Resolved" || ticket.status === "Closed"
          ? "pill-success"
          : "pill-muted";
      return `
        <tr class="ticket-row" data-ticket-id="${ticket.id}">
          <td><strong>#${ticket.id}</strong></td>
          <td>${escapeHtml(ticket.title)}</td>
          <td>${escapeHtml(ticket.category)}</td>
          <td><span class="pill ${priorityPillClass(ticket.priority)}">${escapeHtml(ticket.priority)}</span></td>
          <td><span class="pill ${statusPillClass(ticket.status)}">${escapeHtml(ticket.status)}</span></td>
          <td><span class="pill ${slaClass}">${escapeHtml(ticket.sla.remaining_human)}</span></td>
          <td>${ticket.assigned_to ? `Agent #${ticket.assigned_to}` : "Unassigned"}</td>
          <td>${escapeHtml(formatDate(ticket.created_at))}</td>
        </tr>
      `;
    })
    .join("");

  container.innerHTML = `
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>Title</th>
            <th>Category</th>
            <th>Priority</th>
            <th>Status</th>
            <th>SLA</th>
            <th>Assignee</th>
            <th>Created</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;

  container.querySelectorAll("tr.ticket-row").forEach((row) => {
    row.addEventListener("click", () => {
      openTicketDetail(Number(row.dataset.ticketId));
    });
  });
}

async function loadAgentsIfAdmin() {
  if (state.user?.role !== "admin") {
    state.agents = [];
    return;
  }
  try {
    state.agents = await apiFetch("/api/v1/users/agents");
    const filterSelect = document.getElementById("filter-agent");
    filterSelect.innerHTML = `<option value="">All Agents</option>` +
      state.agents
        .map((a) => `<option value="${a.id}">${escapeHtml(a.full_name)} (#${a.id})</option>`)
        .join("");
    filterSelect.value = state.filters.assigned_to;
  } catch {
    state.agents = [];
  }
}

async function loadDashboard() {
  showView("dashboard");
  const [stats, recent] = await Promise.all([
    apiFetch("/api/v1/dashboard/stats"),
    apiFetch("/api/v1/tickets/?page=1&page_size=5"),
  ]);
  document.getElementById("stat-total").textContent = stats.total_tickets;
  document.getElementById("stat-open").textContent = stats.open_tickets;
  document.getElementById("stat-in-progress").textContent = stats.in_progress_tickets;
  document.getElementById("stat-resolved").textContent = stats.resolved_tickets;
  document.getElementById("stat-overdue").textContent = stats.overdue_tickets;

  renderBreakdown("priority-breakdown", stats.by_priority, stats.total_tickets);
  renderBreakdown("category-breakdown", stats.by_category, stats.total_tickets);
  renderTicketTable("recent-tickets-container", recent.items);
}

async function loadTickets() {
  showView("tickets");
  const qs = buildFilterQueryString(true);
  const data = await apiFetch(`/api/v1/tickets/?${qs}`);
  renderTicketTable("tickets-table-container", data.items);

  const pagination = document.getElementById("pagination-bar");
  const hasMultiple = data.total_pages > 1;
  pagination.classList.toggle("hidden", data.total === 0);
  document.getElementById("page-info").textContent =
    `Page ${data.page} of ${Math.max(data.total_pages, 1)} (${data.total} total)`;
  document.getElementById("prev-page-btn").disabled = data.page <= 1;
  document.getElementById("next-page-btn").disabled = !hasMultiple || data.page >= data.total_pages;
}

async function openTicketDetail(ticketId) {
  state.selectedTicketId = ticketId;
  showView("detail");

  if (state.user?.role === "admin" && !state.agents.length) {
    await loadAgentsIfAdmin();
  }

  const [ticket, history] = await Promise.all([
    apiFetch(`/api/v1/tickets/${ticketId}`),
    apiFetch(`/api/v1/tickets/${ticketId}/history`),
  ]);

  const matchedAgent = state.agents.find((a) => a.id === ticket.assigned_to);
  document.getElementById("detail-title").textContent = `#${ticket.id} — ${ticket.title}`;
  document.getElementById("detail-description").textContent = ticket.description;
  document.getElementById("detail-created-by").textContent = `User #${ticket.created_by}`;
  document.getElementById("detail-assigned-to").textContent = ticket.assigned_to
    ? (matchedAgent ? `${matchedAgent.full_name} (#${ticket.assigned_to})` : `Agent #${ticket.assigned_to}`)
    : "Unassigned";
  document.getElementById("detail-created-at").textContent = formatDate(ticket.created_at);
  document.getElementById("detail-updated-at").textContent = formatDate(ticket.updated_at);
  document.getElementById("detail-resolved-at").textContent = formatDate(ticket.resolved_at);
  document.getElementById("detail-sla-target").textContent = `${ticket.sla.sla_hours} hour(s)`;

  document.getElementById("detail-badges").innerHTML = `
    <span class="pill pill-muted">${escapeHtml(ticket.category)}</span>
    <span class="pill ${priorityPillClass(ticket.priority)}">${escapeHtml(ticket.priority)}</span>
    <span class="pill ${statusPillClass(ticket.status)}">${escapeHtml(ticket.status)}</span>
  `;

  const slaBox = document.getElementById("detail-sla-box");
  slaBox.className = `sla-box ${ticket.sla.is_overdue ? "overdue" : ""}`;
  slaBox.innerHTML = `
    <strong>${escapeHtml(ticket.sla.remaining_human)}</strong>
    <span class="muted">Due: ${escapeHtml(formatDate(ticket.sla.due_at))}</span>
    <span class="muted">Target: ${ticket.sla.sla_hours}h SLA</span>
  `;

  document.getElementById("detail-class-explanation").textContent =
    ticket.classification.explanation;
  const keywordsEl = document.getElementById("detail-keywords");
  keywordsEl.innerHTML = ticket.classification.matched_keywords.length
    ? ticket.classification.matched_keywords
        .map((kw) => `<span class="pill pill-info">${escapeHtml(kw)}</span>`)
        .join("")
    : `<span class="pill pill-muted">No keywords matched</span>`;
  document.getElementById("detail-suggestion").textContent =
    ticket.classification.suggested_resolution || "No suggested resolution available.";

  const historyEl = document.getElementById("detail-history");
  historyEl.innerHTML = history.length
    ? history
        .map((entry) => {
          const actor = entry.performed_by_name
            ? `${entry.performed_by_name} (#${entry.performed_by})`
            : `User #${entry.performed_by}`;
          const transition =
            entry.old_value != null
              ? `${entry.field_name || "field"}: "${entry.old_value}" -> "${entry.new_value}"`
              : entry.new_value || "";
          return `
            <div class="history-item">
              <div class="history-item-head">
                <strong>${escapeHtml(entry.action.replace("_", " "))}</strong>
                <span class="muted">${escapeHtml(formatDate(entry.created_at))}</span>
              </div>
              <div class="history-item-detail">
                By ${escapeHtml(actor)}${transition ? ` — ${escapeHtml(transition)}` : ""}
              </div>
            </div>
          `;
        })
        .join("")
    : `<p class="muted">No history recorded yet.</p>`;

  const canManage =
    state.user.role === "admin" ||
    (state.user.role === "agent" && ticket.assigned_to === state.user.id);
  const isAdmin = state.user.role === "admin";

  document.getElementById("agent-admin-controls").classList.toggle("hidden", !canManage);
  document.getElementById("admin-only-controls").classList.toggle("hidden", !isAdmin);

  if (canManage) {
    document.getElementById("detail-status-select").value = ticket.status;
    document.getElementById("edit-title").value = ticket.title;
    document.getElementById("edit-description").value = ticket.description;
    document.getElementById("edit-category").value = ticket.category;
    document.getElementById("edit-priority").value = ticket.priority;
  }

  if (isAdmin) {
    const assignSelect = document.getElementById("assign-agent-select");
    if (!state.agents.length) {
      assignSelect.innerHTML = `<option value="">No active agents found</option>`;
    } else {
      assignSelect.innerHTML =
        `<option value="">Select an agent...</option>` +
        state.agents
          .map(
            (a) =>
              `<option value="${a.id}">${escapeHtml(a.full_name)} (${escapeHtml(a.email)})</option>`
          )
          .join("");
      if (ticket.assigned_to) {
        assignSelect.value = String(ticket.assigned_to);
      }
    }
  }
}

async function exportCsv() {
  const qs = buildFilterQueryString(false);
  try {
    const csvText = await apiFetch(`/api/v1/tickets/export?${qs}`);
    const blob = new Blob([csvText], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "resolveai_tickets.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    showToast("CSV export downloaded.");
  } catch (err) {
    showToast(err.message);
  }
}

async function initializeSession() {
  if (!getToken()) {
    renderAuthState();
    return;
  }
  try {
    state.user = await apiFetch("/api/v1/auth/me");
    renderAuthState();
    await loadAgentsIfAdmin();
    await loadDashboard();
  } catch {
    setToken(null);
    state.user = null;
    renderAuthState();
  }
}

function wireEvents() {
  document.getElementById("tab-login").addEventListener("click", () => {
    document.getElementById("tab-login").classList.add("active");
    document.getElementById("tab-register").classList.remove("active");
    document.getElementById("login-form").classList.remove("hidden");
    document.getElementById("register-form").classList.add("hidden");
    document.getElementById("auth-error").classList.add("hidden");
  });

  document.getElementById("tab-register").addEventListener("click", () => {
    document.getElementById("tab-register").classList.add("active");
    document.getElementById("tab-login").classList.remove("active");
    document.getElementById("register-form").classList.remove("hidden");
    document.getElementById("login-form").classList.add("hidden");
    document.getElementById("auth-error").classList.add("hidden");
  });

  document.getElementById("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("auth-error");
    errEl.classList.add("hidden");
    try {
      const data = await apiFetch("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: document.getElementById("login-email").value,
          password: document.getElementById("login-password").value,
        }),
      });
      setToken(data.access_token);
      await initializeSession();
      showToast("Signed in successfully.");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("register-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("auth-error");
    errEl.classList.add("hidden");
    try {
      const email = document.getElementById("reg-email").value;
      const password = document.getElementById("reg-password").value;
      await apiFetch("/api/v1/auth/register", {
        method: "POST",
        body: JSON.stringify({
          full_name: document.getElementById("reg-name").value,
          email,
          password,
        }),
      });
      const tokenRes = await apiFetch("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      setToken(tokenRes.access_token);
      await initializeSession();
      showToast("Account registered and signed in.");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("logout-btn").addEventListener("click", () => {
    resetSessionState();
    renderAuthState();
    showToast("Signed out.");
  });

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const view = btn.dataset.view;
      if (view === "dashboard") await loadDashboard();
      if (view === "tickets") await loadTickets();
      if (view === "create") showView("create");
    });
  });

  document.getElementById("dash-new-ticket-btn").addEventListener("click", () => showView("create"));
  document.getElementById("list-new-ticket-btn").addEventListener("click", () => showView("create"));
  document.getElementById("view-all-tickets-btn").addEventListener("click", () => loadTickets());
  document.getElementById("back-from-create-btn").addEventListener("click", () => loadTickets());
  document.getElementById("back-to-list-btn").addEventListener("click", () => loadTickets());
  document.getElementById("dash-export-btn").addEventListener("click", exportCsv);
  document.getElementById("list-export-btn").addEventListener("click", exportCsv);

  document.getElementById("filter-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    state.page = 1;
    state.filters.search = document.getElementById("filter-search").value.trim();
    state.filters.status = document.getElementById("filter-status").value;
    state.filters.category = document.getElementById("filter-category").value;
    state.filters.priority = document.getElementById("filter-priority").value;
    state.filters.assigned_to = document.getElementById("filter-agent").value;
    state.filters.overdue_only = document.getElementById("filter-overdue").checked;
    await loadTickets();
  });

  document.getElementById("reset-filters-btn").addEventListener("click", async () => {
    state.page = 1;
    state.filters = {
      search: "",
      status: "",
      category: "",
      priority: "",
      assigned_to: "",
      overdue_only: false,
    };
    document.getElementById("filter-form").reset();
    await loadTickets();
  });

  document.getElementById("prev-page-btn").addEventListener("click", async () => {
    if (state.page > 1) {
      state.page -= 1;
      await loadTickets();
    }
  });

  document.getElementById("next-page-btn").addEventListener("click", async () => {
    state.page += 1;
    await loadTickets();
  });

  document.getElementById("create-ticket-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("create-error");
    errEl.classList.add("hidden");
    const payload = {
      title: document.getElementById("ticket-title").value,
      description: document.getElementById("ticket-description").value,
    };
    const category = document.getElementById("ticket-category").value;
    const priority = document.getElementById("ticket-priority").value;
    if (category) payload.category = category;
    if (priority) payload.priority = priority;

    try {
      const created = await apiFetch("/api/v1/tickets/", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      document.getElementById("create-ticket-form").reset();
      showToast(`Ticket #${created.id} created (${created.category} / ${created.priority}).`);
      await openTicketDetail(created.id);
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("status-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch(`/api/v1/tickets/${state.selectedTicketId}/status`, {
        method: "PATCH",
        body: JSON.stringify({
          status: document.getElementById("detail-status-select").value,
        }),
      });
      showToast("Ticket status updated.");
      await openTicketDetail(state.selectedTicketId);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("edit-ticket-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch(`/api/v1/tickets/${state.selectedTicketId}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: document.getElementById("edit-title").value,
          description: document.getElementById("edit-description").value,
          category: document.getElementById("edit-category").value,
          priority: document.getElementById("edit-priority").value,
        }),
      });
      showToast("Ticket updated.");
      await openTicketDetail(state.selectedTicketId);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("assign-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const agentId = Number(document.getElementById("assign-agent-select").value);
    if (!agentId) {
      showToast("Please select an agent.");
      return;
    }
    try {
      await apiFetch(`/api/v1/tickets/${state.selectedTicketId}/assign`, {
        method: "PATCH",
        body: JSON.stringify({ assigned_to: agentId }),
      });
      showToast("Ticket assigned.");
      await openTicketDetail(state.selectedTicketId);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("delete-ticket-btn").addEventListener("click", async () => {
    if (!confirm(`Delete ticket #${state.selectedTicketId}? This cannot be undone.`)) {
      return;
    }
    try {
      await apiFetch(`/api/v1/tickets/${state.selectedTicketId}`, { method: "DELETE" });
      showToast("Ticket deleted.");
      await loadTickets();
    } catch (err) {
      showToast(err.message);
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  checkDbHealth();
  await initializeSession();
});
