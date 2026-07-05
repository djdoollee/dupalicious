/**
 * Dupalicious — Frontend JavaScript
 *
 * Handles scan controls, progress tracking, results rendering,
 * filtering, sorting, and search.
 */

// --- State ---
let currentResults = null;
let currentFilter = "all";
let searchTimeout = null;
let eventSource = null;
let activeScanType = "";
let isScanningActive = false;
let scanStartTime = 0;
let scanTimerInterval = null;
let lastProgressPct = 0;
let scanFolderCount = 0;

// --- Scan Controls ---

function openScanConfig(type) {
    if (isScanningActive) {
        confirmCancelScan();
        return;
    }
    activeScanType = type;
    const modal = document.getElementById("scan-config-modal");
    const icon = document.getElementById("scan-config-icon");
    const title = document.getElementById("scan-config-title");

    if (title) title.textContent = type === "quick" ? "Configure Quick Scan" : "Configure Deep Scan";
    if (icon) icon.textContent = type === "quick" ? "⚡" : "🔬";
    
    if (modal) modal.classList.remove("hidden");
    handleModeChange();
}

function closeScanConfig() {
    const modal = document.getElementById("scan-config-modal");
    if (modal) modal.classList.add("hidden");
}

function submitScan() {
    closeScanConfig();
    startScan(activeScanType);
}

function confirmCancelScan() {
    const modal = document.getElementById("cancel-scan-modal");
    if (modal) modal.classList.remove("hidden");
}

function closeCancelScanModal() {
    const modal = document.getElementById("cancel-scan-modal");
    if (modal) modal.classList.add("hidden");
}

async function executeCancelScan() {
    closeCancelScanModal();
    showToast("Stopping scan...");
    try {
        await fetch("/api/scan/cancel", { method: "POST" });
        showToast("Scan stopped.");
        hideProgress();
        setButtonsDisabled(false);
    } catch (err) {
        showToast("Failed to stop scan.");
    }
}

async function startScan(type) {
    // Clear previous results & stats immediately
    const list = document.getElementById("groups-list");
    if (list) {
        list.innerHTML = `
            <div class="empty-state" style="padding: 48px 0;">
                <div class="empty-icon">⏳</div>
                <h2>Starting scan...</h2>
                <p>Gathering folder details and calculating file hashes.</p>
            </div>
        `;
    }
    const statFolders = document.getElementById("stat-folders");
    if (statFolders) statFolders.textContent = "0";
    const statGroups = document.getElementById("stat-groups");
    if (statGroups) statGroups.textContent = "0";
    const statRecoverable = document.getElementById("stat-recoverable");
    if (statRecoverable) statRecoverable.textContent = "0 B";
    const statDuration = document.getElementById("stat-duration");
    if (statDuration) statDuration.textContent = "0s";

    document.getElementById("summary-section")?.classList.add("hidden");
    document.getElementById("filters-section")?.classList.add("hidden");

    let scanMode = document.getElementById("mode-select").value;
    let scanPath = "";
    let archivePath = "";
    let computerPaths = [];

    // Gather sources from unified checkboxes
    const volumeChecked = document.getElementById("check-volume").checked;
    if (volumeChecked) {
        archivePath = document.getElementById("archive-path").value.trim();
        if (!archivePath) {
            showToast("Please enter an archive volume path.");
            return;
        }
        scanPath = archivePath;
    }

    if (document.getElementById("check-downloads").checked) {
        computerPaths.push("~/Downloads");
    }
    if (document.getElementById("check-desktop").checked) {
        computerPaths.push("~/Desktop");
    }
    if (document.getElementById("check-custom").checked) {
        const customPath = document.getElementById("custom-computer-path").value.trim();
        if (customPath) {
            computerPaths.push(customPath);
        } else {
            showToast("Please enter your custom computer folder path.");
            return;
        }
    }

    // Validate at least one source is selected
    if (!volumeChecked && computerPaths.length === 0) {
        showToast("Please select at least one source to scan.");
        return;
    }

    // Determine effective scan mode based on sources
    if (scanMode === "name") {
        const scope = document.querySelector('input[name="mode-1-scope"]:checked');
        const scopeVal = scope ? scope.value : "volume";
        if (scopeVal === "local") {
            scanMode = "local_only";
        } else if (scopeVal === "both") {
            scanMode = "mac_compare";
        }
    }

    // For modes that need computer paths, ensure they exist
    const needsComputer = ["mac_compare", "compilation_compare", "local_only", "empty_folders"];
    if (needsComputer.includes(scanMode) && scanMode !== "local_only" && !volumeChecked) {
        scanPath = computerPaths[0] || "";
    }
    if (scanMode === "local_only" && computerPaths.length > 0) {
        scanPath = computerPaths[0];
    }
    if (!needsComputer.includes(scanMode) && !scanPath && volumeChecked) {
        scanPath = archivePath;
    }
    if (!needsComputer.includes(scanMode) && !scanPath && computerPaths.length > 0) {
        scanPath = computerPaths[0];
    }

    // Disable buttons
    setButtonsDisabled(true);
    showProgress();
    hideEmptyState();

    try {
        const res = await fetch("/api/scan/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                path: scanPath,
                type,
                mode: scanMode,
                archive_path: archivePath,
                computer_paths: computerPaths
            }),
        });

        const data = await res.json();
        if (!res.ok) {
            showToast(data.error || "Failed to start scan.");
            hideProgress();
            setButtonsDisabled(false);
            return;
        }

        showToast(`${type === "deep" ? "Deep" : "Quick"} scan started...`);
        pollProgress();
    } catch (err) {
        showToast("Network error: " + err.message);
        hideProgress();
        setButtonsDisabled(false);
    }
}

async function cancelScan() {
    try {
        await fetch("/api/scan/cancel", { method: "POST" });
        showToast("Scan cancelled.");
        hideProgress();
        setButtonsDisabled(false);
    } catch (err) {
        showToast("Failed to cancel scan.");
    }
}

function pollProgress() {
    // Use SSE for live progress
    if (eventSource) {
        eventSource.close();
    }

    eventSource = new EventSource("/api/scan/progress");

    eventSource.onmessage = (event) => {
        const data = JSON.parse(event.data);
        updateProgress(data.progress, data.operation);

        if (data.done) {
            eventSource.close();
            eventSource = null;
            hideProgress();
            setButtonsDisabled(false);
            loadResults();
        }
    };

    eventSource.onerror = () => {
        // Fallback to polling if SSE fails
        eventSource.close();
        eventSource = null;
        pollProgressFallback();
    };
}

async function pollProgressFallback() {
    const poll = async () => {
        try {
            const res = await fetch("/api/scan/status");
            const data = await res.json();
            updateProgress(data.progress || 0, data.current_operation || "Scanning...");

            if (data.status === "complete") {
                hideProgress();
                setButtonsDisabled(false);
                loadResults();
            } else if (data.status === "error" || data.status === "cancelled") {
                hideProgress();
                setButtonsDisabled(false);
                showToast("Scan " + data.status + ".");
            } else {
                setTimeout(poll, 500);
            }
        } catch (err) {
            setTimeout(poll, 1000);
        }
    };
    poll();
}

// --- Results Loading ---

async function loadResults() {
    const params = new URLSearchParams();

    if (currentFilter !== "all" && currentFilter !== "missing_on_local" && currentFilter !== "missing_on_archive" && currentFilter !== "incomplete") {
        params.set("min_confidence", currentFilter);
    }

    const sortSelect = document.getElementById("sort-select");
    if (sortSelect) {
        const val = sortSelect.value;
        const lastUnderscore = val.lastIndexOf("_");
        if (lastUnderscore > 0) {
            params.set("sort", val.substring(0, lastUnderscore));
            params.set("order", val.substring(lastUnderscore + 1));
        } else {
            params.set("sort", val);
        }
    }

    const search = document.getElementById("search-input")?.value?.trim();
    if (search) {
        params.set("search", search);
    }

    try {
        const res = await fetch("/api/results?" + params.toString());
        if (!res.ok) {
            if (res.status === 404) {
                showEmptyState();
                return;
            }
            showToast("Failed to load results.");
            return;
        }

        currentResults = await res.json();
        
        // Auto-select or reset filter based on scan mode
        if (currentResults.scan_mode === "compilation_compare") {
            if (currentFilter === "all" || currentFilter === "incomplete") {
                currentFilter = "missing_on_archive";
                document.querySelectorAll(".pill").forEach(p => {
                    p.classList.toggle("active", p.dataset.filter === "missing_on_archive");
                });
            }
        } else {
            if (currentFilter === "missing_on_archive" || currentFilter === "missing_on_local" || currentFilter === "incomplete") {
                currentFilter = "all";
                document.querySelectorAll(".pill").forEach(p => {
                    p.classList.toggle("active", p.dataset.filter === "all");
                });
            }
        }
        
        renderResults(currentResults);
    } catch (err) {
        showToast("Error loading results: " + err.message);
    }
}

// --- Rendering ---

