let isStreaming = false;
let logCursor = 0;
let currentPlayingUrl = "";
let currentLoopState = false;
let savedDestinations = [];
let inspectDebounceTimer = null;
let inspectRequestController = null;
let statusRequestPending = false;
let statusPollTimer = null;
let lastQueueSignature = null;
let breakModeEnabled = false;
let portraitModeEnabled = false;
let inspectSequence = 0;

function showToast(message, type = "success") {
    const container = document.getElementById("toast-container");
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    const text = document.createElement("span");
    text.textContent = message;
    const close = document.createElement("button");
    close.className = "toast-close";
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss notification");
    close.textContent = "×";
    close.addEventListener("click", () => toast.remove());
    toast.append(text, close);
    container.appendChild(toast);
    setTimeout(() => {
        toast.style.opacity = '0';
        setTimeout(() => toast.remove(), 300);
    }, 4000);
}

function getYouTubeId(url) {
    const regExp = /^.*(youtu.be\/|v\/|u\/\w\/|embed\/|watch\?v=|\&v=)([^#\&\?]*).*/;
    const match = url.match(regExp);
    return (match && match[2].length === 11) ? match[2] : null;
}

function getGDriveId(url) {
    const match = url.match(/\/file\/d\/([a-zA-Z0-9_-]+)/) || url.match(/id=([a-zA-Z0-9_-]+)/);
    return match ? match[1] : null;
}

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>\"']/g, char => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"
    }[char]));
}

function updatePreviewPlayer(url, title) {
    const container = document.getElementById("preview-player-container");
    if (!url) {
        container.innerHTML = `
            <div id="player-placeholder" style="color: var(--text-secondary); text-align: center;">
                <svg width="48" height="48" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24" style="margin-bottom: 0.5rem; color: rgba(255,255,255,0.1);"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
                <div>Preview Offline - Stream Inactive</div>
            </div>
        `;
        currentPlayingUrl = "";
        return;
    }

    if (currentPlayingUrl === url) return;
    currentPlayingUrl = url;

    const ytId = getYouTubeId(url);
    const gdId = getGDriveId(url);

    if (ytId) {
        container.innerHTML = `
            <iframe width="100%" height="100%" src="https://www.youtube.com/embed/${ytId}?autoplay=1&mute=1" 
                    frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" 
                    allowfullscreen style="border: none;"></iframe>
        `;
    } else if (gdId) {
        container.innerHTML = `
            <iframe src="https://drive.google.com/file/d/${gdId}/preview" width="100%" height="100%" 
                    frameborder="0" allow="autoplay" allowfullscreen style="border: none;"></iframe>
        `;
    } else if (url.endsWith(".mp4") || url.endsWith(".webm") || url.endsWith(".mkv") || url.includes("/uploads/")) {
        container.innerHTML = `
            <video width="100%" height="100%" controls autoplay muted src="${escapeHtml(url)}" style="object-fit: contain;"></video>
        `;
    } else {
        container.innerHTML = `
            <div style="color: var(--text-secondary); text-align: center; padding: 1rem;">
                <div style="font-weight:600; margin-bottom: 0.5rem; color: #fff;">Direct Range Stream Broadcast</div>
                <div class="video-url" style="max-width: 300px; margin: 0 auto; margin-bottom: 1rem;">${escapeHtml(url)}</div>
                <div style="font-size:0.8rem; color: #34d399;">Direct range delivery is active.</div>
            </div>
        `;
    }
}

