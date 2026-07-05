"""
Dupalicious — Flask web application.

Serves the dashboard and provides API endpoints for scanning
and viewing results.
"""

import json
import os
import threading
import time
import re
import subprocess
from pathlib import Path

from flask import Flask, jsonify, render_template, request, Response

from models import ScanReport
from scanner import Scanner

app = Flask(__name__)

# --- State ---
RESULTS_FILE = os.path.join(os.path.dirname(__file__), "scan_results.json")
DEFAULT_SCAN_PATH = "/Volumes/X31"
ALLOWED_PREFIXES = [
    "/Volumes/",
    os.path.expanduser("~/Downloads"),
    os.path.expanduser("~/Desktop"),
]

_scanner: Scanner | None = None
_scan_thread: threading.Thread | None = None
_progress_log: list[dict] = []
_scan_completed_and_saved = False


def _get_progress_callback():
    """Create a progress callback that logs to _progress_log."""
    def callback(progress: float, operation: str):
        _progress_log.append({
            "progress": round(progress, 1),
            "operation": operation,
            "timestamp": time.time(),
        })
        print(f"[DEBUG progress] [{progress:.1f}%] {operation}", flush=True)
    return callback


# --- Routes ---

@app.route("/")
def index():
    """Serve the dashboard."""
    return render_template("index.html", cache_bust=int(time.time()))


@app.route("/api/scan/start", methods=["POST"])
def start_scan():
    """Start a new scan."""
    global _scanner, _scan_thread, _progress_log, _scan_completed_and_saved

    if _scan_thread and _scan_thread.is_alive():
        return jsonify({"error": "Scan already in progress"}), 409

    data = request.get_json(silent=True) or {}
    print(f"[DEBUG start_scan] data received: {data}", flush=True)
    scan_path = data.get("path", DEFAULT_SCAN_PATH)
    scan_type = data.get("type", "quick")  # "quick" or "deep"
    scan_mode = data.get("mode", "name")  # "name" or "content"
    archive_path = data.get("archive_path", "")
    computer_paths = data.get("computer_paths", [])

    scan_path = os.path.expanduser(scan_path)
    if not os.path.isdir(scan_path):
        return jsonify({"error": f"Path not found: {scan_path}"}), 400

    # Expand ALLOWED_PREFIXES dynamically for security validation
    if archive_path:
        abs_archive = os.path.realpath(archive_path)
        if abs_archive not in ALLOWED_PREFIXES:
            ALLOWED_PREFIXES.append(abs_archive)
    for p in computer_paths:
        abs_path = os.path.realpath(os.path.expanduser(p))
        if abs_path not in ALLOWED_PREFIXES:
            ALLOWED_PREFIXES.append(abs_path)

    _progress_log = []
    _scan_completed_and_saved = False
    _scanner = Scanner(
        scan_path,
        progress_callback=_get_progress_callback(),
        mode=scan_mode,
        archive_path=archive_path,
        computer_paths=computer_paths
    )

    def run_scan():
        global _scan_completed_and_saved
        if scan_type == "deep":
            report = _scanner.deep_scan()
        else:
            report = _scanner.quick_scan()
        report.save(RESULTS_FILE)
        _scan_completed_and_saved = True

    _scan_thread = threading.Thread(target=run_scan, daemon=True)
    _scan_thread.start()

    return jsonify({"status": "started", "type": scan_type, "mode": scan_mode, "path": scan_path})


@app.route("/api/scan/cancel", methods=["POST"])
def cancel_scan():
    """Cancel a running scan."""
    global _scanner
    if _scanner:
        _scanner.cancel()
        return jsonify({"status": "cancelling"})
    return jsonify({"error": "No scan running"}), 400


@app.route("/api/scan/status")
def scan_status():
    """Get current scan status."""
    if _scanner:
        report = _scanner.report
        status = report.status
        if status == "complete" and not _scan_completed_and_saved:
            status = "scanning"
        return jsonify({
            "status": status,
            "progress": report.progress,
            "current_operation": report.current_operation,
            "total_folders": report.total_folders,
            "total_groups": report.total_groups,
        })
    return jsonify({"status": "idle"})


