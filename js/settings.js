let ffmpegInterval = null;

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>\"']/g, char => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"
    }[char]));
}
let destinationsList = [];
let supabaseEnabledOnServer = false;

function showToast(message, type = "success") {
    const container = document.getElementById("toast-container");
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.innerHTML = `
        <span>${message}</span>
        <button class="toast-close" onclick="this.parentElement.remove()">&times;</button>
    `;
    container.appendChild(toast);
    setTimeout(() => {
        toast.style.opacity = '0';
        setTimeout(() => toast.remove(), 300);
    }, 4000);
}

function triggerFilePicker(id) {
    document.getElementById(id).click();
}

async function handleFileUpload(input, targetInputId) {
    if (input.files.length === 0) return;
    const file = input.files[0];
    
    if (file.size > 60 * 1024 * 1024) {
        showToast("File is too large! Max local upload is 60MB. For 50GB files, use Google Drive!", "danger");
        input.value = "";
        return;
    }
    
    showToast(`Uploading ${file.name}...`);
    const formData = new FormData();
    formData.append("file", file);
    
    try {
        const response = await fetch("/api/upload", {
            method: "POST",
            body: formData
        });
        const data = await response.json();
        if (data.success) {
            showToast("File uploaded successfully!");
            document.getElementById(targetInputId).value = data.url;
        } else {
            showToast(`Upload failed: ${data.error}`, "danger");
        }
    } catch (err) {
        showToast("Error uploading file.", "danger");
    }
    input.value = "";
}

async function loadConfig() {
    try {
        const response = await fetch("/api/config", { cache: "no-store" });
        if (!response.ok) throw new Error(`Configuration request failed (${response.status}).`);
        const config = await response.json();
        const storage = config.storage_status || {};
        supabaseEnabledOnServer = storage.supabase_enabled === true;
        const missingEnv = [];
        if (!storage.supabase_url_set) missingEnv.push("SUPABASE_URL");
        if (!storage.supabase_key_set) missingEnv.push("SUPABASE_KEY");
        const warningBanner = document.getElementById("supabase-env-warning");
        if (warningBanner) {
            if (!supabaseEnabledOnServer) {
                const detail = missingEnv.length
                    ? `Missing Render environment variable(s): ${missingEnv.join(", ")}.`
                    : "SUPABASE_ENABLED is false.";
                warningBanner.textContent = `Supabase is NOT active on this server. ${detail} Settings are only saved on temporary Render disk and will reset on restart/redeploy. Add them in Render -> Environment, then redeploy.`;
                warningBanner.style.display = "block";
            } else {
                warningBanner.style.display = "none";
            }
        }
        const storageStatus = document.getElementById("storage-status");
        if (storageStatus) {
            storageStatus.textContent = storage.supabase_enabled
                ? (storage.supabase_last_error || (storage.supabase_last_sync
                    ? `Supabase synced ${new Date(storage.supabase_last_sync * 1000).toLocaleString()}`
                    : "Supabase is waiting for its first sync."))
                : "Local storage only. Supabase is NOT active on this server (set SUPABASE_URL & SUPABASE_KEY in Render Environment).";
        }
        
        const s = config.settings || {};
        document.getElementById("default-quality").value = s.quality || "copy";
        document.getElementById("auto-ping-url").value = s.auto_ping_url || "";
        document.getElementById("loop-current-video").checked = s.loop_current_video || false;
        document.getElementById("budget-mode").checked = s.budget_mode !== false;
        
        // 50GB Drive Sharding settings
        if (document.getElementById("auto-shard-drive")) {
            document.getElementById("auto-shard-drive").checked = s.auto_shard_drive !== false;
        }
        if (document.getElementById("shard-duration-minutes")) {
            document.getElementById("shard-duration-minutes").value = s.shard_duration_minutes || 30;
        }
        
        // Break Mode configs
        document.getElementById("break-mode").checked = s.break_mode || false;
        document.getElementById("break-video").value = s.break_video_url || "";
        document.getElementById("break-image").value = s.break_image_url || "";
        document.getElementById("intro-video").value = s.intro_video_url || "";
        document.getElementById("intro-enabled").checked = s.intro_enabled === true;
        document.getElementById("ending-video").value = s.ending_video_url || "";
        document.getElementById("outro-enabled").checked = s.outro_enabled === true;
        
        // GitHub configurations
        const gh = s.github_backup || {};
        document.getElementById("git-enabled").checked = gh.enabled || false;
        document.getElementById("git-repo").value = gh.repo || "";
        document.getElementById("git-branch").value = gh.branch || "main";
        document.getElementById("git-path").value = gh.path || "stoud-config.json";
        document.getElementById("git-token").value = "";
        const ghHint = gh.token_hint ? ` (${gh.token_hint})` : "";
        document.getElementById("git-token").placeholder = gh.token_configured ? `Saved${ghHint} — leave blank to keep` : "GitHub token";
        
        toggleGitFields();
        
        // Destinations
        destinationsList = s.destinations || [];
        renderDestinations();
    } catch (err) {
        showToast("Failed to load configuration from backend.", "danger");
    }
}