function renderResults(data) {
    // Show summary
    const summaryEl = document.getElementById("summary-section");
    summaryEl.classList.remove("hidden");

    document.getElementById("stat-folders").textContent = data.total_folders.toLocaleString();
    
    const groupsLabel = document.getElementById("stat-groups-label");
    const groupsIcon = document.getElementById("stat-groups-icon");
    const recoverableLabel = document.getElementById("stat-recoverable-label");
    const recoverableIcon = document.getElementById("stat-recoverable-icon");
    
    if (data.scan_mode === "remix_service") {
        if (groupsLabel) groupsLabel.textContent = "Remix Groups Found";
        if (groupsIcon) groupsIcon.textContent = "💿";
        if (recoverableLabel) recoverableLabel.textContent = "Non-Remix Folders";
        if (recoverableIcon) recoverableIcon.textContent = "❌";
        
        document.getElementById("stat-groups").textContent = data.total_groups.toLocaleString();
        document.getElementById("stat-recoverable").textContent = (data.non_remix_count !== undefined ? data.non_remix_count : 0).toLocaleString();
    } else {
        if (groupsLabel) groupsLabel.textContent = "Duplicate Groups";
        if (groupsIcon) groupsIcon.textContent = "🔍";
        if (recoverableLabel) recoverableLabel.textContent = "Recoverable Space";
        if (recoverableIcon) recoverableIcon.textContent = "💾";
        
        document.getElementById("stat-groups").textContent = data.total_groups.toLocaleString();
        document.getElementById("stat-recoverable").textContent = data.total_recoverable_human;
    }
    
    document.getElementById("stat-duration").textContent = data.scan_duration_human;

    // Apply all active filters client-side (confidence filter also applied server-side for efficiency,
    // but we reapply here as a safety net to ensure the UI never shows stale unfiltered data)
    let groupsToRender = data.groups;
    if (currentFilter === "missing_on_archive") {
        // Files only on Mac that are missing from the archive
        groupsToRender = groupsToRender.filter(g => g.comparison && g.comparison.only_in_b && g.comparison.only_in_b.length > 0);
    } else if (currentFilter === "missing_on_local") {
        // Files only in archive that are missing on Mac
        groupsToRender = groupsToRender.filter(g => g.comparison && g.comparison.only_in_a && g.comparison.only_in_a.length > 0);
    } else if (currentFilter !== "all" && !isNaN(Number(currentFilter))) {
        // Client-side confidence filter safety net
        const minConf = Number(currentFilter);
        groupsToRender = groupsToRender.filter(g => g.confidence >= minConf);
    }

    // Show filters
    document.getElementById("filters-section").classList.remove("hidden");
    document.getElementById("showing-count").textContent = groupsToRender.length;

    // Hide empty state
    hideEmptyState();

    // Render groups
    const list = document.getElementById("groups-list");

    if (groupsToRender.length === 0) {
        list.innerHTML = `
            <div class="empty-state" style="padding: 48px 0;">
                <div class="empty-icon">✨</div>
                <h2>No duplicates found</h2>
                <p>No duplicate folders match the current filter criteria.</p>
            </div>
        `;
        return;
    }

    list.innerHTML = groupsToRender.map((group) => renderGroupCard(group)).join("");
    updateBulkDeleteState();
}