@app.route("/api/scan/progress")
def scan_progress():
    """SSE endpoint for live scan progress."""
    def generate():
        last_idx = 0
        while True:
            if last_idx < len(_progress_log):
                for entry in _progress_log[last_idx:]:
                    yield f"data: {json.dumps(entry)}\n\n"
                last_idx = len(_progress_log)

            # Check if scan is complete and saved, or failed/cancelled
            is_complete = (_scanner and _scanner.report.status == "complete" and _scan_completed_and_saved)
            is_error_or_cancel = (_scanner and _scanner.report.status in ("error", "cancelled"))
            if is_complete or is_error_or_cancel:
                yield f"data: {json.dumps({'progress': 100, 'operation': 'Done', 'done': True})}\n\n"
                break

            time.sleep(0.3)

    return Response(generate(), mimetype="text/event-stream")


@app.route("/api/results")
def get_results():
    """Get scan results, optionally filtered."""
    if not os.path.exists(RESULTS_FILE):
        return jsonify({"error": "No scan results found. Run a scan first."}), 404

    results = ScanReport.load(RESULTS_FILE)

    # Filter by minimum confidence
    min_confidence = request.args.get("min_confidence", type=float, default=0)
    if min_confidence > 0:
        results["groups"] = [
            g for g in results["groups"] if g["confidence"] >= min_confidence
        ]

    # Sort option
    sort_by = request.args.get("sort", "size")
    reverse = request.args.get("order", "desc") == "desc"

    if sort_by == "confidence":
        results["groups"].sort(key=lambda g: g["confidence"], reverse=reverse)
    elif sort_by == "size":
        results["groups"].sort(key=lambda g: g["space_recoverable"], reverse=reverse)
    elif sort_by == "name":
        results["groups"].sort(key=lambda g: g["folder_a"]["name"].lower(), reverse=reverse)

    # Search filter
    search = request.args.get("search", "").lower()
    if search:
        results["groups"] = [
            g for g in results["groups"]
            if search in g["folder_a"]["name"].lower()
            or search in g["folder_b"]["name"].lower()
        ]

    # Update counts after filtering
    results["total_groups"] = len(results["groups"])

    return jsonify(results)


@app.route("/api/group/<group_id>")
def get_group(group_id):
    """Get detailed info for a specific duplicate group."""
    if not os.path.exists(RESULTS_FILE):
        return jsonify({"error": "No scan results found."}), 404

    results = ScanReport.load(RESULTS_FILE)
    for group in results["groups"]:
        if group["id"] == group_id:
            return jsonify(group)

    return jsonify({"error": "Group not found."}), 404


@app.route("/api/folder")
def list_folder():
    """List files in a specific folder."""
    folder_path = request.args.get("path", "")
    if not folder_path or not os.path.isdir(folder_path):
        return jsonify({"error": "Invalid folder path."}), 400

    # Security: only allow paths under allowed prefixes
    try:
        resolved = os.path.realpath(folder_path)
        if not any(resolved.startswith(prefix) for prefix in ALLOWED_PREFIXES):
            return jsonify({"error": "Access denied."}), 403
    except Exception:
        return jsonify({"error": "Invalid path."}), 400

    files = []
    try:
        for entry in sorted(os.scandir(folder_path), key=lambda e: e.name.lower()):
            if entry.is_file(follow_symlinks=False):
                stat = entry.stat()
                files.append({
                    "name": entry.name,
                    "size": stat.st_size,
                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
                })
            elif entry.is_dir(follow_symlinks=False):
                files.append({
                    "name": entry.name + "/",
                    "size": None,
                    "modified": None,
                    "is_dir": True,
                })
    except PermissionError:
        return jsonify({"error": "Permission denied."}), 403

    return jsonify({"path": folder_path, "files": files})