// Media inspection when typing/pasting URLs
function setupUrlInspector() {
    const input = document.getElementById("stream-url");
    if (!input) return;

    input.addEventListener("input", () => {
        clearTimeout(inspectDebounceTimer);
        if (inspectRequestController) inspectRequestController.abort();
        const sequence = ++inspectSequence;
        const url = input.value.trim();
        const helper = document.getElementById("drive-shard-helper");
        const shardBtn = document.getElementById("btn-shard-queue");

        const isDrive = url.includes("drive.google.com");
        const isYoutube = (url.includes("youtube.com") || url.includes("youtu.be")) && !url.includes("list=") && !url.includes("playlist");

        if (isDrive || isYoutube) {
            helper.style.display = "block";
            shardBtn.style.display = "block";
            document.getElementById("drive-filesize-badge").innerText = isYoutube ? "Probing YouTube..." : "Probing Size...";
            document.getElementById("drive-helper-text").innerText = isYoutube
                ? "Inspecting YouTube video stream (unlisted/public) for sharded playback..."
                : "Inspecting Google Drive video headers for optimal sharded plan...";

            inspectDebounceTimer = setTimeout(async () => {
                const controller = new AbortController();
                inspectRequestController = controller;
                try {
                    const resp = await fetch("/api/media/inspect", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ url }),
                        signal: controller.signal
                    });
                    const res = await resp.json();
                    if (sequence !== inspectSequence || input.value.trim() !== url) return;
                    if (res.success && res.info) {
                        const info = res.info;
                        const sizeStr = info.filesize_gb ? `${info.filesize_gb} GB` : (isYoutube ? (info.duration_formatted || "YouTube Stream") : "Large Drive File");
                        document.getElementById("drive-filesize-badge").innerText = sizeStr;
                        
                        let text = `Detected "${info.title}". `;
                        if (info.filesize_gb && info.filesize_gb >= 10) {
                            text += `Large ${info.filesize_gb} GB file detected. The video will be sent in timed segments to refresh source links and limit memory use.`;
                        } else if (info.duration_formatted && info.duration_formatted !== "Unknown") {
                            text += `Duration: ${info.duration_formatted}. Recommended: ${info.recommended_shards} shard(s). Zero-disk direct stream active.`;
                        } else {
                            text += `HTTP Range sharding is active for zero disk usage on Render free tier.`;
                        }
                        document.getElementById("drive-helper-text").innerText = text;
                    }
                } catch (e) {
                    if (e.name !== "AbortError") console.error("Inspection error:", e);
                }
            }, 600);
        } else {
            helper.style.display = "none";
            shardBtn.style.display = "none";
        }
    });
}

async function fetchStatus() {
    if (statusRequestPending) return;
    statusRequestPending = true;
    try {
        const response = await fetch(`/api/status?after_log_id=${logCursor}`, { cache: "no-store" });
        if (!response.ok) throw new Error(`Status request failed (${response.status}).`);
        const data = await response.json();
        
        const pill = document.getElementById("active-status-pill");
        const pillText = document.getElementById("active-status-text");
        const metricsCard = document.getElementById("stream-metrics-card");
        const breakBadge = document.getElementById("break-status-badge");
        const shardBadge = document.getElementById("shard-status-badge");
        const shardBanner = document.getElementById("metric-shard-banner");
        
        if (breakBadge) breakBadge.style.display = data.break_mode ? "inline-block" : "none";
        
        // Shard Active Badge
        const isSharded = data.is_sharded || (data.shard_info !== null && data.shard_info !== undefined);
        if (shardBadge) {
            shardBadge.style.display = (data.status === "streaming" && isSharded) ? "inline-block" : "none";
        }
        
        if (data.status === "streaming") {
            isStreaming = true;
            pill.className = "status-pill streaming";
            pillText.innerText = data.title === "Break Stream" ? "Break Mode Active" : "Broadcasting Live";
            metricsCard.style.display = "block";
            
            const met = data.metrics || {};
            document.getElementById("metric-health").innerText = data.health || "Active";
            document.getElementById("metric-health").style.color = (data.health === "Active" || data.health === "Healthy") ? "var(--success-color)" : "var(--danger-color)";
            document.getElementById("metric-bitrate").innerText = `${met.bitrate || "N/A"} (${met.speed || "N/A"})`;
            document.getElementById("metric-frames").innerText = `${met.fps || "N/A"} fps (frame ${met.frame || "0"})`;
            document.getElementById("metric-uptime").innerText = met.time || "00:00:00";
            
            // System RAM & Storage Metrics
            if (data.system) {
                const ramEl = document.getElementById("metric-ram");
                if (ramEl) {
                    const ram = data.system.ram_available_mb;
                    ramEl.innerText = `~${ram}MB Free / 512MB`;
                    ramEl.style.color = ram > 100 ? "#34d399" : (ram > 50 ? "#f59e0b" : "#ef4444");
                }
            }
            
            // Shard banner update
            if (isSharded && data.shard_info) {
                shardBanner.style.display = "block";
                document.getElementById("metric-shard-indicator").innerText = `Shard ${data.shard_info.index} of ${data.shard_info.total}`;
                if (data.filesize_gb) {
                    document.getElementById("metric-shard-subtext").innerText = `Direct Range Stream • Target File: ${data.filesize_gb} GB (0MB Disk Buffered)`;
                }
            } else {
                shardBanner.style.display = "none";
            }
            
            updatePreviewPlayer(data.url, data.title);
            
            document.getElementById("btn-start-stream").style.display = "none";
            document.getElementById("btn-stop-stream").style.display = "flex";
            document.getElementById("stream-url").disabled = true;
            if (document.getElementById("stream-url").value === "") {
                document.getElementById("stream-url").value = data.url;
            }
        } else {
            isStreaming = false;
            pill.className = "status-pill idle";
            pillText.innerText = "Idle";
            metricsCard.style.display = "none";
            updatePreviewPlayer(null, null);
            
            document.getElementById("btn-start-stream").style.display = "flex";
            document.getElementById("btn-stop-stream").style.display = "none";
            document.getElementById("stream-url").disabled = false;
        }
        
        currentLoopState = data.loop_current_video;
        const btnLoop = document.getElementById("btn-loop-current");
        if (currentLoopState) {
            btnLoop.innerText = "Loop Video: ON";
            btnLoop.className = "btn btn-primary";
        } else {
            btnLoop.innerText = "Loop Video: OFF";
            btnLoop.className = "btn btn-secondary";
        }
        
        renderQueue(data.queue || []);
        
        // Append only new log entries and keep the visible history bounded.
        const logBody = document.getElementById("log-body");
        (data.log_entries || []).forEach(entry => {
            if (entry.id <= logCursor) return;
            const line = document.createElement("div");
            const message = entry.message || "";
            line.className = "console-line";
            if (message.includes("[FFmpeg]")) line.classList.add("ffmpeg");
            else if (/error|failed|alert/i.test(message)) line.classList.add("error");
            else if (/started|success|online/i.test(message)) line.classList.add("success");
            else if (message.includes("[Shard") || message.includes("[Sharder]")) line.style.color = "#93c5fd";
            line.textContent = message;
            logBody.appendChild(line);
            logCursor = entry.id;
        });
        while (logBody.children.length > 300) logBody.firstElementChild.remove();
        if ((data.log_entries || []).length) logBody.scrollTop = logBody.scrollHeight;
        logCursor = Math.max(logCursor, data.last_log_id || 0);
    } catch (err) {
        console.error("Status fetch error:", err);
    } finally {
        statusRequestPending = false;
    }
}