function renderGroupCard(group) {
    if (currentResults && currentResults.scan_mode === "remix_service") {
        let foldersHTML = "";
        if (group.comparison && group.comparison.only_in_a && group.comparison.only_in_a.length > 0) {
            foldersHTML = group.comparison.only_in_a.map((f, idx) => `
                <li class="file-item" style="padding: 10px 12px; border-bottom: 1px solid rgba(255,255,255,0.04); display: flex; align-items: center; justify-content: space-between; gap: var(--space-md);">
                    <div style="display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1;">
                        <input type="checkbox" class="remix-folder-checkbox-${group.id}" checked data-path="${escapeAttr(f.path)}" style="cursor: pointer; width: 16px; height: 16px;" />
                        <div style="min-width: 0;">
                            <span class="file-name" style="font-weight: 500;" title="${escapeAttr(f.name)}">📂 ${escapeHTML(f.name)}</span>
                            <div style="font-size: 0.72rem; color: var(--text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-top: 2px;" title="${escapeAttr(f.path)}">${escapeHTML(f.path)}</div>
                        </div>
                    </div>
                    <div style="display: flex; align-items: center; gap: var(--space-md); flex-shrink: 0;">
                        <span class="file-size" style="font-size: 0.8rem; color: var(--text-secondary);">${f.file_count} files (${f.total_size_human})</span>
                        <button class="btn btn-ghost btn-sm" onclick="openInFinder('${escapeAttr(f.path)}')">📂 Reveal</button>
                    </div>
                </li>
            `).join("");
        } else {
            foldersHTML = '<li class="file-item empty-item"><span class="file-name" style="color: var(--text-muted);">No folders remaining</span></li>';
        }

        const panelHTML = `
            <div class="folders-compare" id="compare-${group.id}">
                <div class="folder-panel folder-panel-a" style="flex: 1;">
                    <div class="file-list-header">
                        <div class="header-col name">Folders to Organize</div>
                        <div class="header-col size" style="text-align: right; min-width: 250px;">Stats & Actions</div>
                    </div>
                    <ul class="file-list" style="max-height: 400px; overflow-y: auto;">${foldersHTML}</ul>
                </div>
            </div>
        `;

        return `
            <div class="group-card conf-blue" id="group-${group.id}" style="border-left: 4px solid #00f2fe;">
                <div class="group-header" onclick="toggleGroup('${group.id}')">
                    <div class="group-header-left">
                        <div class="confidence-badge blue" style="background: linear-gradient(135deg, #00f2fe, #4facfe); color: #000; font-weight: 700; border: none; padding: 4px 8px; border-radius: 4px; font-size: 0.75rem;">Remix Service</div>
                        <div class="group-names">
                            <div class="group-name-pair" style="font-weight: 700;">
                                💿 ${escapeHTML(group.folder_a.name)}
                            </div>
                            <div class="group-tile-paths">
                                <span class="tile-path" style="color: var(--text-muted);">${group.confidence} folders found</span>
                            </div>
                        </div>
                    </div>
                    <div class="group-header-right">
                        <div class="group-size">${group.folder_a.total_size_human}</div>
                        <div class="group-expand">▼</div>
                    </div>
                </div>
                <div class="group-detail">
                    <div class="recommendation blue" style="background: rgba(0, 242, 254, 0.05); border: 1px solid rgba(0, 242, 254, 0.15); color: #00f2fe; padding: 12px; border-radius: var(--radius-sm); margin-bottom: 12px; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;">
                        <div style="display: flex; align-items: center; gap: 8px;">
                            <span class="rec-icon">⚡</span>
                            <span>Create a <strong>${escapeHTML(group.folder_a.name)}</strong> top-level subfolder and organize these folders inside it.</span>
                        </div>
                        <div style="display: flex; align-items: center; gap: 8px;">
                            <span style="font-size: 0.8rem; color: var(--text-secondary);">Target Subfolder Name:</span>
                            <input type="text" id="target-name-${group.id}" value="${escapeAttr(group.folder_a.name)}" class="input-path" style="padding: 4px 8px; margin: 0; width: 140px; background: rgba(0,0,0,0.3); border: 1px solid rgba(0,242,254,0.3); border-radius: 4px; color: #fff; font-size: 0.8rem; font-weight: 600;" onclick="event.stopPropagation()" />
                            <button class="btn btn-primary btn-sm" onclick="event.stopPropagation(); moveRemixFolders('${group.id}')">📂 Organize Now</button>
                        </div>
                    </div>
                    ${panelHTML}
                </div>
            </div>
        `;
    }

    if (currentResults && currentResults.scan_mode === "empty_folders") {
        let catColor = "green";
        if (group.confidence === 80) catColor = "yellow";
        else if (group.confidence === 60) catColor = "orange";
        
        let filesHTML = "";
        if (group.folder_a.files && group.folder_a.files.length > 0) {
            filesHTML = group.folder_a.files.map(f => `
                <li class="file-item">
                    <span class="file-name" title="${escapeAttr(f.relative_path || f.name)}">💿 ${escapeHTML(f.relative_path || f.name)}</span>
                    <span class="col-spacer"></span>
                    <span class="file-size">${f.size_human || (f.size / 1024).toFixed(1) + " KB"}</span>
                </li>
            `).join("");
        } else {
            filesHTML = '<li class="file-item empty-item"><span class="file-name" style="color: var(--text-muted);">No files</span><span class="col-spacer"></span><span class="file-size">-</span></li>';
        }

        const panelHTML = `
            <div class="folders-compare" id="compare-${group.id}">
                <div class="folder-panel folder-panel-a" style="flex: 1;">
                    <div class="folder-panel-header">
                        <div style="min-width: 0; width: 100%;">
                            <div class="folder-label">Folder Details</div>
                            <div class="folder-name">${escapeHTML(group.folder_a.name)}</div>
                            <div class="folder-path" title="${escapeAttr(group.folder_a.path)}">${escapeHTML(group.folder_a.path)}</div>
                            <div class="folder-stats">
                                <span><span class="folder-stat-val">${group.folder_a.file_count}</span> files${group.folder_a.has_subfolders ? ` (${group.folder_a.subfolder_count} subfolders)` : ''}</span>
                                <span><span class="folder-stat-val">${group.folder_a.total_size_human}</span></span>
                            </div>
                        </div>
                    </div>
                    <div class="file-list-header">
                        <div class="header-col name">File Name</div>
                        <div class="col-resizer" style="display: none;"></div>
                        <div class="header-col size">Size</div>
                    </div>
                    <ul class="file-list">${filesHTML}</ul>
                </div>
            </div>
        `;

        return `
            <div class="group-card conf-${catColor}" id="group-${group.id}">
                <div class="group-header" onclick="toggleGroup('${group.id}')">
                    <div class="group-header-left">
                        <div class="confidence-badge ${catColor}">Cat ${group.confidence === 100 ? '1' : group.confidence === 80 ? '2' : '3'}</div>
                        <div class="group-names">
                            <div class="group-name-pair">
                                📂 ${escapeHTML(group.folder_a.name)}
                            </div>
                            <div class="group-tile-paths">
                                <span class="tile-path" title="${escapeAttr(group.folder_a.path)}">${escapeHTML(group.folder_a.path)}</span>
                            </div>
                            <div class="group-meta">
                                ${group.match_type_label}
                            </div>
                        </div>
                    </div>
                    <div class="group-header-right">
                        <label class="delete-checkbox-wrapper" onclick="event.stopPropagation()">
                            <input type="checkbox" class="delete-select-checkbox" data-group-id="${group.id}" data-folder-path="${escapeHTML(group.folder_a.path)}" data-confidence="${group.confidence}" onchange="updateBulkDeleteState()" />
                            Delete
                        </label>
                        <div class="group-size">${group.folder_a.total_size_human}</div>
                        <div class="group-expand">▼</div>
                    </div>
                </div>
                <div class="group-detail">
                    <div class="recommendation ${catColor}">
                        <span class="rec-icon">ℹ️</span>
                        ${escapeHTML(group.recommendation)}
                    </div>
                    <div class="detail-actions">
                        <div class="detail-actions-left">
                            <button class="btn btn-ghost btn-sm" onclick="handleOpenInFinderClick('${group.id}', 'a')">
                                📁 Open Folder
                            </button>
                        </div>
                        <div class="detail-actions-right">
                            <button class="btn btn-delete" onclick="confirmDelete('${group.id}', 'a')">
                                🗑️ Delete Folder
                            </button>
                        </div>
                    </div>
                    ${panelHTML}
                </div>
            </div>
        `;
    }

    let confColor = group.confidence_color;
    let recommendation = group.recommendation;
    const comp = group.comparison;

    // Pink override: Folder B (Mac) contains 0 unique files, but Folder A (X31) has some unique files
    if (comp && comp.only_in_b && comp.only_in_b.length === 0 && comp.only_in_a && comp.only_in_a.length > 0) {
        confColor = "pink";
        recommendation = "Safe to delete Folder B — Folder A (X31) contains all tracks in Folder B (plus extra tracks).";
    }

    // Build file lists for comparison
    let comparisonHTML = "";
    let metadataCalloutHTML = "";
    if (comp) {
        const filesA = buildFileListHTML(group.folder_a, comp, "a");
        const filesB = buildFileListHTML(group.folder_b, comp, "b");

        const matchedCount = comp.matched_files?.length || 0;
        const onlyACount = comp.only_in_a?.length || 0;
        const onlyBCount = comp.only_in_b?.length || 0;
        const mismatchCount = (comp.size_mismatched?.length || 0) + (comp.hash_mismatched?.length || 0);

        // Build metadata callout if there are small differences
        metadataCalloutHTML = buildMetadataCallout(comp, group.confidence);

        comparisonHTML = `
            <div class="comparison-summary">
                <div class="comp-stat">
                    <span class="comp-dot green"></span>
                    <span class="comp-stat-label">Matched:</span>
                    <span class="comp-stat-value">${matchedCount}</span>
                </div>
                <div class="comp-stat">
                    <span class="comp-dot orange"></span>
                    <span class="comp-stat-label">Only in A:</span>
                    <span class="comp-stat-value">${onlyACount}</span>
                </div>
                <div class="comp-stat">
                    <span class="comp-dot orange"></span>
                    <span class="comp-stat-label">Only in B:</span>
                    <span class="comp-stat-value">${onlyBCount}</span>
                </div>
                ${mismatchCount > 0 ? `
                <div class="comp-stat">
                    <span class="comp-dot red"></span>
                    <span class="comp-stat-label">Mismatched:</span>
                    <span class="comp-stat-value">${mismatchCount}</span>
                </div>` : ""}
            </div>
            ${metadataCalloutHTML}
            <div class="folders-compare" id="compare-${group.id}">
                <div class="folder-panel folder-panel-a">
                    <div class="folder-panel-header">
                        <div style="min-width: 0; width: 100%;">
                            <div class="folder-label">Folder A</div>
                            <div class="folder-name">${escapeHTML(group.folder_a.name)}</div>
                            <div class="folder-path" title="${escapeAttr(group.folder_a.path)}">${escapeHTML(group.folder_a.path)}</div>
                            <div class="folder-stats">
                                <span><span class="folder-stat-val">${group.folder_a.file_count}</span> files${group.folder_a.has_subfolders ? ` (${group.folder_a.subfolder_count} subfolders)` : ''}</span>
                                <span><span class="folder-stat-val">${group.folder_a.total_size_human}</span></span>
                            </div>
                        </div>
                    </div>
                    <div class="file-list-header">
                        <div class="header-col name">File Name</div>
                        <div class="col-resizer" onmousedown="startResizeColumns(event, '${group.id}', 'a')"></div>
                        <div class="header-col size">Size</div>
                    </div>
                    <ul class="file-list">${filesA}</ul>
                </div>
                <div class="panel-resizer" onmousedown="startResizePanels(event, '${group.id}')"></div>
                <div class="folder-panel folder-panel-b">
                    <div class="folder-panel-header">
                        <div style="min-width: 0; width: 100%;">
                            <div class="folder-label">Folder B</div>
                            <div class="folder-name">${escapeHTML(group.folder_b.name)}</div>
                            <div class="folder-path" title="${escapeAttr(group.folder_b.path)}">${escapeHTML(group.folder_b.path)}</div>
                            <div class="folder-stats">
                                <span><span class="folder-stat-val">${group.folder_b.file_count}</span> files${group.folder_b.has_subfolders ? ` (${group.folder_b.subfolder_count} subfolders)` : ''}</span>
                                <span><span class="folder-stat-val">${group.folder_b.total_size_human}</span></span>
                            </div>
                        </div>
                    </div>
                    <div class="file-list-header">
                        <div class="header-col name">File Name</div>
                        <div class="col-resizer" onmousedown="startResizeColumns(event, '${group.id}', 'b')"></div>
                        <div class="header-col size">Size</div>
                    </div>
                    <ul class="file-list">${filesB}</ul>
                </div>
            </div>
        `;
    }

    // Recommendation icon
    let recIcon = "ℹ️";
    if (confColor === "green") recIcon = "✅";
    else if (confColor === "pink") recIcon = "🌸";
    else if (group.confidence >= 80) recIcon = "🟡";
    else if (group.confidence >= 60) recIcon = "⚠️";
    else recIcon = "❌";

    let compilationBannerHTML = "";
    if (comp && currentResults && (currentResults.scan_mode === "mac_compare" || currentResults.scan_mode === "compilation_compare")) {
        if (comp.only_in_b && comp.only_in_b.length > 0) {
            const count = comp.only_in_b.length;
            compilationBannerHTML += `
                <div class="compilation-banner" style="margin-bottom: 8px;">
                    <div class="compilation-info">
                        <span class="rec-icon">💡</span>
                        <span>This folder on X31 is missing <strong>${count}</strong> track${count > 1 ? 's' : ''} present in the Mac copy.</span>
                    </div>
                    <button class="btn btn-primary" onclick="handleSyncClick('${group.id}', 'to_archive')">
                        💿 Sync to Archive
                    </button>
                </div>
            `;
        }
        if (comp.only_in_a && comp.only_in_a.length > 0) {
            const count = comp.only_in_a.length;
            compilationBannerHTML += `
                <div class="compilation-banner" style="background: rgba(155, 89, 182, 0.08); border-bottom-color: rgba(155, 89, 182, 0.2); color: #9b59b6;">
                    <div class="compilation-info">
                        <span class="rec-icon">💡</span>
                        <span>Your Mac is missing <strong>${count}</strong> track${count > 1 ? 's' : ''} present in the Archive drive.</span>
                    </div>
                    <button class="btn btn-primary" style="background: linear-gradient(135deg, #9b59b6, #8e44ad); box-shadow: 0 2px 10px rgba(155, 89, 182, 0.2);" onclick="handleSyncClick('${group.id}', 'to_mac')">
                        💿 Sync to Mac
                    </button>
                </div>
            `;
        }
    }

    return `
        <div class="group-card conf-${confColor}" id="group-${group.id}">
            <div class="group-header" onclick="toggleGroup('${group.id}')">
                <div class="group-header-left">
                    <div class="confidence-badge ${confColor}">${group.confidence}%</div>
                    <div class="group-names">
                        <div class="group-name-pair">
                            ${escapeHTML(group.folder_a.name)}
                            <span class="vs">↔</span>
                            ${escapeHTML(group.folder_b.name)}
                        </div>
                        <div class="group-tile-paths">
                            <span class="tile-path" title="${escapeAttr(group.folder_a.path)}">A: ${escapeHTML(group.folder_a.path)}</span>
                            <span class="tile-path-vs">↕</span>
                            <span class="tile-path" title="${escapeAttr(group.folder_b.path)}">B: ${escapeHTML(group.folder_b.path)}</span>
                        </div>
                        <div class="group-meta">
                            ${group.match_type_label}
                            &nbsp;·&nbsp;
                            <span class="scan-depth-badge ${group.scan_depth}">${group.scan_depth === "deep" ? "🔬 MD5 Verified" : "⚡ Quick Scan"}</span>
                        </div>
                    </div>
                </div>
                <div class="group-header-right">
                    <label class="delete-checkbox-wrapper" onclick="event.stopPropagation()">
                        <input type="checkbox" class="delete-select-checkbox" data-group-id="${group.id}" data-folder-path="${escapeHTML(group.folder_b.path)}" data-confidence="${group.confidence}" onchange="updateBulkDeleteState()" />
                        Delete B
                    </label>
                    <div class="group-size">${group.space_recoverable_human}</div>
                    <div class="group-expand">▼</div>
                </div>
            </div>
            <div class="group-detail">
                <div class="recommendation ${confColor}">
                    <span class="rec-icon">${recIcon}</span>
                    ${escapeHTML(recommendation)}
                </div>
                ${compilationBannerHTML}
                <div class="detail-actions">
                    <div class="detail-actions-left">
                        ${group.scan_depth !== "deep" ? `
                            <button class="btn btn-deep" onclick="handleDeepScanClick('${group.id}')">
                                🔬 Verify with MD5 Hashes
                            </button>
                        ` : `
                            <span class="scan-depth-badge deep">🔬 MD5 Verified</span>
                        `}
                        <button class="btn btn-ghost btn-sm" onclick="handleOpenInFinderClick('${group.id}', 'a')">
                            📁 Open Folder A
                        </button>
                        <button class="btn btn-ghost btn-sm" onclick="handleOpenInFinderClick('${group.id}', 'b')">
                            📁 Open Folder B
                        </button>
                    </div>
                    <div class="detail-actions-right">
                        <button class="btn btn-delete" onclick="confirmDelete('${group.id}', 'a')">
                            🗑️ Delete Folder A
                        </button>
                        <button class="btn btn-delete" onclick="confirmDelete('${group.id}', 'b')">
                            🗑️ Delete Folder B
                        </button>
                    </div>
                </div>
                ${comparisonHTML}
            </div>
        </div>
    `;
}