@app.route("/api/deep-scan-group", methods=["POST"])
def deep_scan_group():
    """Deep scan (with MD5) for a specific group."""
    global _scanner, _scan_thread, _progress_log

    if _scan_thread and _scan_thread.is_alive():
        return jsonify({"error": "Scan already in progress"}), 409

    data = request.get_json(silent=True) or {}
    folder_a_path = data.get("folder_a")
    folder_b_path = data.get("folder_b")
    group_id = data.get("group_id")

    if not folder_a_path or not folder_b_path:
        return jsonify({"error": "Both folder paths required"}), 400

    _progress_log = []

    def run_deep():
        """Run a targeted deep comparison on just two folders."""
        from models import FolderInfo, DuplicateGroup, FileComparison
        import uuid

        scan_path = os.path.dirname(folder_a_path)
        scanner = Scanner(scan_path, progress_callback=_get_progress_callback())

        scanner._update_progress(10, f"Deep scanning: {os.path.basename(folder_a_path)}")
        folder_a = scanner._get_folder_info(Path(folder_a_path))

        scanner._update_progress(30, f"Deep scanning: {os.path.basename(folder_b_path)}")
        folder_b = scanner._get_folder_info(Path(folder_b_path))

        scanner._update_progress(50, "Computing MD5 hashes...")
        comparison, confidence = scanner._compare_folders(folder_a, folder_b, deep=True)

        scanner._update_progress(100, "Deep scan complete!")
        scanner.report.status = "complete"

        # Update the existing results file
        if os.path.exists(RESULTS_FILE):
            results = ScanReport.load(RESULTS_FILE)
            for g in results["groups"]:
                if g["id"] == group_id:
                    g["confidence"] = round(confidence, 1)
                    g["scan_depth"] = "deep"
                    g["comparison"] = comparison.to_dict()
                    g["folder_a"] = folder_a.to_dict()
                    g["folder_b"] = folder_b.to_dict()
                    from models import confidence_label, confidence_color, human_size
                    g["confidence_label"] = confidence_label(confidence)
                    g["confidence_color"] = confidence_color(confidence)
                    size_str = human_size(min(folder_a.total_size, folder_b.total_size))
                    if confidence >= 100:
                        g["recommendation"] = f"Verified identical (MD5) — safe to delete either copy. Recovers {size_str}."
                    elif confidence >= 95:
                        g["recommendation"] = "Verified effectively identical (MD5) — safe to delete."
                    elif confidence >= 80:
                        g["recommendation"] = "Mostly duplicate (verified) — review unique files."
                    elif confidence >= 60:
                        g["recommendation"] = "Partial overlap (verified) — manual review needed."
                    else:
                        g["recommendation"] = "Different content despite similar names."
                    g["space_recoverable"] = min(folder_a.total_size, folder_b.total_size)
                    g["space_recoverable_human"] = size_str
                    break

            with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2, ensure_ascii=False)

    _scan_thread = threading.Thread(target=run_deep, daemon=True)
    _scan_thread.start()

    return jsonify({"status": "started", "type": "deep", "group_id": group_id})