function renderDestinations() {
    const tbody = document.getElementById("destinations-tbody");
    tbody.innerHTML = "";
    
    if (destinationsList.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="4" style="text-align: center; color: var(--text-secondary); padding: 1.5rem;">
                    No ingestion platforms configured. Add one to start streaming.
                </td>
            </tr>
        `;
        return;
    }
    
    destinationsList.forEach((d, index) => {
        const isTwitch = (d.name || "").toLowerCase().includes("twitch");
        const urlPlaceholder = isTwitch ? "rtmp://live.twitch.tv/app (auto)" : "rtmp://...";
        const keyHint = d.stream_key_hint ? ` (${escapeHtml(d.stream_key_hint)})` : "";
        const keyPlaceholder = d.stream_key_configured ? `Saved${keyHint} — leave blank to keep` : "Paste stream key";
        const badgeColor = supabaseEnabledOnServer ? "#34d399" : "#fbbf24";
        const badgeText = supabaseEnabledOnServer
            ? `Saved in Supabase${keyHint}`
            : `Saved locally only${keyHint}`;
        const tr = document.createElement("tr");
        tr.innerHTML = `
            <td data-label="Platform">
                <input type="text" class="form-control d-name" style="padding: 0.4rem 0.8rem; font-size: 0.85rem;" placeholder="e.g. YouTube" value="${escapeHtml(d.name)}">
            </td>
            <td data-label="RTMP Ingest URL">
                <input type="text" class="form-control d-url" style="padding: 0.4rem 0.8rem; font-size: 0.85rem; font-family: var(--font-mono)" placeholder="${urlPlaceholder}" value="${escapeHtml(d.rtmp_url)}">
            </td>
            <td data-label="Stream Key">
                <input type="text" class="form-control d-key" autocomplete="off" spellcheck="false" data-lpignore="true" data-1p-ignore="true" style="padding: 0.4rem 0.8rem; font-size: 0.85rem; font-family: var(--font-mono)" placeholder="${keyPlaceholder}" value="">
                ${d.stream_key_configured ? `<div style="font-size:0.72rem;color:${badgeColor};margin-top:0.2rem;">${badgeText}</div>` : ''}
            </td>
            <td data-label="Active / Delete" style="text-align: center; vertical-align: middle;">
                <div style="display: flex; gap: 0.75rem; align-items: center; justify-content: flex-start;">
                    <input type="checkbox" class="d-enabled" style="width:18px; height:18px; cursor:pointer;" ${d.enabled ? "checked" : ""}>
                    <button class="btn btn-danger btn-sm" style="padding: 0.25rem 0.55rem; background: var(--danger-color);" onclick="deleteDestinationRow(${index})">&times;</button>
                </div>
            </td>
        `;
        tbody.appendChild(tr);
    });
}

function addNewDestinationRow() {
    syncDestinationsFromDOM();
    destinationsList.push({
        id: "dest-" + Date.now(),
        name: "",
        rtmp_url: "",
        stream_key: "",
        enabled: true
    });
    renderDestinations();
}

function addTwitchDestination() {
    syncDestinationsFromDOM();
    if (destinationsList.some(d => (d.rtmp_url || "").includes("twitch.tv"))) {
        showToast("Twitch is already configured.");
        return;
    }
    destinationsList.push({
        id: crypto.randomUUID(),
        name: "Twitch",
        rtmp_url: "rtmp://live.twitch.tv/app",
        stream_key: "",
        enabled: false
    });
    renderDestinations();
}

function deleteDestinationRow(index) {
    syncDestinationsFromDOM();
    destinationsList.splice(index, 1);
    renderDestinations();
}

function syncDestinationsFromDOM() {
    const tbody = document.getElementById("destinations-tbody");
    const rows = tbody.querySelectorAll("tr");
    if (rows.length === 0 || destinationsList.length === 0) return;
    
    rows.forEach((tr, index) => {
        const nameInput = tr.querySelector(".d-name");
        const urlInput = tr.querySelector(".d-url");
        const keyInput = tr.querySelector(".d-key");
        const enabledInput = tr.querySelector(".d-enabled");
        
        if (nameInput && destinationsList[index]) {
            const nameVal = nameInput.value.trim();
            let urlVal = urlInput.value.trim();
            if (!urlVal && nameVal.toLowerCase().includes("twitch")) {
                urlVal = "rtmp://live.twitch.tv/app";
            }
            destinationsList[index].name = nameVal;
            destinationsList[index].rtmp_url = urlVal;
            destinationsList[index].stream_key = keyInput.value.trim();
            destinationsList[index].enabled = enabledInput.checked;
        }
    });
}

function toggleGitFields() {
    const enabled = document.getElementById("git-enabled").checked;
    document.getElementById("git-fields-container").style.display = enabled ? "flex" : "none";
}

function toggleBreakModeUI() {}

async function checkFFmpegStatus() {
    try {
        const response = await fetch("/api/status");
        const data = await response.json();
        const status = data.ffmpeg;
        const descr = document.getElementById("ffmpeg-status-descr");
        const btn = document.getElementById("ffmpeg-btn");
        
        descr.innerText = `Current Status: ${status}`;
        
        if (status === "Not Installed" || status === "Download Failed" || status === "Extraction Failed") {
            btn.style.display = "block";
            btn.disabled = false;
            clearInterval(ffmpegInterval);
        } else if (status.startsWith("Downloading") || status.startsWith("Extracting")) {
            btn.style.display = "block";
            btn.innerText = "Processing Setup...";
            btn.disabled = true;
            if (!ffmpegInterval) {
                ffmpegInterval = setInterval(checkFFmpegStatus, 1500);
            }
        } else {
            btn.style.display = "none";
            clearInterval(ffmpegInterval);
        }
    } catch (err) {
        console.error("Error reading FFmpeg status:", err);
    }
}

async function downloadFFmpeg() {
    try {
        const response = await fetch("/api/ffmpeg/download", { method: "POST" });
        const data = await response.json();
        if (data.success) {
            showToast("FFmpeg Setup triggered. Check progress.");
            checkFFmpegStatus();
            ffmpegInterval = setInterval(checkFFmpegStatus, 1500);
        }
    } catch (err) {
        showToast("Error triggering download.", "danger");
    }
}

async function saveAllSettings() {
    syncDestinationsFromDOM();
    
    const quality = document.getElementById("default-quality").value;
    const auto_ping_url = document.getElementById("auto-ping-url").value.trim();
    const loop_current_video = document.getElementById("loop-current-video").checked;
    const budget_mode = document.getElementById("budget-mode").checked;
    
    const auto_shard_drive = document.getElementById("auto-shard-drive") ? document.getElementById("auto-shard-drive").checked : true;
    const shard_duration_minutes = document.getElementById("shard-duration-minutes") ? parseInt(document.getElementById("shard-duration-minutes").value) : 30;
    
    // Break mode
    const break_mode = document.getElementById("break-mode").checked;
    const break_video_url = document.getElementById("break-video").value.trim();
    const break_image_url = document.getElementById("break-image").value.trim();
    const intro_enabled = document.getElementById("intro-enabled").checked;
    const intro_video_url = document.getElementById("intro-video").value.trim();
    const outro_enabled = document.getElementById("outro-enabled").checked;
    const ending_video_url = document.getElementById("ending-video").value.trim();
    
    // GitHub
    const git_enabled = document.getElementById("git-enabled").checked;
    const git_repo = document.getElementById("git-repo").value.trim();
    const git_branch = document.getElementById("git-branch").value.trim();
    const git_path = document.getElementById("git-path").value.trim();
    const git_token = document.getElementById("git-token").value.trim();
    
    const payload = {
        destinations: destinationsList,
        quality,
        loop_current_video,
        budget_mode,
        auto_shard_drive,
        shard_duration_minutes,
        auto_ping_url,
        break_mode,
        break_video_url,
        break_image_url,
        intro_enabled,
        intro_video_url,
        outro_enabled,
        ending_video_url,
        github_backup: {
            enabled: git_enabled,
            repo: git_repo,
            branch: git_branch || "main",
            path: git_path || "stoud-config.json",
            token: git_token
        }
    };
    
    const saveButton = document.getElementById("save-settings-button");
    saveButton.disabled = true;
    saveButton.textContent = "Saving settings...";
    try {
        const response = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const data = await response.json();
        if (response.ok && data.success) {
            if (supabaseEnabledOnServer) {
                showToast("Settings saved to Supabase!");
            } else {
                showToast("Saved locally only — set SUPABASE_URL & SUPABASE_KEY in Render Environment.", "warning");
            }
            loadConfig();
        } else {
            showToast(data.error || "Failed to save settings.", "danger");
        }
    } catch (err) {
        showToast("Error connecting to server.", "danger");
    } finally {
        saveButton.disabled = false;
        saveButton.textContent = "Save Configuration Changes";
    }
}

async function syncStorageNow() {
    const status = document.getElementById("storage-status");
    status.textContent = "Syncing from Supabase...";
    try {
        const response = await fetch("/api/config/sync", { method: "POST" });
        const data = await response.json();
        if (!response.ok || !data.success) throw new Error(data.error || "Sync failed.");
        await loadConfig();
    } catch (error) {
        status.textContent = error.message;
    }
}

async function syncConfigNow() {
    const button = document.getElementById("git-sync-button");
    const status = document.getElementById("git-sync-status");
    button.disabled = true;
    button.textContent = "Syncing...";
    status.textContent = "Checking GitHub configuration backup...";
    try {
        const response = await fetch("/api/config/sync", { method: "POST" });
        const data = await response.json();
        if (!response.ok || !data.success) throw new Error(data.error || "Sync failed.");
        status.textContent = "Configuration synced from GitHub.";
        showToast("Configuration synced.");
        await loadConfig();
    } catch (err) {
        status.textContent = err.message || "GitHub sync failed.";
        showToast(status.textContent, "danger");
    } finally {
        button.disabled = false;
        button.textContent = "Sync now";
    }
}

async function loadGoogleOAuthStatus() {
    const statusEl = document.getElementById("google-oauth-status");
    const tableErrEl = document.getElementById("google-oauth-table-error");
    const redirectEl = document.getElementById("google-oauth-redirect-uri");
    const clientIdInput = document.getElementById("google-client-id");
    const clientSecretInput = document.getElementById("google-client-secret");
    const secretSavedBadge = document.getElementById("google-client-secret-saved");
    const connectBtn = document.getElementById("google-oauth-connect-btn");
    const disconnectBtn = document.getElementById("google-oauth-disconnect-btn");
    if (!statusEl) return;
    try {
        const response = await fetch("/api/auth/google/status", { cache: "no-store" });
        const data = await response.json();
        if (redirectEl) redirectEl.textContent = data.redirect_uri || "";
        if (clientIdInput && data.client_id && !clientIdInput.value) {
            clientIdInput.value = data.client_id;
        }
        if (clientSecretInput) {
            clientSecretInput.value = "";
            const secHint = data.client_secret_hint ? ` (${data.client_secret_hint})` : "";
            clientSecretInput.placeholder = data.client_secret_configured ? `Saved${secHint} — leave blank to keep` : "GOCSPX-...";
        }
        if (secretSavedBadge) {
            const secHint = data.client_secret_hint ? ` (${data.client_secret_hint})` : "";
            secretSavedBadge.style.display = data.client_secret_configured ? "block" : "none";
            secretSavedBadge.style.color = data.supabase_enabled ? "#34d399" : "#fbbf24";
            secretSavedBadge.textContent = data.supabase_enabled
                ? `Saved in Supabase stoud_gcloud${secHint}`
                : `Saved locally only${secHint} — set SUPABASE_URL & SUPABASE_KEY on Render`;
        }
        if (tableErrEl) {
            if (data.gcloud_table_error) {
                tableErrEl.textContent = data.gcloud_table_error;
                tableErrEl.style.display = "block";
            } else {
                tableErrEl.style.display = "none";
            }
        }
        if (!data.configured) {
            statusEl.textContent = "Optional — not configured. Paste Client ID & Secret below to save in Supabase stoud_gcloud (or set env vars).";
            statusEl.style.color = "var(--text-secondary)";
            if (connectBtn) connectBtn.style.display = "none";
            if (disconnectBtn) disconnectBtn.style.display = "none";
        } else if (data.connected) {
            const srcLabel = data.source || (data.supabase_enabled ? "stoud_gcloud" : "local");
            statusEl.textContent = data.email
                ? `Connected to Google Drive as ${data.email} (storage: ${srcLabel}).`
                : `Connected to Google Drive (storage: ${srcLabel}).`;
            statusEl.style.color = data.supabase_enabled ? "#34d399" : "#fbbf24";
            if (connectBtn) {
                connectBtn.textContent = "Reconnect Google Drive";
                connectBtn.style.display = "inline-flex";
            }
            if (disconnectBtn) disconnectBtn.style.display = "inline-flex";
        } else {
            const srcLabel = data.source || (data.supabase_enabled ? "stoud_gcloud" : "local");
            statusEl.textContent = `Ready to connect (storage: ${srcLabel}). Click Connect Google Drive to sign in.`;
            statusEl.style.color = "var(--text-secondary)";
            if (connectBtn) {
                connectBtn.textContent = "Connect Google Drive";
                connectBtn.style.display = "inline-flex";
            }
            if (disconnectBtn) disconnectBtn.style.display = "none";
        }
    } catch (err) {
        statusEl.textContent = "Could not check Google OAuth status.";
    }
}

async function saveGoogleOAuthCredentials() {
    const client_id = (document.getElementById("google-client-id")?.value || "").trim();
    const client_secret = (document.getElementById("google-client-secret")?.value || "").trim();
    if (!client_id) {
        showToast("Please enter a Google Client ID.", "danger");
        return;
    }
    try {
        const response = await fetch("/api/auth/google/credentials", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ client_id, client_secret })
        });
        const data = await response.json();
        if (response.ok && data.success) {
            if (!data.supabase_enabled) {
                showToast("Saved locally only — set SUPABASE_URL & SUPABASE_KEY in Render Environment to persist in stoud_gcloud.", "warning");
            } else if (data.gcloud_table_error) {
                showToast("Saved locally (check stoud_gcloud table error).", "warning");
            } else {
                showToast("Google OAuth credentials saved to stoud_gcloud!");
            }
            loadGoogleOAuthStatus();
        } else {
            showToast(data.error || "Failed to save Google OAuth credentials.", "danger");
        }
    } catch (err) {
        showToast("Error saving Google OAuth credentials.", "danger");
    }
}

async function disconnectGoogleOAuth() {
    try {
        const response = await fetch("/api/auth/google/disconnect", { method: "POST" });
        const data = await response.json();
        if (response.ok && data.success) {
            showToast("Google Drive disconnected.");
            loadGoogleOAuthStatus();
        } else {
            showToast("Failed to disconnect Google Drive.", "danger");
        }
    } catch (err) {
        showToast("Error disconnecting Google Drive.", "danger");
    }
}

// Show toast after OAuth callback redirect
(function handleOAuthRedirectParam() {
    const params = new URLSearchParams(window.location.search);
    const status = params.get("google_oauth");
    if (status === "connected") {
        showToast("Google Drive connected!");
        window.history.replaceState({}, "", window.location.pathname);
    } else if (status === "error") {
        const reason = params.get("reason") || "unknown";
        showToast(`Google OAuth failed: ${reason}`, "danger");
        window.history.replaceState({}, "", window.location.pathname);
    }
})();

// Initialise
loadConfig();
loadGoogleOAuthStatus();
checkFFmpegStatus();