function buildFileListHTML(folder, comparison, side) {
    if (!folder.files || folder.files.length === 0) {
        return '<li class="file-item empty-item"><span class="file-name" style="color: var(--text-muted);">No files</span><span class="col-spacer"></span><span class="file-size">-</span></li>';
    }

    // Build sets for classification
    const matchedSet = new Set((comparison.matched_files || []).map(f => f.relative_path?.toLowerCase()));
    const mismatchedSet = new Set([
        ...(comparison.size_mismatched || []).map(f => f.relative_path?.toLowerCase()),
        ...(comparison.hash_mismatched || []).map(f => f.relative_path?.toLowerCase()),
    ]);
    const onlySet = side === "a"
        ? new Set((comparison.only_in_a || []).map(f => f.relative_path?.toLowerCase()))
        : new Set((comparison.only_in_b || []).map(f => f.relative_path?.toLowerCase()));

    return folder.files.map(file => {
        const relLower = file.relative_path?.toLowerCase() || file.name.toLowerCase();
        let cls = "";
        if (matchedSet.has(relLower)) cls = "matched";
        else if (mismatchedSet.has(relLower)) cls = "mismatched";
        else if (onlySet.has(relLower)) cls = "only-here";

        const displayName = file.relative_path && file.relative_path !== file.name 
            ? file.relative_path 
            : file.name;

        return `
            <li class="file-item ${cls}">
                <span class="file-name" title="${escapeAttr(file.relative_path || file.name)}">${escapeHTML(displayName)}</span>
                <span class="col-spacer"></span>
                <span class="file-size">${humanSize(file.size)}</span>
            </li>
        `;
    }).join("");
}

// --- Group Interactions ---

function toggleGroup(groupId) {
    const card = document.getElementById("group-" + groupId);
    if (card) {
        card.classList.toggle("expanded");
    }
}

function handleDeepScanClick(groupId) {
    if (!currentResults || !currentResults.groups) {
        showToast("Results not loaded.");
        return;
    }
    const group = currentResults.groups.find(g => g.id === groupId);
    if (!group) {
        showToast("Group not found.");
        return;
    }
    deepScanGroup(group.id, group.folder_a.path, group.folder_b.path);
}

async function deepScanGroup(groupId, folderA, folderB) {
    showToast("Starting MD5 verification...");

    try {
        const res = await fetch("/api/deep-scan-group", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                group_id: groupId,
                folder_a: folderA,
                folder_b: folderB,
            }),
        });

        if (!res.ok) {
            const data = await res.json();
            showToast(data.error || "Failed to start deep scan.");
            return;
        }

        // Poll for completion then reload
        const checkDone = async () => {
            const status = await fetch("/api/scan/status").then(r => r.json());
            if (status.status === "complete") {
                showToast("MD5 verification complete! Refreshing...");
                loadResults();
            } else if (status.status === "error") {
                showToast("Deep scan failed.");
            } else {
                setTimeout(checkDone, 500);
            }
        };
        setTimeout(checkDone, 500);
    } catch (err) {
        showToast("Error: " + err.message);
    }
}

function handleOpenInFinderClick(groupId, side) {
    if (!currentResults || !currentResults.groups) {
        showToast("Results not loaded.");
        return;
    }
    const group = currentResults.groups.find(g => g.id === groupId);
    if (!group) {
        showToast("Group not found.");
        return;
    }
    const folderPath = side === 'a' ? group.folder_a.path : group.folder_b.path;
    openInFinder(folderPath);
}

function openInFinder(path) {
    // This is a local app, so we can't actually open Finder from the browser.
    // Instead, copy path to clipboard
    navigator.clipboard.writeText(path).then(() => {
        showToast("Path copied to clipboard — paste in Finder's Go > Go to Folder (⌘⇧G)");
    }).catch(() => {
        showToast("Path: " + path);
    });
}

// --- Metadata Callout ---

function buildMetadataCallout(comp, confidence) {
    const onlyA = comp.only_in_a || [];
    const onlyB = comp.only_in_b || [];
    const sizeMismatch = comp.size_mismatched || [];
    const hashMismatch = comp.hash_mismatched || [];
    const allDiffs = [...onlyA, ...onlyB, ...sizeMismatch, ...hashMismatch];

    if (allDiffs.length === 0 && confidence >= 100) return "";
    if (allDiffs.length === 0) return "";

    // Classify the differences
    const categories = classifyDifferences([...onlyA, ...onlyB]);
    const explanations = [];

    if (categories.metadata.length > 0) {
        explanations.push({
            icon: "📄",
            label: "Metadata files",
            detail: `${categories.metadata.map(f => f.name).join(", ")} — these are release info files (NFO, SFV, M3U) commonly bundled with music downloads. They don't contain music and are safe to ignore.`,
            files: categories.metadata,
        });
    }
    if (categories.coverArt.length > 0) {
        explanations.push({
            icon: "🖼️",
            label: "Cover art / images",
            detail: `${categories.coverArt.map(f => f.name).join(", ")} — album artwork or folder images. One copy may have extra or different cover art.`,
            files: categories.coverArt,
        });
    }
    if (categories.playlists.length > 0) {
        explanations.push({
            icon: "📋",
            label: "Playlist files",
            detail: `${categories.playlists.map(f => f.name).join(", ")} — playlist or cue sheet files. These reference tracks but aren't music themselves.`,
            files: categories.playlists,
        });
    }
    if (categories.systemJunk.length > 0) {
        explanations.push({
            icon: "🗑️",
            label: "System / junk files",
            detail: `${categories.systemJunk.map(f => f.name).join(", ")} — macOS or Windows system files automatically created by the OS. Completely safe to ignore.`,
            files: categories.systemJunk,
        });
    }
    if (categories.archives.length > 0) {
        explanations.push({
            icon: "📦",
            label: "Archive files",
            detail: `${categories.archives.map(f => f.name).join(", ")} — compressed archives that may contain the same music in a different format.`,
            files: categories.archives,
        });
    }
    if (categories.music.length > 0) {
        explanations.push({
            icon: "🎵",
            label: "Music files differ",
            detail: `${categories.music.map(f => f.name).join(", ")} — actual music files that are different between the two folders. Review carefully before deleting.`,
            files: categories.music,
        });
    }
    if (categories.other.length > 0) {
        explanations.push({
            icon: "❓",
            label: "Other files",
            detail: `${categories.other.map(f => f.name).join(", ")}`,
            files: categories.other,
        });
    }

    if (sizeMismatch.length > 0) {
        explanations.push({
            icon: "⚖️",
            label: "Same filename, different size",
            detail: `${sizeMismatch.length} file(s) have the same name but different file sizes — could be different bitrates, edits, or versions of the same track.`,
            files: sizeMismatch,
        });
    }

    if (hashMismatch.length > 0) {
        explanations.push({
            icon: "🔴",
            label: "Same name & size, different content",
            detail: `${hashMismatch.length} file(s) have identical names and sizes but different MD5 hashes — the actual audio data differs. These are NOT identical copies.`,
            files: hashMismatch,
        });
    }

    if (explanations.length === 0) return "";

    const allMetadataOrJunk = categories.music.length === 0 && hashMismatch.length === 0 && sizeMismatch.length === 0;

    return `
        <div class="metadata-callout">
            <div class="callout-header">
                <span class="callout-icon">💡</span>
                <span class="callout-title">Why isn't this 100%?</span>
                ${allMetadataOrJunk ? '<span class="callout-verdict safe">Only non-music differences — these folders are effectively identical</span>' : '<span class="callout-verdict caution">Music content differs — review before deleting</span>'}
            </div>
            <div class="callout-items">
                ${explanations.map(e => `
                    <div class="callout-item">
                        <span class="callout-item-icon">${e.icon}</span>
                        <div class="callout-item-body">
                            <strong>${e.label}</strong>
                            <span class="callout-item-detail">${e.detail}</span>
                        </div>
                    </div>
                `).join("")}
            </div>
        </div>
    `;
}