@app.route("/api/delete-folder", methods=["POST"])
def delete_folder():
    """Move a folder to macOS Trash (recoverable)."""
    import subprocess
    import shlex

    data = request.get_json(silent=True) or {}
    folder_path = data.get("path", "")
    group_id = data.get("group_id", "")
    side = data.get("side", "")  # "a" or "b"

    if not folder_path or not os.path.isdir(folder_path):
        print(f"DEBUG: Delete failed. path={folder_path!r}, exists={os.path.exists(folder_path)}, isdir={os.path.isdir(folder_path)}")
        return jsonify({"error": "Folder not found or already deleted."}), 400

    # Security: only allow paths under allowed prefixes
    try:
        resolved = os.path.realpath(folder_path)
        if not any(resolved.startswith(prefix) for prefix in ALLOWED_PREFIXES):
            return jsonify({"error": "Access denied — can only delete folders on allowed volumes/paths."}), 403
    except Exception:
        return jsonify({"error": "Invalid path."}), 400

    # Use macOS Finder to move to Trash (recoverable)
    try:
        # Escape the path for AppleScript
        escaped_path = folder_path.replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "Finder" to delete (POSIX file "{escaped_path}" as alias)'
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=2
        )
        if result.returncode != 0:
            raise Exception("AppleScript returned non-zero code")
    except Exception:
        # Fallback: try mv to Trash
        try:
            import shutil
            trash_path = os.path.expanduser("~/.Trash/")
            folder_name = os.path.basename(folder_path)
            dest = os.path.join(trash_path, folder_name)
            # Handle name conflicts
            if os.path.exists(dest):
                i = 1
                while os.path.exists(f"{dest} {i}"):
                    i += 1
                dest = f"{dest} {i}"
            shutil.move(folder_path, dest)
        except Exception as e:
            return jsonify({"error": f"Failed to move to Trash: {str(e)}"}), 500

    # Update scan results to reflect the deletion
    if os.path.exists(RESULTS_FILE) and group_id:
        try:
            results = ScanReport.load(RESULTS_FILE)
            results["groups"] = [
                g for g in results["groups"] if g["id"] != group_id
            ]
            results["total_groups"] = len(results["groups"])
            with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2, ensure_ascii=False)
        except Exception:
            pass  # Non-critical — results will just be stale

    folder_name = os.path.basename(folder_path)
    return jsonify({
        "status": "deleted",
        "message": f"'{folder_name}' moved to Trash. You can recover it from Trash if needed.",
        "folder": folder_path,
        "group_id": group_id,
    })


@app.route("/api/delete-folders-batch", methods=["POST"])
def delete_folders_batch():
    """Move multiple folders to Trash (recoverable) in one batch."""
    data = request.get_json(silent=True) or {}
    targets = data.get("targets", [])

    if not targets:
        return jsonify({"error": "No delete targets provided."}), 400

    import subprocess
    success_count = 0
    failed = []

    # Load results once
    results = None
    if os.path.exists(RESULTS_FILE):
        try:
            results = ScanReport.load(RESULTS_FILE)
        except Exception:
            pass

    removed_group_ids = set()

    for target in targets:
        folder_path = target.get("path", "")
        group_id = target.get("group_id", "")

        if not folder_path or not os.path.isdir(folder_path):
            failed.append({"path": folder_path, "error": "Folder not found or already deleted."})
            continue

        try:
            resolved = os.path.realpath(folder_path)
            if not any(resolved.startswith(prefix) for prefix in ALLOWED_PREFIXES):
                failed.append({"path": folder_path, "error": "Access denied."})
                continue
        except Exception:
            failed.append({"path": folder_path, "error": "Invalid path."})
            continue

        # Delete from disk
        deleted = False
        try:
            escaped_path = folder_path.replace("\\", "\\\\").replace('"', '\\"')
            script = f'tell application "Finder" to delete (POSIX file "{escaped_path}" as alias)'
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, text=True, timeout=2
            )
            if result.returncode == 0:
                deleted = True
            else:
                raise Exception("AppleScript returned non-zero code")
        except Exception:
            try:
                import shutil
                trash_path = os.path.expanduser("~/.Trash/")
                folder_name = os.path.basename(folder_path)
                dest = os.path.join(trash_path, folder_name)
                if os.path.exists(dest):
                    i = 1
                    while os.path.exists(f"{dest} {i}"):
                        i += 1
                    dest = f"{dest} {i}"
                shutil.move(folder_path, dest)
                deleted = True
            except Exception as e:
                failed.append({"path": folder_path, "error": str(e)})
                continue

        if deleted:
            success_count += 1
            if group_id:
                removed_group_ids.add(group_id)

    # Save results once at the end
    if results and removed_group_ids:
        try:
            results["groups"] = [
                g for g in results["groups"] if g["id"] not in removed_group_ids
            ]
            results["total_groups"] = len(results["groups"])
            with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"DEBUG: Failed to update results file in batch: {str(e)}")

    return jsonify({
        "status": "success",
        "deleted_count": success_count,
        "failed": failed
    })