function renderQueue(queue) {
    const list = document.getElementById("live-queue-list");
    if (!list) return;
    const signature = JSON.stringify(queue);
    if (signature === lastQueueSignature) return;
    lastQueueSignature = signature;
    
    if (queue.length === 0) {
        list.innerHTML = `<span style="color: var(--text-secondary); font-size: 0.9rem;">Queue is empty. Stream will go idle after active item.</span>`;
        return;
    }
    
    list.innerHTML = "";
    queue.forEach((item, index) => {
        const tr = document.createElement("div");
        tr.style.display = "flex";
        tr.style.justifyContent = "space-between";
        tr.style.alignItems = "center";
        tr.style.padding = "0.5rem 0.75rem";
        tr.style.borderRadius = "8px";
        tr.style.background = item.is_shard ? "rgba(59, 130, 246, 0.05)" : "rgba(255,255,255,0.03)";
        tr.style.border = item.is_shard ? "1px solid rgba(59, 130, 246, 0.25)" : "1px solid var(--glass-border)";
        
        let typeBadge = "direct";
        if (item.type === "youtube") typeBadge = "youtube";
        if (item.type === "gdrive") typeBadge = "gdrive";
        
        const shardTag = item.is_shard 
            ? `<span class="video-badge" style="background: rgba(59,130,246,0.25); color: #93c5fd; font-size: 0.65rem; padding: 0.1rem 0.4rem;">SHARD ${item.shard_index}/${item.shard_total}</span>` 
            : `<span class="video-badge ${typeBadge}" style="font-size: 0.65rem; padding: 0.1rem 0.4rem;">${typeBadge.toUpperCase()}</span>`;
        
        tr.innerHTML = `
            <div style="flex-grow: 1; overflow: hidden; margin-right: 1rem;">
                <div style="font-weight: 500; font-size: 0.85rem; text-overflow: ellipsis; overflow: hidden; white-space: nowrap;">
                    ${index + 1}. ${escapeHtml(item.title)}
                </div>
                <div style="font-size: 0.7rem; color: var(--text-secondary); font-family: var(--font-mono); text-overflow: ellipsis; overflow: hidden; white-space: nowrap;">
                    ${escapeHtml(item.url)}
                </div>
            </div>
            <div style="display: flex; align-items: center; gap: 0.5rem; flex-shrink: 0;">
                ${shardTag}
                <button class="btn btn-danger btn-sm" style="padding: 0.2rem 0.4rem; font-size: 0.75rem; background: rgba(239, 68, 68, 0.1);" onclick="removeQueueItem(${index})">-</button>
            </div>
        `;
        list.appendChild(tr);
    });
}