function classifyDifferences(files) {
    const categories = {
        metadata: [],
        coverArt: [],
        playlists: [],
        systemJunk: [],
        archives: [],
        music: [],
        other: [],
    };

    const metadataExts = [".nfo", ".sfv", ".txt", ".log", ".crc", ".md5", ".info", ".url", ".htm", ".html"];
    const imageExts = [".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff"];
    const playlistExts = [".m3u", ".m3u8", ".pls", ".cue", ".wpl", ".xspf"];
    const systemFiles = [".ds_store", "thumbs.db", "desktop.ini", ".spotlight-v100"];
    const archiveExts = [".zip", ".rar", ".7z", ".tar", ".gz"];
    const musicExts = [".mp3", ".wav", ".flac", ".aiff", ".aif", ".m4a", ".ogg", ".wma", ".aac", ".opus"];

    for (const file of files) {
        const name = (file.name || file.relative_path || "").toLowerCase();
        const ext = "." + name.split(".").pop();

        if (name.startsWith("._") || systemFiles.includes(name)) {
            categories.systemJunk.push(file);
        } else if (metadataExts.includes(ext)) {
            categories.metadata.push(file);
        } else if (imageExts.includes(ext)) {
            categories.coverArt.push(file);
        } else if (playlistExts.includes(ext)) {
            categories.playlists.push(file);
        } else if (archiveExts.includes(ext)) {
            categories.archives.push(file);
        } else if (musicExts.includes(ext)) {
            categories.music.push(file);
        } else {
            categories.other.push(file);
        }
    }

    return categories;
}

let singleDeleteConfirming = false;

function confirmDelete(groupId, side) {
    if (!currentResults || !currentResults.groups) {
        showToast("Results not loaded.");
        return;
    }
    const group = currentResults.groups.find(g => g.id === groupId);
    if (!group) {
        showToast("Group not found.");
        return;
    }
    const folder = side === "a" ? group.folder_a : group.folder_b;

    const modal = document.getElementById("delete-modal");
    const nameEl = document.getElementById("delete-folder-name");
    const pathEl = document.getElementById("delete-folder-path");
    const locationEl = document.getElementById("delete-folder-location");
    const confirmBtn = document.getElementById("delete-confirm-btn");

    nameEl.textContent = folder.name;
    pathEl.textContent = folder.path;

    // Determine location
    const isArchive = folder.path.startsWith("/Volumes/") || (currentResults.scan_mode === "mac_compare" && side === "a");
    if (isArchive) {
        locationEl.innerHTML = `<span style="color: var(--accent-secondary);">💾 Location: External Archive Volume</span>`;
    } else {
        locationEl.innerHTML = `<span style="color: var(--accent-primary);">💻 Location: Local Machine (Mac)</span>`;
    }

    // Reset confirm button state
    singleDeleteConfirming = false;
    confirmBtn.textContent = "Move to Trash";
    confirmBtn.className = "btn btn-danger";

    // Setup two-step confirmation click
    confirmBtn.onclick = () => {
        if (!singleDeleteConfirming) {
            singleDeleteConfirming = true;
            confirmBtn.textContent = "⚠️ Are you sure?";
        } else {
            executeDelete(groupId, folder.path, side);
        }
    };

    modal.classList.remove("hidden");
}

function closeDeleteModal() {
    document.getElementById("delete-modal").classList.add("hidden");
    singleDeleteConfirming = false;
}

async function executeDelete(groupId, folderPath, side) {
    closeDeleteModal();
    showToast("Moving to Trash...");

    try {
        const res = await fetch("/api/delete-folder", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                path: folderPath,
                group_id: groupId,
                side: side,
            }),
        });

        const data = await res.json();
        if (!res.ok) {
            showToast("❌ " + (data.error || "Failed to delete."));
            // If the folder is already gone/deleted, remove the card from the UI anyway
            if (res.status === 400 || (data.error && data.error.includes("already deleted"))) {
                const card = document.getElementById("group-" + groupId);
                if (card) {
                    card.style.transition = "opacity 0.4s, transform 0.4s";
                    card.style.opacity = "0";
                    card.style.transform = "translateX(40px)";
                    setTimeout(() => {
                        card.remove();
                        const count = document.querySelectorAll(".group-card").length;
                        document.getElementById("showing-count").textContent = count;
                    }, 400);
                }
            }
            return;
        }

        showToast("✅ " + data.message);

        // Remove the card from the UI with animation
        const card = document.getElementById("group-" + groupId);
        if (card) {
            card.style.transition = "opacity 0.4s, transform 0.4s";
            card.style.opacity = "0";
            card.style.transform = "translateX(40px)";
            setTimeout(() => {
                card.remove();
                // Update showing count
                const count = document.querySelectorAll(".group-card").length;
                document.getElementById("showing-count").textContent = count;
            }, 400);
        }
    } catch (err) {
        showToast("❌ Error: " + err.message);
    }
}

// --- Filters & Search ---

function setFilter(value) {
    currentFilter = value;

    // Update active pill immediately for visual feedback
    document.querySelectorAll(".pill").forEach(p => {
        p.classList.toggle("active", p.dataset.filter == value);
    });

    // Show immediate client-side filtering if we have results already loaded
    if (currentResults && currentResults.groups) {
        renderResults(currentResults);
    }

    // Also reload from server to get correct filtered+sorted data
    loadResults();
}

function applySort() {
    loadResults();
}

function debounceSearch() {
    clearTimeout(searchTimeout);
    searchTimeout = setTimeout(() => {
        loadResults();
    }, 300);
}

// --- UI Helpers ---

function showProgress() {
    document.getElementById("progress-container").classList.remove("hidden");
    lastProgressPct = 0;
    scanFolderCount = 0;
    scanStartTime = Date.now();
    const fill = document.getElementById("progress-fill");
    if (fill) fill.style.width = "0%";
    const pctEl = document.getElementById("progress-pct");
    if (pctEl) pctEl.textContent = "0%";
    const textEl = document.getElementById("progress-text");
    if (textEl) textEl.textContent = "Initializing...";
    if (scanTimerInterval) clearInterval(scanTimerInterval);
    scanTimerInterval = setInterval(updateScanTimers, 1000);
    updateScanTimers();
}

function hideProgress() {
    document.getElementById("progress-container").classList.add("hidden");
    if (scanTimerInterval) {
        clearInterval(scanTimerInterval);
        scanTimerInterval = null;
    }
}

function updateProgress(pct, text) {
    const fill = document.getElementById("progress-fill");
    const pctEl = document.getElementById("progress-pct");
    const textEl = document.getElementById("progress-text");

    if (fill) fill.style.width = pct + "%";
    if (pctEl) pctEl.textContent = Math.round(pct) + "%";
    if (textEl) textEl.textContent = text || "Scanning...";

    if (text) {
        const match = text.match(/Found\s+(\d+)\s+(?:external\s+)?folders/i);
        if (match) {
            scanFolderCount = parseInt(match[1]);
        }
    }

    lastProgressPct = pct;
}

function updateScanTimers() {
    const elapsedMs = Date.now() - scanStartTime;
    const elapsedEl = document.getElementById("scan-elapsed");
    const remainEl = document.getElementById("scan-remaining");

    if (elapsedEl) elapsedEl.textContent = formatDuration(elapsedMs);

    if (remainEl) {
        if (scanFolderCount && scanFolderCount > 0) {
            // Quick scan estimate: ~2.7ms per folder
            const estTotalMs = scanFolderCount * 2.7;
            const remainMs = Math.max(0, estTotalMs - elapsedMs);
            remainEl.textContent = formatDuration(remainMs);
        } else if (lastProgressPct > 2) {
            const totalEstMs = (elapsedMs / lastProgressPct) * 100;
            const remainMs = Math.max(0, totalEstMs - elapsedMs);
            remainEl.textContent = formatDuration(remainMs);
        } else {
            remainEl.textContent = "calculating...";
        }
    }
}

function formatDuration(ms) {
    const totalSec = Math.floor(ms / 1000);
    const min = Math.floor(totalSec / 60);
    const sec = totalSec % 60;
    if (min > 0) {
        return min + ":" + String(sec).padStart(2, "0");
    }
    return "0:" + String(sec).padStart(2, "0");
}

function showEmptyState() {
    document.getElementById("empty-state").classList.remove("hidden");
}

function hideEmptyState() {
    const el = document.getElementById("empty-state");
    if (el) el.classList.add("hidden");
}

function setButtonsDisabled(disabled) {
    isScanningActive = disabled;
    const btnQuick = document.getElementById("btn-quick-scan");
    const btnDeep = document.getElementById("btn-deep-scan");
    const btnRestore = document.getElementById("btn-restore-results");
    const btnStop = document.getElementById("btn-stop-scan");

    if (btnQuick) btnQuick.disabled = false;
    if (btnDeep) btnDeep.disabled = false;

    if (disabled) {
        if (btnQuick) btnQuick.classList.remove("hidden");
        if (btnDeep) btnDeep.classList.remove("hidden");
        if (btnRestore) btnRestore.classList.add("hidden");
        if (btnStop) btnStop.classList.remove("hidden");
    } else {
        if (btnQuick) btnQuick.classList.remove("hidden");
        if (btnDeep) btnDeep.classList.remove("hidden");
        if (btnRestore) btnRestore.classList.remove("hidden");
        if (btnStop) btnStop.classList.add("hidden");
    }
}

function showToast(message) {
    const toast = document.getElementById("toast");
    toast.textContent = message;
    toast.classList.remove("hidden");
    clearTimeout(toast._timeout);
    toast._timeout = setTimeout(() => {
        toast.classList.add("hidden");
    }, 4000);
}