@app.route("/api/move-folders-batch", methods=["POST"])
def move_folders_batch():
    """Move multiple unorganized folders to a destination folder in one batch."""
    data = request.get_json(silent=True) or {}
    paths = data.get("paths", [])
    destination = data.get("destination", "")

    if not paths or not destination:
        return jsonify({"error": "Missing paths or destination."}), 400

    # Ensure destination is a directory or can be created
    dest_dir = Path(destination)
    try:
        resolved_dest = os.path.realpath(str(dest_dir))
        if not any(resolved_dest.startswith(prefix) for prefix in ALLOWED_PREFIXES):
            return jsonify({"error": "Destination path is not allowed."}), 403
    except Exception:
        return jsonify({"error": "Invalid destination path."}), 400

    import shutil
    moved = []
    failed = []

    # Create destination if missing
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return jsonify({"error": f"Failed to create destination directory: {str(e)}"}), 500

    for folder_path in paths:
        if not folder_path or not os.path.isdir(folder_path):
            failed.append({"src": folder_path, "reason": "Folder not found or already moved."})
            continue

        try:
            resolved_src = os.path.realpath(folder_path)
            if not any(resolved_src.startswith(prefix) for prefix in ALLOWED_PREFIXES):
                failed.append({"src": folder_path, "reason": "Access denied."})
                continue
        except Exception:
            failed.append({"src": folder_path, "reason": "Invalid path."})
            continue

        src = Path(folder_path)
        dest = dest_dir / src.name

        try:
            if dest.exists():
                i = 1
                while (dest_dir / f"{src.name} {i}").exists():
                    i += 1
                dest = dest_dir / f"{src.name} {i}"
            
            shutil.move(str(src), str(dest))
            moved.append({"src": folder_path, "dest": str(dest)})
        except Exception as e:
            failed.append({"src": folder_path, "reason": str(e)})

    # Update scan results to remove the moved folders from the non-remix list
    if moved and os.path.exists(RESULTS_FILE):
        try:
            results = ScanReport.load(RESULTS_FILE)
            moved_srcs = {m["src"] for m in moved}
            
            if "non_remix_folders" in results:
                results["non_remix_folders"] = [
                    f for f in results["non_remix_folders"] if f not in moved_srcs
                ]
                results["non_remix_count"] = len(results["non_remix_folders"])
                
                with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                    json.dump(results, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"DEBUG: Failed to update results file in batch move: {str(e)}")

    return jsonify({
        "status": "success",
        "moved": moved,
        "failed": failed,
        "non_remix_count": len(results["non_remix_folders"]) if results and "non_remix_folders" in results else 0
    })