async function initDashboard() {
    try {
        const response = await fetch("/api/config");
        if (!response.ok) throw new Error(`Configuration request failed (${response.status}).`);
        const config = await response.json();
        const settings = config.settings || {};
        savedDestinations = settings.destinations || [];
        
        // 1. Populate Dest Ingest selector
        const destSelect = document.getElementById("destination-selector");
        destSelect.replaceChildren(new Option("-- Custom RTMP Ingest URL --", "custom"));
        destSelect.add(new Option("All enabled destinations", "all"));
        savedDestinations.forEach(d => {
            destSelect.add(new Option(`${d.name} (${d.enabled ? "Enabled" : "Disabled"})`, d.id));
        });
        
        const firstEnabled = savedDestinations.find(d => d.enabled);
        if (firstEnabled) {
            destSelect.value = "all";
            applySavedDestination();
        }

        // Active destinations panel
        const destListDiv = document.getElementById("active-destinations-list");
        destListDiv.innerHTML = "";
        savedDestinations.forEach(d => {
            const row = document.createElement("div");
            row.style.display = "flex";
            row.style.justifyContent = "space-between";
            row.style.alignItems = "center";
            row.style.fontSize = "0.85rem;";
            const name = document.createElement("span");
            name.textContent = d.name;
            name.style.fontWeight = "500";
            const state = document.createElement("span");
            state.className = `video-badge ${d.enabled ? "success" : "idle"}`;
            state.style.fontSize = "0.65rem";
            state.textContent = d.enabled ? "ACTIVE" : "DISABLED";
            row.append(name, state);
            destListDiv.appendChild(row);
        });

        // 2. Populate Intro, Outro, Break
        const introSel = document.getElementById("intro-selector");
        const outroSel = document.getElementById("outro-selector");
        const breakSel = document.getElementById("break-selector");
        [introSel, outroSel, breakSel].forEach(select => select.replaceChildren(new Option("-- None --", "")));
        
        const library = config.saved_videos || [];
        library.forEach(v => {
            [introSel, outroSel, breakSel].forEach(select => select.add(new Option(v.title, v.url)));
        });

        introSel.value = settings.intro_video_url || "";
        outroSel.value = settings.ending_video_url || "";
        breakSel.value = settings.break_video_url || "";
        
        document.getElementById("dashboard-intro-enabled").checked = settings.intro_enabled === true;
        document.getElementById("dashboard-outro-enabled").checked = settings.outro_enabled === true;
        
        const breakBtn = document.getElementById("btn-dashboard-break");
        breakModeEnabled = settings.break_mode === true;
        if (breakModeEnabled) {
            breakBtn.innerText = "Break Mode: ON";
            breakBtn.className = "btn btn-primary";
        } else {
            breakBtn.innerText = "Break Mode: OFF";
            breakBtn.className = "btn btn-secondary";
        }

        renderHomeSchedules(config.schedules || []);
    } catch (err) {
        console.error("Cockpit init error:", err);
    }
}

function applySavedDestination() {
    const selectedId = document.getElementById("destination-selector").value;
    const customGroup = document.getElementById("custom-rtmp-group");
    const rtmpUrlInput = document.getElementById("custom-rtmp-url");
    
    if (selectedId === "custom") {
        customGroup.style.display = "block";
        rtmpUrlInput.value = "";
    } else {
        customGroup.style.display = "none";
        rtmpUrlInput.value = "";
    }
}

async function saveLauncherAddons() {
    try {
        const response = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                intro_video_url: document.getElementById("intro-selector").value,
                ending_video_url: document.getElementById("outro-selector").value,
                break_video_url: document.getElementById("break-selector").value,
                intro_enabled: document.getElementById("dashboard-intro-enabled").checked,
                outro_enabled: document.getElementById("dashboard-outro-enabled").checked
            })
        });
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || "Save failed.");
        return true;
    } catch (e) {
        console.error("Launcher addon save error:", e);
        showToast("Could not save launcher options.", "danger");
        return false;
    }
}

