let cachedSchedules = [];

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>\"']/g, char => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"
    }[char]));
}

function showToast(message, type = "success") {
    const container = document.getElementById("toast-container");
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    const span = document.createElement("span");
    span.textContent = message;
    const closeBtn = document.createElement("button");
    closeBtn.className = "toast-close";
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", () => toast.remove());
    toast.append(span, closeBtn);
    container.appendChild(toast);
    setTimeout(() => {
        toast.style.opacity = '0';
        setTimeout(() => toast.remove(), 300);
    }, 4000);
}

function toLocalDateTimeInputValue(value) {
    const dt = value ? new Date(value) : new Date(Date.now() + 5 * 60000);
    if (isNaN(dt.getTime())) {
        const fallback = new Date(Date.now() + 5 * 60000);
        fallback.setMinutes(fallback.getMinutes() - fallback.getTimezoneOffset());
        return fallback.toISOString().slice(0, 16);
    }
    const local = new Date(dt.getTime() - dt.getTimezoneOffset() * 60000);
    return local.toISOString().slice(0, 16);
}

async function checkSupabaseStatus() {
    try {
        const response = await fetch("/api/config", { cache: "no-store" });
        if (!response.ok) return;
        const cfg = await response.json();
        const st = cfg.storage_status || {};
        const banner = document.getElementById("supabase-env-warning");
        const badge = document.getElementById("sched-sync-badge");
        if (!st.supabase_enabled) {
            if (banner) {
                banner.textContent = "Supabase is NOT active on this server (missing SUPABASE_URL / SUPABASE_KEY in Render Environment). Schedules will reset on restart/redeploy until connected.";
                banner.style.display = "block";
            }
            if (badge) {
                badge.textContent = "Local only (Supabase off)";
                badge.style.color = "#fbbf24";
            }
        } else {
            if (banner) banner.style.display = "none";
            if (badge) {
                badge.textContent = "Synced to Supabase stoud_config";
                badge.style.color = "#34d399";
            }
        }
    } catch (err) {
        console.error("Could not check storage status:", err);
    }
}

function openScheduleModal() {
    document.getElementById("sched-id").value = "";
    document.getElementById("sched-modal-title").textContent = "Create Stream Schedule";
    document.getElementById("sched-save-btn").textContent = "Save Schedule";
    document.getElementById("sched-name").value = "";
    document.getElementById("sched-url").value = "";
    document.getElementById("sched-repeat").value = "once";
    document.getElementById("source-type").value = "link";
    toggleSourceType();
    document.getElementById("sched-time").value = toLocalDateTimeInputValue(null);
    document.getElementById("schedule-modal").classList.add("active");
    loadPlaylistsDropdown();
}

async function editSchedule(id) {
    const sched = cachedSchedules.find(s => s.id === id);
    if (!sched) return;
    document.getElementById("sched-id").value = sched.id;
    document.getElementById("sched-modal-title").textContent = "Edit Schedule";
    document.getElementById("sched-save-btn").textContent = "Update Schedule";
    document.getElementById("sched-name").value = sched.name || "";
    document.getElementById("sched-repeat").value = sched.repeat || "once";
    document.getElementById("sched-time").value = toLocalDateTimeInputValue(sched.time);

    await loadPlaylistsDropdown();
    if ((sched.url || "").startsWith("playlist:")) {
        document.getElementById("source-type").value = "playlist";
        toggleSourceType();
        document.getElementById("sched-playlist").value = sched.url;
    } else {
        document.getElementById("source-type").value = "link";
        toggleSourceType();
        document.getElementById("sched-url").value = sched.url || "";
    }
    document.getElementById("schedule-modal").classList.add("active");
}

function closeScheduleModal() {
    document.getElementById("schedule-modal").classList.remove("active");
    document.getElementById("sched-id").value = "";
    document.getElementById("sched-name").value = "";
    document.getElementById("sched-url").value = "";
    document.getElementById("sched-repeat").value = "once";
}

function toggleSourceType() {
    const type = document.getElementById("source-type").value;
    const linkGroup = document.getElementById("link-source-group");
    const playlistGroup = document.getElementById("playlist-source-group");
    if (type === "link") {
        linkGroup.style.display = "flex";
        playlistGroup.style.display = "none";
    } else {
        linkGroup.style.display = "none";
        playlistGroup.style.display = "flex";
    }
}

async function loadPlaylistsDropdown() {
    try {
        const response = await fetch("/api/playlists", { cache: "no-store" });
        const playlists = await response.json();
        const dropdown = document.getElementById("sched-playlist");
        dropdown.replaceChildren();
        if (!playlists.length) {
            dropdown.add(new Option("No playlists found. Create one first.", ""));
            return;
        }
        playlists.forEach(p => {
            const count = Array.isArray(p.items) ? p.items.length : 0;
            dropdown.add(new Option(`${p.name} (${count} items)`, `playlist:${p.id}`));
        });
    } catch (err) {
        console.error("Error loading playlists:", err);
    }
}