@app.route("/api/add-remix-service", methods=["POST"])
def add_remix_service():
    """Dynamically register a new custom remix service and scan/add matching unorganized folders in the current results."""
    data = request.get_json(silent=True) or {}
    service_name = data.get("service_name", "").strip()
    pattern_source = data.get("pattern_source", "").strip()

    if not service_name or not pattern_source:
        return jsonify({"error": "Missing service name or pattern source."}), 400

    # Build regex pattern
    escaped = re.escape(pattern_source.lower())
    new_pattern = r"\b" + escaped.replace(r"\ ", r"\s*") + r"\b"

    # Save to custom_remix_services.json
    CUSTOM_REMIX_SERVICES_FILE = "custom_remix_services.json"
    custom_services = {}
    if os.path.exists(CUSTOM_REMIX_SERVICES_FILE):
        try:
            with open(CUSTOM_REMIX_SERVICES_FILE, "r") as f:
                custom_services = json.load(f)
        except Exception:
            pass

    if service_name not in custom_services:
        custom_services[service_name] = []
    
    if new_pattern not in custom_services[service_name]:
        custom_services[service_name].append(new_pattern)

    try:
        with open(CUSTOM_REMIX_SERVICES_FILE, "w") as f:
            json.dump(custom_services, f, indent=2)
    except Exception as e:
        return jsonify({"error": f"Failed to save custom remix service: {str(e)}"}), 500

    matched_folders = []
    
    # Update active scan results if they exist
    if os.path.exists(RESULTS_FILE):
        try:
            results = ScanReport.load(RESULTS_FILE)
            non_remix_folders = results.get("non_remix_folders", [])
            
            remaining_folders = []
            matching_paths = []
            
            for path in non_remix_folders:
                folder_name = os.path.basename(path)
                if re.search(new_pattern, folder_name, re.IGNORECASE):
                    matching_paths.append(path)
                else:
                    remaining_folders.append(path)

            if matching_paths:
                folders_list = []
                total_size = 0
                total_files = 0
                
                # Fetch basic info for matched folders
                for path in matching_paths:
                    size, count = 0, 0
                    try:
                        for root, _, files in os.walk(path):
                            for fl in files:
                                fp = os.path.join(root, fl)
                                if not os.path.islink(fp):
                                    size += os.path.getsize(fp)
                                    count += 1
                    except Exception:
                        pass
                    
                    total_size += size
                    total_files += count
                    
                    # Construct basic FolderInfo dict
                    from models import human_size
                    folders_list.append({
                        "path": path,
                        "name": os.path.basename(path),
                        "file_count": count,
                        "total_size": size,
                        "total_size_human": human_size(size),
                        "files": [],
                        "has_subfolders": False,
                        "subfolder_count": 0
                    })

                # Mock folder_a
                from models import human_size
                dummy_path = ""
                if matching_paths:
                    parent_path = os.path.dirname(matching_paths[0])
                    dummy_path = os.path.join(parent_path, service_name)

                dummy_info = {
                    "path": dummy_path,
                    "name": service_name,
                    "file_count": total_files,
                    "total_size": total_size,
                    "total_size_human": human_size(total_size),
                    "files": [],
                    "has_subfolders": False,
                    "subfolder_count": 0
                }

                # Construct DuplicateGroup
                import uuid
                group_id = str(uuid.uuid4())[:8]
                new_group = {
                    "id": group_id,
                    "folder_a": dummy_info,
                    "folder_b": None,
                    "confidence": len(folders_list),
                    "confidence_label": "Remix Matches",
                    "confidence_color": "green",
                    "match_type": "remix_service",
                    "match_type_label": "Remix Service Group",
                    "space_recoverable": total_size,
                    "space_recoverable_human": human_size(total_size),
                    "comparison": {
                        "matched_files": [],
                        "size_mismatched": [],
                        "only_in_a": folders_list,
                        "only_in_b": [],
                        "hash_mismatched": []
                    },
                    "recommendation": f"Found {len(folders_list)} folders matching {service_name}.",
                    "scan_depth": "quick"
                }

                # Append group and update results
                if "groups" not in results:
                    results["groups"] = []
                results["groups"].append(new_group)
                results["total_groups"] = len(results["groups"])
                results["non_remix_folders"] = remaining_folders
                results["non_remix_count"] = len(remaining_folders)

                with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                    json.dump(results, f, indent=2, ensure_ascii=False)
                
                matched_folders = matching_paths
        except Exception as e:
            print(f"DEBUG: Failed to update results file after registering service: {str(e)}")

    return jsonify({
        "status": "success",
        "service_name": service_name,
        "pattern": new_pattern,
        "matched_count": len(matched_folders),
        "matched_folders": matched_folders,
        "service_folder_path": dummy_path if 'dummy_path' in locals() else ""
    })


@app.route("/api/browse-folder", methods=["POST"])
def browse_folder():
    """Open a native macOS folder picker dialog using AppleScript and return the selected POSIX path."""
    try:
        script = 'tell application "Finder"\nactivate\nPOSIX path of (choose folder with prompt "Select Destination Folder:")\nend tell'
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=60
        )
        if result.returncode == 0:
            selected_path = result.stdout.strip()
            # Security: check if selected path is allowed
            resolved = os.path.realpath(selected_path)
            if not any(resolved.startswith(prefix) for prefix in ALLOWED_PREFIXES):
                return jsonify({"error": "Selected folder is outside allowed directories."}), 403
            return jsonify({"path": selected_path})
        else:
            error_msg = result.stderr.strip() or "Folder selection cancelled or failed."
            return jsonify({"error": error_msg}), 400
    except Exception as e:
        return jsonify({"error": f"Internal error running AppleScript: {str(e)}"}), 500