function humanSize(bytes) {
    if (bytes == null || bytes === 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    let size = bytes;
    while (size >= 1024 && i < units.length - 1) {
        size /= 1024;
        i++;
    }
    return size.toFixed(1) + " " + units[i];
}

function escapeHTML(str) {
    if (!str) return "";
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
}

function escapeAttr(str) {
    if (!str) return "";
    return str.replace(/'/g, "\\'").replace(/"/g, "&quot;");
}

// --- Drag & Resize Resizers ---

function startResizePanels(e, groupId) {
    e.preventDefault();
    const container = document.getElementById(`compare-${groupId}`);
    if (!container) return;
    const resizer = container.querySelector(".panel-resizer");
    if (resizer) resizer.classList.add("resizing");

    const containerRect = container.getBoundingClientRect();
    const containerWidth = containerRect.width;

    function onMouseMove(moveEvent) {
        const relativeX = moveEvent.clientX - containerRect.left;
        let percent = (relativeX / containerWidth) * 100;
        
        // Boundaries
        if (percent < 15) percent = 15;
        if (percent > 85) percent = 85;

        container.style.setProperty('--panel-left-width', `${percent}%`);
        container.style.setProperty('--panel-right-width', `${100 - percent}%`);
    }

    function onMouseUp() {
        if (resizer) resizer.classList.remove("resizing");
        document.removeEventListener('mousemove', onMouseMove);
        document.removeEventListener('mouseup', onMouseUp);
    }

    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
}

function startResizeColumns(e, groupId, side) {
    e.preventDefault();
    const panel = document.querySelector(`#group-${groupId} .folder-panel-${side}`);
    if (!panel) return;
    const resizer = e.target;
    resizer.classList.add("resizing");

    const panelRect = panel.getBoundingClientRect();
    const panelWidth = panelRect.width;

    function onMouseMove(moveEvent) {
        const relativeX = moveEvent.clientX - panelRect.left;
        let percent = (relativeX / panelWidth) * 100;

        // Boundaries: name column between 30% and 90%
        if (percent < 30) percent = 30;
        if (percent > 90) percent = 90;

        panel.style.setProperty('--col-name-width', `${percent}%`);
    }

    function onMouseUp() {
        resizer.classList.remove("resizing");
        document.removeEventListener('mousemove', onMouseMove);
        document.removeEventListener('mouseup', onMouseUp);
    }

    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
}

// --- Init ---

document.addEventListener("DOMContentLoaded", () => {
    // Start with an empty screen, no previously scanned results automatically loaded
    showEmptyState();

    const modeSelect = document.getElementById("mode-select");
    if (modeSelect) {
        modeSelect.addEventListener("change", handleModeChange);
        handleModeChange();
    }
});

async function restoreLastResults() {
    showToast("Restoring last scan results...");
    await loadResults();
}

async function moveRemixFolders(groupId) {
    const targetNameInput = document.getElementById(`target-name-${groupId}`);
    const targetName = targetNameInput ? targetNameInput.value.trim() : "";
    
    if (!targetName) {
        showToast("Please enter a valid target folder name.");
        return;
    }

    const checkboxes = document.querySelectorAll(`.remix-folder-checkbox-${groupId}:checked`);
    if (checkboxes.length === 0) {
        showToast("Please select at least one folder to organize.");
        return;
    }

    const foldersToMove = Array.from(checkboxes).map(cb => cb.getAttribute("data-path"));

    if (!confirm(`Are you sure you want to move ${foldersToMove.length} folders into a subfolder named "${targetName}"?`)) {
        return;
    }

    showToast("Moving folders...");
    try {
        const res = await fetch("/api/remix/move", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                folders: foldersToMove,
                service_name: targetName,
                group_id: groupId
            })
        });

        const data = await res.json();
        if (!res.ok) {
            showToast(data.error || "Failed to organize folders.");
            return;
        }

        const movedCount = data.moved ? data.moved.length : 0;
        const failedCount = data.failed ? data.failed.length : 0;

        if (failedCount > 0) {
            showToast(`Organized ${movedCount} folders. ${failedCount} failed.`);
        } else {
            showToast(`Successfully organized ${movedCount} folders into "${targetName}".`);
        }

        await loadResults();
    } catch (err) {
        showToast("Error organizing folders: " + err.message);
    }
}

function handleModeChange() {
    const mode = document.getElementById("mode-select").value;
    const mode1Targets = document.getElementById("mode-1-targets");

    if (mode === "name") {
        if (mode1Targets) mode1Targets.classList.remove("hidden");
    } else {
        if (mode1Targets) mode1Targets.classList.add("hidden");
    }
}

function handleMode1ScopeChange() {
    // No-op now — source selection is handled by checkboxes
}

function toggleVolumePathInput(cb) {
    const input = document.getElementById("archive-path");
    if (input) {
        if (cb.checked) {
            input.classList.remove("hidden");
        } else {
            input.classList.add("hidden");
        }
    }
}

function toggleCustomPathInput(cb) {
    const input = document.getElementById("custom-computer-path");
    if (input) {
        if (cb.checked) {
            input.classList.remove("hidden");
        } else {
            input.classList.add("hidden");
        }
    }
}

// --- Bulk Selection & Deletion ---

function selectByConfidence(val) {
    if (!val) return;
    
    const checkboxes = document.querySelectorAll(".delete-select-checkbox");
    let count = 0;
    
    checkboxes.forEach(cb => {
        const conf = parseFloat(cb.getAttribute("data-confidence") || "0");
        if (val === "none") {
            cb.checked = false;
        } else if (val === "all") {
            cb.checked = true;
            count++;
        } else {
            const threshold = parseFloat(val);
            if (conf >= threshold) {
                cb.checked = true;
                count++;
            } else {
                cb.checked = false;
            }
        }
    });
    
    updateBulkDeleteState();
    
    if (val === "none") {
        showToast("Deselected all folders.");
    } else if (val === "all") {
        showToast(`Selected all ${count} matched folders.`);
    } else {
        showToast(`Selected all ${count} folders with ${val}%+ match confidence.`);
    }
    
    // Reset dropdown back to default placeholder
    const picker = document.getElementById("bulk-select-confidence");
    if (picker) {
        picker.value = "";
    }
}

function updateBulkDeleteState() {
    const allCheckboxes = document.querySelectorAll(".delete-select-checkbox");
    allCheckboxes.forEach(cb => {
        const wrapper = cb.closest(".delete-checkbox-wrapper");
        if (wrapper) {
            if (cb.checked) {
                wrapper.classList.add("checked");
            } else {
                wrapper.classList.remove("checked");
            }
        }
    });

    const checkboxes = document.querySelectorAll(".delete-select-checkbox:checked");
    const count = checkboxes.length;
    const btn = document.getElementById("btn-bulk-delete");
    const countEl = document.getElementById("bulk-delete-count");
    
    if (countEl) countEl.textContent = count;
    if (btn) {
        btn.disabled = count === 0;
    }
}

let bulkDeleteConfirming = false;

function confirmBulkDelete() {
    const checkboxes = document.querySelectorAll(".delete-select-checkbox:checked");
    const count = checkboxes.length;
    if (count === 0) return;
    
    document.getElementById("bulk-modal-count").textContent = count;
    
    // Populate the list of folders being deleted with their locations
    const listEl = document.getElementById("bulk-delete-files-list");
    listEl.innerHTML = "";
    
    checkboxes.forEach(cb => {
        const path = cb.getAttribute("data-folder-path");
        const side = (currentResults && currentResults.scan_mode === 'empty_folders') ? 'a' : 'b';
        const isArchive = path.startsWith("/Volumes/") || (currentResults && currentResults.scan_mode === "mac_compare" && side === "a");
        
        const locLabel = isArchive ? "💾 Archive Volume" : "💻 Local Machine";
        const locColor = isArchive ? "var(--accent-secondary)" : "var(--accent-primary)";
        
        const li = document.createElement("li");
        li.style.marginBottom = "6px";
        li.style.borderBottom = "1px solid rgba(255,255,255,0.05)";
        li.style.paddingBottom = "4px";
        li.innerHTML = `
            <span style="font-weight: bold; color: ${locColor}; font-size: 0.75rem;">[${locLabel}]</span> 
            <span style="word-break: break-all;">${path}</span>
        `;
        listEl.appendChild(li);
    });

    // Reset bulk confirm button state
    bulkDeleteConfirming = false;
    const confirmBtn = document.getElementById("bulk-delete-confirm-btn");
    if (confirmBtn) {
        confirmBtn.textContent = "Yes, Delete Checked";
        confirmBtn.className = "btn btn-danger";
    }

    document.getElementById("bulk-delete-modal").classList.remove("hidden");
}

function closeBulkDeleteModal() {
    document.getElementById("bulk-delete-modal").classList.add("hidden");
    bulkDeleteConfirming = false;
}

function handleBulkDeleteClick() {
    const confirmBtn = document.getElementById("bulk-delete-confirm-btn");
    if (!bulkDeleteConfirming) {
        bulkDeleteConfirming = true;
        if (confirmBtn) {
            confirmBtn.textContent = "⚠️ Are you sure?";
        }
    } else {
        executeBulkDelete();
    }
}

async function executeBulkDelete() {
    closeBulkDeleteModal();
    const checkboxes = Array.from(document.querySelectorAll(".delete-select-checkbox:checked"));
    if (checkboxes.length === 0) return;
    
    showToast(`Bulk deleting ${checkboxes.length} folders...`);
    
    // Disable bulk delete button while deleting
    const btn = document.getElementById("btn-bulk-delete");
    if (btn) btn.disabled = true;

    const targets = checkboxes.map(cb => {
        const groupId = cb.getAttribute("data-group-id");
        const folderPath = cb.getAttribute("data-folder-path");
        const side = (currentResults && currentResults.scan_mode === 'empty_folders') ? 'a' : 'b';
        return { path: folderPath, group_id: groupId, side: side };
    });

    try {
        const res = await fetch("/api/delete-folders-batch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ targets: targets }),
        });
        
        const data = await res.json();
        if (res.ok) {
            showToast(`✅ Bulk deletion complete! Deleted ${data.deleted_count} folders.`);
            // Remove the cards from the UI with animation
            checkboxes.forEach(cb => {
                const groupId = cb.getAttribute("data-group-id");
                const card = document.getElementById("group-" + groupId);
                if (card) {
                    card.style.transition = "opacity 0.3s, transform 0.3s";
                    card.style.opacity = "0";
                    card.style.transform = "translateX(40px)";
                    setTimeout(() => card.remove(), 300);
                }
            });
        } else {
            showToast(`❌ Failed to complete bulk deletion: ${data.error || 'Unknown error'}`);
        }
    } catch (err) {
        showToast("❌ Network error performing bulk deletion");
    }
    
    await loadResults();
}