async function toggleDashboardIntro() { await saveLauncherAddons(); }
async function toggleDashboardOutro() { await saveLauncherAddons(); }

async function toggleDashboardBreakMode() {
    try {
        const newVal = !breakModeEnabled;
        const response = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ break_mode: newVal })
        });
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || "Save failed.");
        breakModeEnabled = newVal;
        const btn = document.getElementById("btn-dashboard-break");
        if (newVal) {
            btn.innerText = "Break Mode: ON";
            btn.className = "btn btn-primary";
            showToast("Break Mode enabled.", "success");
        } else {
            btn.innerText = "Break Mode: OFF";
            btn.className = "btn btn-secondary";
            showToast("Break Mode disabled.");
        }
    } catch (e) {
        showToast("Error toggling break mode.", "danger");
    }
}

function togglePortraitMode() {
    portraitModeEnabled = !portraitModeEnabled;
    const btn = document.getElementById("btn-portrait-mode");
    if (btn) {
        btn.textContent = portraitModeEnabled ? "Portrait (9:16): ON" : "Portrait (9:16): OFF";
        btn.className = portraitModeEnabled ? "btn btn-primary" : "btn btn-secondary";
    }
}

async function startStream() {
    const urlInput = document.getElementById("stream-url");
    const qualitySelect = document.getElementById("stream-quality");
    const rtmpInput = document.getElementById("custom-rtmp-url");
    const destinationSelector = document.getElementById("destination-selector");
    const shardBox = document.getElementById("enable-sharding");
    const shardDurationSelect = document.getElementById("shard-duration-select");
    
    const url = urlInput.value.trim();
    const quality = qualitySelect.value;
    const rtmp_url = rtmpInput.value.trim();
    const shard = shardBox ? shardBox.checked : true;
    const shard_minutes = shardDurationSelect ? parseInt(shardDurationSelect.value) : 30;
    
    if (!url) {
        showToast("Please enter a video URL first.", "danger");
        return;
    }
    
        showToast("Starting continuous stream...");
    const startButton = document.getElementById("btn-start-stream");
    startButton.disabled = true;
    startButton.textContent = "Starting stream...";
    
    try {
        const payload = { url, quality, shard, shard_minutes, portrait_mode: portraitModeEnabled };
        if (destinationSelector.value === "custom") {
            if (rtmp_url) payload.rtmp_url = rtmp_url;
        } else {
            payload.destination_id = destinationSelector.value;
        }
        
        const response = await fetch("/api/stream/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const data = await response.json();
        if (response.ok && data.success) {
            if (data.sharded) {
                showToast(`Video split into ${data.total_shards} segments. Broadcast is running continuously.`, "success");
            } else {
                showToast("Live stream broadcast started!", "success");
            }
            fetchStatus();
        } else {
            showToast(`Launch failed: ${data.error}`, "danger");
        }
    } catch (err) {
        showToast("Error starting broadcast.", "danger");
    } finally {
        startButton.disabled = false;
        startButton.innerHTML = '<svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24" aria-hidden="true"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>Start Stream';
    }
}

async function shardVideoToQueue() {
    const urlInput = document.getElementById("stream-url");
    const shardDurationSelect = document.getElementById("shard-duration-select");
    const url = urlInput.value.trim();
    const shard_minutes = shardDurationSelect ? parseInt(shardDurationSelect.value) : 30;
    
    if (!url) {
        showToast("Please enter a video URL first.", "danger");
        return;
    }
    
    showToast("Inspecting and creating shards for queue...");
    try {
        const response = await fetch("/api/queue/shard_video", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url, shard_minutes })
        });
        const data = await response.json();
        if (data.success) {
            showToast(`Queued ${data.total_shards} shards into Live Queue!`, "success");
            fetchStatus();
        } else {
            showToast(`Failed to shard: ${data.error}`, "danger");
        }
    } catch (err) {
        showToast("Error queuing shards.", "danger");
    }
}

async function stopStream() {
    try {
        const response = await fetch("/api/stream/stop", { method: "POST" });
        const data = await response.json();
        if (data.success) {
            showToast("Stream stopped.");
            fetchStatus();
        } else {
            showToast("Failed to stop stream.", "danger");
        }
    } catch (err) {
        showToast("Error communicating with server.", "danger");
    }
}