@app.route("/api/sync-compilation", methods=["POST"])
def sync_compilation():
    """Copy missing files between A (Archive) and B (Mac) to sync the folders."""
    import shutil

    data = request.get_json(silent=True) or {}
    group_id = data.get("group_id", "")
    folder_a_path = data.get("folder_a", "")
    folder_b_path = data.get("folder_b", "")
    files_to_copy = data.get("files", [])  # list of relative paths
    direction = data.get("direction", "to_archive")  # "to_archive" or "to_mac"

    if not folder_a_path or not folder_b_path or not files_to_copy:
        return jsonify({"error": "Missing parameters."}), 400

    # Security: check ALLOWED_PREFIXES for both paths
    try:
        resolved_a = os.path.realpath(folder_a_path)
        resolved_b = os.path.realpath(folder_b_path)
        if not any(resolved_a.startswith(prefix) for prefix in ALLOWED_PREFIXES) or \
           not any(resolved_b.startswith(prefix) for prefix in ALLOWED_PREFIXES):
            return jsonify({"error": "Access denied."}), 403
    except Exception:
        return jsonify({"error": "Invalid path."}), 400

    if not os.path.isdir(folder_a_path) or not os.path.isdir(folder_b_path):
        return jsonify({"error": "Folders not found."}), 400

    # Determine source and destination bases
    if direction == "to_mac":
        src_base = folder_a_path
        dest_base = folder_b_path
    else:
        src_base = folder_b_path
        dest_base = folder_a_path

    copied_files = []
    failed_files = []

    for rel_path in files_to_copy:
        src = os.path.join(src_base, rel_path)
        dest = os.path.join(dest_base, rel_path)
        
        # Ensure we don't write outside dest_base (directory traversal prevention)
        if not os.path.realpath(dest).startswith(os.path.realpath(dest_base)):
            failed_files.append(rel_path)
            continue

        try:
            # Create subdirectories if they exist in relative path
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(src, dest)
            copied_files.append(rel_path)
        except Exception as e:
            failed_files.append(rel_path)

    # If some files copied, we rescan and update the results file
    updated_group = None
    if copied_files and os.path.exists(RESULTS_FILE):
        try:
            results = ScanReport.load(RESULTS_FILE)
            for g in results["groups"]:
                if g["id"] == group_id:
                    # Refresh the folders' state
                    scanner = Scanner(os.path.dirname(folder_a_path))
                    folder_a_info = scanner._get_folder_info(Path(folder_a_path))
                    folder_b_info = scanner._get_folder_info(Path(folder_b_path))
                    
                    comparison, confidence = scanner._compare_folders(
                        folder_a_info, folder_b_info, deep=(g.get("scan_depth") == "deep")
                    )
                    
                    # Update group values
                    g["folder_a"] = folder_a_info.to_dict()
                    g["folder_b"] = folder_b_info.to_dict()
                    g["confidence"] = round(confidence, 1)
                    from models import confidence_label, confidence_color, human_size
                    g["confidence_label"] = confidence_label(confidence)
                    g["confidence_color"] = confidence_color(confidence)
                    g["comparison"] = comparison.to_dict()
                    
                    size_str = human_size(min(folder_a_info.total_size, folder_b_info.total_size))
                    if confidence >= 100:
                        g["recommendation"] = f"Identical — safe to delete either copy. Recovers {size_str}."
                    elif confidence >= 95:
                        g["recommendation"] = "Effectively identical — minor metadata differences only. Safe to delete."
                    elif confidence >= 80:
                        g["recommendation"] = "Mostly duplicate — review the unique files before deleting."
                    elif confidence >= 60:
                        g["recommendation"] = "Partial overlap — manual review recommended."
                    else:
                        g["recommendation"] = "Similar names but different content — probably not duplicates."
                    
                    g["space_recoverable"] = min(folder_a_info.total_size, folder_b_info.total_size)
                    g["space_recoverable_human"] = size_str
                    updated_group = g
                    break
            
            with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"Error updating results file: {e}")

    return jsonify({
        "status": "partial" if failed_files else "success",
        "copied": copied_files,
        "failed": failed_files,
        "group": updated_group,
    })