// --- Complete Compilation ---

function confirmSync(groupId, folderA, folderB, files, direction) {
    const modal = document.getElementById("compilation-modal");
    const titleEl = modal.querySelector("h2");
    const descEl = modal.querySelector("p");
    const listEl = document.getElementById("compilation-files-list");
    const confirmBtn = document.getElementById("compilation-confirm-btn");

    if (direction === "to_mac") {
        titleEl.textContent = "Sync to Mac?";
        descEl.textContent = "You are about to copy missing files from the Archive drive to your computer:";
        confirmBtn.textContent = "Sync to Mac";
    } else {
        titleEl.textContent = "Sync to Archive?";
        descEl.textContent = "You are about to copy missing files from the Mac copy to your external X31 drive:";
        confirmBtn.textContent = "Sync to Archive";
    }

    listEl.innerHTML = files.map(f => `<li>${escapeHTML(f)}</li>`).join("");

    confirmBtn.onclick = () => executeSync(groupId, folderA, folderB, files, direction);

    modal.classList.remove("hidden");
}

function closeCompilationModal() {
    document.getElementById("compilation-modal").classList.add("hidden");
}

async function executeSync(groupId, folderA, folderB, files, direction) {
    closeCompilationModal();
    showToast("Copying files to synchronize folders...");

    try {
        const res = await fetch("/api/sync-compilation", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                group_id: groupId,
                folder_a: folderA,
                folder_b: folderB,
                files: files,
                direction: direction
            })
        });

        const data = await res.json();
        if (!res.ok) {
            showToast("❌ " + (data.error || "Failed to copy files."));
            return;
        }

        if (data.status === "partial") {
            showToast(`⚠️ Synced ${data.copied.length} files, but ${data.failed.length} failed.`);
        } else {
            showToast(`✅ Successfully synced all ${data.copied.length} files ${direction === "to_mac" ? "to Mac" : "to Archive"}!`);
        }

        if (data.group) {
            // Update the global currentResults object with the updated group
            const idx = currentResults.groups.findIndex(g => g.id === groupId);
            if (idx !== -1) {
                currentResults.groups[idx] = data.group;
            }

            const oldCard = document.getElementById("group-" + groupId);
            if (oldCard) {
                const parent = oldCard.parentNode;
                const newCardHTML = renderGroupCard(data.group);
                
                const temp = document.createElement("div");
                temp.innerHTML = newCardHTML;
                const newCardNode = temp.firstElementChild;
                
                parent.replaceChild(newCardNode, oldCard);
                // Keep card expanded if it was expanded
                newCardNode.classList.add("expanded");
            }

            // Only prompt to delete Mac folder if we synced to Archive and confidence reaches 95%+
            if (direction === "to_archive" && data.group.confidence >= 95) {
                const successModal = document.getElementById("compilation-success-modal");
                const matchPctEl = document.getElementById("success-match-percentage");
                const filesListEl = document.getElementById("success-copied-files-list");
                const deleteBtn = document.getElementById("post-compilation-delete-btn");

                matchPctEl.textContent = `Match Confidence: ${data.group.confidence}%`;
                filesListEl.innerHTML = data.copied.map(f => `<li>${escapeHTML(f)}</li>`).join("");

                // Assign post-copy delete action
                deleteBtn.onclick = () => executePostCompilationDelete(groupId, folderB);
                
                // Save groupId to reopen the card details if the user keeps both
                successModal.dataset.groupId = groupId;

                successModal.classList.remove("hidden");
            }
        }
    } catch (err) {
        showToast("❌ Error: " + err.message);
    }
}

function closeCompilationSuccessModal() {
    const modal = document.getElementById("compilation-success-modal");
    modal.classList.add("hidden");
    const groupId = modal.dataset.groupId;
    if (groupId) {
        toggleGroup(groupId);
    }
}

async function executePostCompilationDelete(groupId, folderPath) {
    document.getElementById("compilation-success-modal").classList.add("hidden");
    showToast("Moving Mac copy to Trash...");

    try {
        const res = await fetch("/api/delete-folder", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                path: folderPath,
                group_id: groupId,
                side: "b",
            }),
        });

        const data = await res.json();
        if (!res.ok) {
            showToast("❌ " + (data.error || "Failed to delete."));
            return;
        }

        showToast("✅ Mac copy moved to Trash!");
        
        const card = document.getElementById("group-" + groupId);
        if (card) {
            card.style.transition = "opacity 0.4s, transform 0.4s";
            card.style.opacity = "0";
            card.style.transform = "translateX(40px)";
            setTimeout(() => {
                card.remove();
                const count = document.querySelectorAll(".group-card").length;
                document.getElementById("showing-count").textContent = count;
            }, 400);
        }
    } catch (err) {
        showToast("❌ Error: " + err.message);
    }
}

function handleSyncClick(groupId, direction) {
    if (!currentResults || !currentResults.groups) {
        showToast("Results not loaded.");
        return;
    }
    const group = currentResults.groups.find(g => g.id === groupId);
    if (!group) {
        showToast("Group not found.");
        return;
    }
    const comp = group.comparison;
    if (!comp) return;

    let files = [];
    if (direction === "to_mac") {
        if (!comp.only_in_a || comp.only_in_a.length === 0) {
            showToast("No files missing on Mac.");
            return;
        }
        files = comp.only_in_a.map(f => f.relative_path || f.name);
    } else {
        if (!comp.only_in_b || comp.only_in_b.length === 0) {
            showToast("No files missing in Archive.");
            return;
        }
        files = comp.only_in_b.map(f => f.relative_path || f.name);
    }

    confirmSync(group.id, group.folder_a.path, group.folder_b.path, files, direction);
}

// --- Non-Remix Folder Inspector Interactivity (Option 1) ---

let currentNonRemixPage = 1;
const nonRemixPageSize = 100;
let nonRemixSearchQuery = "";
let nonRemixRootFilter = "all";
let selectedNonRemixFolders = [];

function handleRecoverableCardClick() {
    if (!currentResults) return;
    if (currentResults.scan_mode === "remix_service") {
        openNonRemixInspector();
    }
}

function openNonRemixInspector() {
    const modal = document.getElementById("non-remix-inspector-modal");
    if (!modal) return;

    // Reset filters and selection states
    currentNonRemixPage = 1;
    nonRemixSearchQuery = "";
    nonRemixRootFilter = "all";
    selectedNonRemixFolders = [];

    const searchInput = document.getElementById("inspector-search");
    if (searchInput) searchInput.value = "";

    const selectAllCheckbox = document.getElementById("inspector-select-all");
    if (selectAllCheckbox) selectAllCheckbox.checked = false;

    const batchMoveBtn = document.getElementById("btn-inspector-batch-move");
    if (batchMoveBtn) batchMoveBtn.disabled = true;

    // Set active button in sidebar
    const buttons = document.querySelectorAll("#inspector-scope-filters .sidebar-btn");
    buttons.forEach(btn => {
        if (btn.getAttribute("data-scope") === "all") {
            btn.classList.add("active");
        } else {
            btn.classList.remove("active");
        }
    });

    modal.classList.remove("hidden");
    renderInspector();
}

function closeNonRemixInspector() {
    const modal = document.getElementById("non-remix-inspector-modal");
    if (modal) {
        modal.classList.add("hidden");
    }
}

function setInspectorScope(scope) {
    nonRemixRootFilter = scope;
    currentNonRemixPage = 1;

    // Update active class on sidebar buttons
    const buttons = document.querySelectorAll("#inspector-scope-filters .sidebar-btn");
    buttons.forEach(btn => {
        if (btn.getAttribute("data-scope") === scope) {
            btn.classList.add("active");
        } else {
            btn.classList.remove("active");
        }
    });

    renderInspector();
}

function handleInspectorSearch() {
    const searchInput = document.getElementById("inspector-search");
    nonRemixSearchQuery = searchInput ? searchInput.value.trim().toLowerCase() : "";
    currentNonRemixPage = 1;
    renderInspector();
}