async function toggleLoopCurrentVideo() {
    try {
        const targetState = !currentLoopState;
        const confResp = await fetch("/api/config");
        const config = await confResp.json();
        config.settings.loop_current_video = targetState;
        const saveResp = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(config.settings)
        });
        const data = await saveResp.json();
        if (data.success) {
            showToast(`Loop Video toggled ${targetState ? "ON" : "OFF"}`);
            fetchStatus();
        }
    } catch (err) {
        showToast("Error setting loop mode.", "danger");
    }
}

function renderHomeSchedules(schedules) {
    const tbody = document.getElementById("home-schedules-tbody");
    if (!tbody) return;
    if (schedules.length === 0) {
        tbody.innerHTML = `<tr><td colspan="3" style="text-align: center; color: var(--text-secondary); padding: 1.5rem;">No schedules planned.</td></tr>`;
        return;
    }
    tbody.innerHTML = "";
    schedules.slice(0, 5).forEach(s => {
        const row = document.createElement("tr");
        const dt = new Date(s.time.replace("T", " "));
        const timeStr = dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) + ' ' + dt.toLocaleDateString([], { month: 'short', day: 'numeric' });
        row.innerHTML = `
            <td><strong>${s.name}</strong></td>
            <td><span style="font-family: var(--font-mono); font-size: 0.8rem;">${timeStr}</span></td>
            <td style="text-align: right;">
                <button class="btn btn-primary btn-sm" onclick="runScheduleNow('${s.id}')">Stream Now</button>
            </td>
        `;
        tbody.appendChild(row);
    });
}

async function runScheduleNow(id) {
    showToast("Launching schedule immediately...");
    try {
        const response = await fetch(`/api/schedules/${id}/run`, { method: "POST" });
        const data = await response.json();
        if (data.success) {
            showToast("Schedule started streaming!");
            fetchStatus();
        } else {
            showToast(`Could not start: ${data.error}`, "danger");
        }
    } catch (err) {
        showToast("Error triggering schedule stream.", "danger");
    }
}

function openAddQueueModal() {
    document.getElementById("add-queue-modal").classList.add("active");
}

function closeAddQueueModal() {
    document.getElementById("add-queue-modal").classList.remove("active");
    document.getElementById("queue-title").value = "";
    document.getElementById("queue-url").value = "";
}

async function addVideoToQueueSubmit() {
    const title = document.getElementById("queue-title").value.trim();
    const url = document.getElementById("queue-url").value.trim();
    const autoShard = document.getElementById("queue-auto-shard").checked;
    
    if (!url) {
        showToast("URL is required.", "danger");
        return;
    }
    
    try {
        const response = await fetch("/api/queue/add", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url, title: title || "Queued Video", auto_shard: autoShard })
        });
        const data = await response.json();
        if (data.success) {
            showToast("Video added to live queue!");
            closeAddQueueModal();
            fetchStatus();
        }
    } catch (err) {
        showToast("Error adding item to queue.", "danger");
    }
}

async function removeQueueItem(index) {
    try {
        const response = await fetch(`/api/queue/${index}`, { method: "DELETE" });
        const data = await response.json();
        if (data.success) {
            showToast("Item removed from queue.");
            fetchStatus();
        }
    } catch (err) {
        showToast("Error removing queue item.", "danger");
    }
}

async function clearQueue() {
    if (!confirm("Are you sure you want to clear the playback queue?")) return;
    try {
        const response = await fetch("/api/queue/clear", { method: "POST" });
        const data = await response.json();
        if (data.success) {
            showToast("Queue cleared.");
            fetchStatus();
        }
    } catch (err) {
        showToast("Error clearing queue.", "danger");
    }
}

function clearLogs() {
    document.getElementById("log-body").innerHTML = `<div class="console-line success">Terminal cleared locally.</div>`;
}

function scheduleStatusPoll(delay = 0) {
    clearTimeout(statusPollTimer);
    if (document.hidden) return;
    statusPollTimer = setTimeout(async () => {
        await fetchStatus();
        scheduleStatusPoll(4000);
    }, delay);
}

document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(statusPollTimer);
    else scheduleStatusPoll();
});

// Initialization
initDashboard();
setupUrlInspector();
scheduleStatusPoll();