async function loadSchedules() {
    try {
        const response = await fetch("/api/schedules", { cache: "no-store" });
        const schedules = await response.json();
        cachedSchedules = Array.isArray(schedules) ? schedules : [];
        const tbody = document.getElementById("schedules-table-body");

        if (cachedSchedules.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="6" style="text-align: center; color: var(--text-secondary); padding: 2.5rem;">
                        No schedules planned. Create one above to stream automatically.
                    </td>
                </tr>
            `;
            return;
        }

        tbody.innerHTML = "";
        cachedSchedules.forEach(s => {
            const row = document.createElement("tr");
            const url = String(s.url || "");
            let sourceHtml = `<span class="video-badge direct">Direct</span>`;
            if (url.startsWith("playlist:")) {
                sourceHtml = `<span class="video-badge gdrive">Playlist</span>`;
            } else if (url.includes("youtube.com") || url.includes("youtu.be")) {
                sourceHtml = `<span class="video-badge youtube">YouTube</span>`;
            } else if (url.includes("drive.google.com")) {
                sourceHtml = `<span class="video-badge gdrive">Drive</span>`;
            }

            let statusClass = "idle";
            if (s.status === "running") statusClass = "streaming";
            if (s.status === "completed") statusClass = "success";
            if (s.status === "failed") statusClass = "danger";

            const dt = new Date(s.time);
            const formattedTime = isNaN(dt.getTime()) ? String(s.time || "") : dt.toLocaleString();
            const repeatLabel = (s.repeat || "once").charAt(0).toUpperCase() + (s.repeat || "once").slice(1);
            const safeId = escapeHtml(s.id);

            row.innerHTML = `
                <td data-label="Schedule"><strong>${escapeHtml(s.name)}</strong></td>
                <td data-label="Source">
                    <div style="display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap;">
                        ${sourceHtml}
                        <span class="video-url" style="max-width: 240px;">${escapeHtml(url)}</span>
                    </div>
                </td>
                <td data-label="Start Time"><span style="font-family: var(--font-mono); font-size: 0.85rem;">${escapeHtml(formattedTime)}</span></td>
                <td data-label="Repeat"><span class="video-badge direct" style="background: rgba(92,169,230,0.14); color: #93c5fd;">${escapeHtml(repeatLabel)}</span></td>
                <td data-label="Status"><span class="video-badge ${statusClass}">${escapeHtml(s.status || "scheduled")}</span></td>
                <td data-label="Actions">
                    <div style="display: flex; gap: 0.45rem; flex-wrap: wrap;">
                        <button class="btn btn-primary btn-sm" onclick="runScheduleNow('${safeId}')">Stream Now</button>
                        <button class="btn btn-secondary btn-sm" onclick="editSchedule('${safeId}')">Edit</button>
                        <button class="btn btn-danger btn-sm" onclick="deleteSchedule('${safeId}')">Delete</button>
                    </div>
                </td>
            `;
            tbody.appendChild(row);
        });
    } catch (err) {
        console.error("Error loading schedules:", err);
    }
}

async function saveSchedule() {
    const id = document.getElementById("sched-id").value.trim();
    const name = document.getElementById("sched-name").value.trim();
    const type = document.getElementById("source-type").value;
    const rawTime = document.getElementById("sched-time").value;
    const repeat = document.getElementById("sched-repeat").value || "once";
    const url = type === "link"
        ? document.getElementById("sched-url").value.trim()
        : document.getElementById("sched-playlist").value;

    if (!name || !url || !rawTime) {
        showToast("Please enter all required fields.", "danger");
        return;
    }

    const parsed = new Date(rawTime);
    if (isNaN(parsed.getTime())) {
        showToast("Please enter a valid date and time.", "danger");
        return;
    }
    const time = parsed.toISOString();

    const payload = { name, url, time, repeat };
    if (id) payload.status = "scheduled";

    try {
        const response = await fetch(id ? `/api/schedules/${encodeURIComponent(id)}` : "/api/schedules", {
            method: id ? "PUT" : "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const data = await response.json();

        if (response.ok && data.success) {
            showToast(id ? "Schedule updated!" : "Schedule saved!");
            closeScheduleModal();
            loadSchedules();
        } else {
            showToast(`Failed: ${data.error || "Unknown error"}`, "danger");
        }
    } catch (err) {
        showToast("Error saving schedule.", "danger");
    }
}

async function runScheduleNow(id) {
    showToast("Launching schedule immediately...");
    try {
        const response = await fetch(`/api/schedules/${encodeURIComponent(id)}/run`, { method: "POST" });
        const data = await response.json();
        if (response.ok && data.success) {
            showToast("Schedule started streaming!");
            loadSchedules();
        } else {
            showToast(`Could not start: ${data.error || "Failed"}`, "danger");
        }
    } catch (err) {
        showToast("Error triggering schedule stream.", "danger");
    }
}

async function deleteSchedule(id) {
    if (!confirm("Are you sure you want to delete this schedule?")) return;
    try {
        const response = await fetch(`/api/schedules/${encodeURIComponent(id)}`, { method: "DELETE" });
        const data = await response.json();
        if (response.ok && data.success) {
            showToast("Schedule deleted.");
            loadSchedules();
        } else {
            showToast(data.error || "Failed to delete schedule.", "danger");
        }
    } catch (err) {
        showToast("Error deleting schedule.", "danger");
    }
}

// Initialise
checkSupabaseStatus();
loadSchedules();
setInterval(loadSchedules, 10000);