function renderInspector() {
    if (!currentResults || !currentResults.non_remix_folders) {
        document.getElementById("inspector-folder-list").innerHTML = `<li class="inspector-item" style="justify-content: center; color: var(--text-muted);">No folders found.</li>`;
        document.getElementById("inspector-pagination-info").textContent = "Showing 0-0 of 0 folders";
        return;
    }

    // Filter list
    let filtered = currentResults.non_remix_folders;

    // Apply Search
    if (nonRemixSearchQuery) {
        filtered = filtered.filter(path => path.toLowerCase().includes(nonRemixSearchQuery));
    }

    // Apply Scope Filter
    if (nonRemixRootFilter === "volumes") {
        filtered = filtered.filter(path => path.startsWith("/Volumes/"));
    } else if (nonRemixRootFilter === "downloads") {
        filtered = filtered.filter(path => path.includes("/Downloads") || path.startsWith("~/Downloads"));
    } else if (nonRemixRootFilter === "desktop") {
        filtered = filtered.filter(path => path.includes("/Desktop") || path.startsWith("~/Desktop"));
    }

    const totalFiltered = filtered.length;
    const totalPages = Math.ceil(totalFiltered / nonRemixPageSize) || 1;

    if (currentNonRemixPage > totalPages) currentNonRemixPage = totalPages;
    if (currentNonRemixPage < 1) currentNonRemixPage = 1;

    // Paginate slice
    const startIndex = (currentNonRemixPage - 1) * nonRemixPageSize;
    const endIndex = Math.min(startIndex + nonRemixPageSize, totalFiltered);
    const paginatedSlice = filtered.slice(startIndex, endIndex);

    // Update Pagination controls
    document.getElementById("inspector-pagination-info").textContent = `Showing ${totalFiltered === 0 ? 0 : startIndex + 1}-${endIndex} of ${totalFiltered} folders`;
    document.getElementById("btn-inspector-prev").disabled = currentNonRemixPage === 1;
    document.getElementById("btn-inspector-next").disabled = currentNonRemixPage === totalPages;

    // Render list items
    const listEl = document.getElementById("inspector-folder-list");
    if (paginatedSlice.length === 0) {
        listEl.innerHTML = `<li class="inspector-item" style="justify-content: center; color: var(--text-muted);">No matching folders found.</li>`;
        return;
    }

    listEl.innerHTML = paginatedSlice.map(path => {
        const isChecked = selectedNonRemixFolders.includes(path);
        const folderName = path.substring(path.lastIndexOf('/') + 1) || path;
        
        return `
            <li class="inspector-item">
                <input type="checkbox" class="inspector-item-check" data-path="${path}" ${isChecked ? "checked" : ""} onchange="handleInspectorItemCheck(this)" />
                <div class="inspector-item-info">
                    <span class="inspector-item-name">${folderName}</span>
                    <span class="inspector-item-path">${path}</span>
                </div>
                <div class="inspector-item-actions">
                    <button class="btn btn-ghost btn-sm" onclick="openInFinder('${path.replace(/'/g, "\\'")}')" title="Copy Path to Clipboard">📁 Copy Path</button>
                    <button class="btn btn-ghost btn-sm" onclick="markAsRemixService('${path.replace(/'/g, "\\'")}', '${folderName.replace(/'/g, "\\'")}')" title="Register this folder as a Remix Service">💿 Remix Service</button>
                    <button class="btn btn-ghost btn-sm" onclick="executeSingleInspectorMove('${path.replace(/'/g, "\\'")}')" title="Move this Folder">📦 Move</button>
                </div>
            </li>
        `;
    }).join("");

    // Check if Select All should be checked
    const selectAllCheckbox = document.getElementById("inspector-select-all");
    if (selectAllCheckbox) {
        const allChecked = paginatedSlice.length > 0 && paginatedSlice.every(p => selectedNonRemixFolders.includes(p));
        selectAllCheckbox.checked = allChecked;
    }
}

function changeInspectorPage(direction) {
    currentNonRemixPage += direction;
    renderInspector();
}

function handleInspectorItemCheck(checkbox) {
    const path = checkbox.getAttribute("data-path");
    if (checkbox.checked) {
        if (!selectedNonRemixFolders.includes(path)) {
            selectedNonRemixFolders.push(path);
        }
    } else {
        selectedNonRemixFolders = selectedNonRemixFolders.filter(p => p !== path);
    }
    updateInspectorBatchMoveState();
}

function toggleInspectorSelectAll(headerCheckbox) {
    const listWrapper = document.getElementById("inspector-folder-list");
    const itemCheckboxes = listWrapper.querySelectorAll(".inspector-item-check");

    itemCheckboxes.forEach(cb => {
        cb.checked = headerCheckbox.checked;
        const path = cb.getAttribute("data-path");
        if (headerCheckbox.checked) {
            if (!selectedNonRemixFolders.includes(path)) {
                selectedNonRemixFolders.push(path);
            }
        } else {
            selectedNonRemixFolders = selectedNonRemixFolders.filter(p => p !== path);
        }
    });

    updateInspectorBatchMoveState();
}

function updateInspectorBatchMoveState() {
    const batchMoveBtn = document.getElementById("btn-inspector-batch-move");
    if (batchMoveBtn) {
        batchMoveBtn.disabled = selectedNonRemixFolders.length === 0;
    }
}

function executeSingleInspectorMove(path) {
    const defaultDest = path.substring(0, path.lastIndexOf('/')) + "/_NonRemix_Hold";
    const dest = prompt("Enter the destination parent folder path:", defaultDest);
    if (!dest) return;

    moveFolders([path], dest);
}

function executeInspectorBatchMove() {
    if (selectedNonRemixFolders.length === 0) return;
    
    const destInput = document.getElementById("inspector-batch-dest");
    const dest = destInput ? destInput.value.trim() : "";
    
    if (!dest) {
        alert("Please enter a valid destination folder path.");
        return;
    }

    if (confirm(`Are you sure you want to move ${selectedNonRemixFolders.length} selected folders to:\n${dest}?`)) {
        moveFolders(selectedNonRemixFolders, dest);
    }
}

function moveFolders(paths, destination) {
    const spinner = showSpinnerOverlay();

    fetch("/api/move-folders-batch", {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify({
            paths: paths,
            destination: destination
        })
    })
    .then(res => res.json())
    .then(data => {
        hideSpinnerOverlay(spinner);
        if (data.error) {
            showToast("Move failed: " + data.error);
            return;
        }

        const successCount = data.moved ? data.moved.length : 0;
        const failCount = data.failed ? data.failed.length : 0;

        showToast(`Moved ${successCount} folders successfully.${failCount > 0 ? ` Failed to move ${failCount} folders.` : ""}`);

        // Update local results cache
        const movedSrcs = new Set(data.moved.map(m => m.src));
        currentResults.non_remix_folders = currentResults.non_remix_folders.filter(f => !movedSrcs.has(f));
        currentResults.non_remix_count = currentResults.non_remix_folders.length;

        // Reset selections
        selectedNonRemixFolders = selectedNonRemixFolders.filter(f => !movedSrcs.has(f));
        updateInspectorBatchMoveState();

        // Update the summary card counter
        const statRec = document.getElementById("stat-recoverable");
        if (statRec) {
            statRec.textContent = currentResults.non_remix_count.toLocaleString();
        }

        // Re-render
        renderInspector();
    })
    .catch(err => {
        hideSpinnerOverlay(spinner);
        showToast("Error processing batch move request: " + err);
    });
}

function showSpinnerOverlay() {
    const overlay = document.createElement("div");
    overlay.className = "modal-overlay";
    overlay.style.zIndex = "9999";
    overlay.innerHTML = `
        <div class="modal-card" style="max-width: 250px; text-align: center; padding: var(--space-lg);">
            <div class="loading-spinner" style="margin: 0 auto var(--space-md) auto; width: 40px; height: 40px; border: 4px solid rgba(255,255,255,0.1); border-top-color: var(--accent); border-radius: 50%; animation: spin 1s linear infinite;"></div>
            <div style="font-weight: 600; font-size: 0.95rem; color: var(--text-primary);">Moving folders...</div>
        </div>
    `;
    document.body.appendChild(overlay);
    return overlay;
}

function hideSpinnerOverlay(spinner) {
    if (spinner && spinner.parentNode) {
        spinner.parentNode.removeChild(spinner);
    }
}

function markAsRemixService(path, folderName) {
    const serviceName = prompt("Name the Remix Service (e.g. Select Mix):", folderName);
    if (!serviceName) return;

    const patternSource = prompt("Enter naming pattern to match folders (default is service name):", serviceName);
    if (!patternSource) return;

    const spinner = showSpinnerOverlayWithMessage("Registering service and scanning for matches...");

    fetch("/api/add-remix-service", {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify({
            service_name: serviceName,
            pattern_source: patternSource
        })
    })
    .then(res => res.json())
    .then(async data => {
        hideSpinnerOverlay(spinner);
        if (data.error) {
            showToast("Failed to register service: " + data.error);
            return;
        }

        showToast(`Successfully registered "${data.service_name}"! Found and grouped ${data.matched_count} matching folders.`);
        
        // Pre-populate destination path input with the created folder path
        const destInput = document.getElementById("inspector-batch-dest");
        if (destInput && data.service_folder_path) {
            destInput.value = data.service_folder_path;
        }

        // Reload all results on the dashboard and update active cache
        await loadResults();
        
        // Re-render the inspector list with remaining unorganized folders
        renderInspector();
    })
    .catch(err => {
        hideSpinnerOverlay(spinner);
        showToast("Error registering remix service: " + err);
    });
}

function showSpinnerOverlayWithMessage(message) {
    const overlay = document.createElement("div");
    overlay.className = "modal-overlay";
    overlay.style.zIndex = "9999";
    overlay.innerHTML = `
        <div class="modal-card" style="max-width: 280px; text-align: center; padding: var(--space-lg);">
            <div class="loading-spinner" style="margin: 0 auto var(--space-md) auto; width: 40px; height: 40px; border: 4px solid rgba(255,255,255,0.1); border-top-color: var(--accent); border-radius: 50%; animation: spin 1s linear infinite;"></div>
            <div style="font-weight: 600; font-size: 0.95rem; color: var(--text-primary);">${message}</div>
        </div>
    `;
    document.body.appendChild(overlay);
    return overlay;
}

function browseDestinationFolder() {
    fetch("/api/browse-folder", {
        method: "POST"
    })
    .then(res => res.json())
    .then(data => {
        if (data.error) {
            showToast("Browse cancelled: " + data.error);
            return;
        }
        if (data.path) {
            const destInput = document.getElementById("inspector-batch-dest");
            if (destInput) {
                destInput.value = data.path;
            }
        }
    })
    .catch(err => {
        showToast("Error opening folder browser: " + err);
    });
}