@app.route("/api/remix/move", methods=["POST"])
def move_remix_folders():
    """Move selected folders to a remix service subfolder."""
    import shutil
    
    data = request.get_json(silent=True) or {}
    folders = data.get("folders", [])
    service_name = data.get("service_name", "").strip()
    group_id = data.get("group_id", "")
    
    if not folders or not service_name:
        return jsonify({"error": "Missing folders or service name."}), 400
        
    safe_service_name = "".join(c for c in service_name if c.isalnum() or c in (" ", "-", "_")).strip()
    if not safe_service_name:
        return jsonify({"error": "Invalid service name."}), 400

    moved_folders = []
    failed_folders = []

    for folder_path in folders:
        try:
            resolved = os.path.realpath(folder_path)
            if not any(resolved.startswith(prefix) for prefix in ALLOWED_PREFIXES):
                failed_folders.append({"path": folder_path, "reason": "Access denied"})
                continue
        except Exception:
            failed_folders.append({"path": folder_path, "reason": "Invalid path"})
            continue

        if not os.path.isdir(folder_path):
            failed_folders.append({"path": folder_path, "reason": "Not a directory"})
            continue

        src = Path(folder_path)
        parent_dir = src.parent
        dest_dir = parent_dir / safe_service_name
        dest = dest_dir / src.name

        try:
            resolved_dest = os.path.realpath(dest_dir)
            if not any(resolved_dest.startswith(prefix) for prefix in ALLOWED_PREFIXES):
                failed_folders.append({"path": folder_path, "reason": "Destination not allowed"})
                continue
        except Exception:
            failed_folders.append({"path": folder_path, "reason": "Invalid destination"})
            continue

        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                i = 1
                while (dest_dir / f"{src.name} {i}").exists():
                    i += 1
                dest = dest_dir / f"{src.name} {i}"
            
            shutil.move(str(src), str(dest))
            moved_folders.append({"src": folder_path, "dest": str(dest)})
        except Exception as e:
            failed_folders.append({"path": folder_path, "reason": str(e)})

    # If some folders moved, we update results file (stale entries removal)
    if moved_folders and os.path.exists(RESULTS_FILE) and group_id:
        try:
            results = ScanReport.load(RESULTS_FILE)
            for group in results.get("groups", []):
                if group["id"] == group_id:
                    moved_srcs = {m["src"] for m in moved_folders}
                    group["comparison"]["only_in_a"] = [
                        f for f in group["comparison"]["only_in_a"] if f["path"] not in moved_srcs
                    ]
                    group["confidence"] = len(group["comparison"]["only_in_a"])
                    group["recommendation"] = f"Found {group['confidence']} folders matching {group['folder_a']['name']}."
            
            results["groups"] = [g for g in results["groups"] if g["confidence"] > 0]
            results["total_groups"] = len(results["groups"])
            
            with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"DEBUG: Failed to update results file: {str(e)}")
            pass

    return jsonify({
        "status": "success",
        "moved": moved_folders,
        "failed": failed_folders,
        "group_id": group_id
    })


if __name__ == "__main__":
    import webbrowser
    import threading
    
    # Auto-launch the web browser once the server starts
    if not os.environ.get("WERKZEUG_RUN_MAIN"):
        def open_browser():
            time.sleep(1.2)
            webbrowser.open("http://127.0.0.1:5555")
        threading.Thread(target=open_browser, daemon=True).start()

    app.run(debug=True, use_reloader=False, port=5555, host="0.0.0.0")
