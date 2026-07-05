"""
Dupalicious — Scanner engine.

Finds duplicate folders by name similarity, then verifies by comparing
file contents (names, sizes, MD5 hashes).
"""

import hashlib
import os
import re
import time
import uuid
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Optional

from models import (
    DuplicateGroup,
    FileComparison,
    FileInfo,
    FolderInfo,
    ScanReport,
)

# Files to ignore during comparison (macOS junk, metadata)
IGNORED_FILES = {
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    "._.DS_Store",
}

IGNORED_PREFIXES = ("._",)

# Minimum fuzzy match ratio to consider folders as potential duplicates
FUZZY_THRESHOLD = 0.85

# Known DJ Remix Services and their regex patterns for matching folder names
REMIX_SERVICES = {
    "Select Mix": [r"\bselect\s*mix\b"],
    "Ultimix": [r"\bultimix\b", r"\bfunkymix\b", r"\bwicked\s*mix\b"],
    "Ultratraxx": [r"\bultratraxx\b"],
    "X-Mix": [r"\bx-mix\b", r"\bxmix\b"],
    "BPM Supreme": [r"\bbpm\s*supreme\b"],
    "Direct Music Service": [r"\bdms\b", r"\bdirect\s+music\s+service\b"],
    "Promo Only": [r"\bpromo\s*only\b"],
    "Club Killers": [r"\bclub\s*killers\b", r"\bclubkillers\b"],
    "Heavy Hits": [r"\bheavy\s*hits\b"],
    "iDJPool": [r"\bidjpool\b"],
    "MyMP3Pool": [r"\bmymp3pool\b"],
    "Franchise Record Pool": [r"\bfranchise\s+record\s+pool\b"],
    "Fiverr Remix": [r"\bfiverr\s*\(?dj\s*remix\)?\b"],
    "Fiverr Mashup": [r"\bfiverr\s*\(?dj\s*mashup\)?\b"],
    "Beatport": [r"\bbeatport\b"],
    "Traxsource": [r"\btraxsource\b"],
    "ZipDJ": [r"\bzipdj\b"],
    "SoundBetter": [r"\bsoundbetter\b"],
    "RemixServices": [r"\bremixservices\b"],
    "Jamendo": [r"\bjamendo\b"],
    "SoundClick": [r"\bsoundclick\b"],
    "Hotdiscomix": [r"\bhotdiscomix\b"]
}

def load_remix_services():
    services = dict(REMIX_SERVICES)
    CUSTOM_REMIX_SERVICES_FILE = "custom_remix_services.json"
    if os.path.exists(CUSTOM_REMIX_SERVICES_FILE):
        try:
            with open(CUSTOM_REMIX_SERVICES_FILE, "r") as f:
                custom = json.load(f)
                for k, v in custom.items():
                    if isinstance(v, list):
                        services[k] = v
                    else:
                        services[k] = [v]
        except Exception as e:
            print(f"Error loading custom remix services: {e}")
    return services



class ScanEntry:
    def __init__(self, name: str, path: str):
        self.name = name
        self.path = path
    
    def __repr__(self):
        return f"ScanEntry(name={self.name!r}, path={self.path!r})"


class Scanner:
    """Scans a directory for duplicate folders."""

    def __init__(
        self,
        scan_path: str,
        progress_callback: Optional[Callable] = None,
        mode: str = "name",
        archive_path: Optional[str] = None,
        computer_paths: Optional[list[str]] = None
    ):
        self.scan_path = Path(scan_path)
        self.progress_callback = progress_callback
        self.mode = mode
        self.archive_path = Path(archive_path) if archive_path else self.scan_path
        self.computer_paths = [Path(os.path.expanduser(p)) for p in computer_paths] if computer_paths else []
        self.report = ScanReport(
            scan_path=str(self.scan_path),
            timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
            scan_mode=mode,
        )
        self._cancelled = False

    def _discover_folders(self, root_path: Path, max_depth: int = 5) -> list[ScanEntry]:
        """Recursively discover folders up to max_depth, ignoring hidden ones."""
        discovered = []
        root_depth = len(root_path.parts)
        for root, dirs, files in os.walk(root_path):
            current_path = Path(root)
            current_depth = len(current_path.parts) - root_depth
            if max_depth is not None and current_depth > max_depth:
                dirs.clear()
                continue
            
            # Skip hidden folders
            if any(part.startswith(".") for part in current_path.relative_to(root_path).parts):
                continue
                
            if current_path != root_path:
                discovered.append(ScanEntry(name=current_path.name, path=str(current_path)))
        return discovered

    def cancel(self):
        """Cancel the scan."""
        self._cancelled = True

    def _update_progress(self, progress: float, operation: str):
        """Update scan progress."""
        self.report.progress = progress
        self.report.current_operation = operation
        if self.progress_callback:
            self.progress_callback(progress, operation)

    def _is_ignored(self, filename: str) -> bool:
        """Check if a file should be ignored during comparison."""
        if filename in IGNORED_FILES:
            return True
        for prefix in IGNORED_PREFIXES:
            if filename.startswith(prefix):
                return True
        return False

    def _get_folder_info(self, folder_path: Path) -> FolderInfo:
        """Collect information about a folder and its files."""
        info = FolderInfo(
            path=str(folder_path),
            name=folder_path.name,
        )

        try:
            for entry in sorted(os.scandir(folder_path), key=lambda e: e.name.lower()):
                if entry.is_dir(follow_symlinks=False):
                    info.has_subfolders = True
                    info.subfolder_count += 1
                    # Recursively count files in subfolders
                    for root, dirs, files in os.walk(entry.path):
                        for fname in files:
                            if self._is_ignored(fname):
                                continue
                            fpath = os.path.join(root, fname)
                            try:
                                fsize = os.path.getsize(fpath)
                                rel_path = os.path.relpath(fpath, folder_path)
                                info.files.append(FileInfo(
                                    name=fname,
                                    relative_path=rel_path,
                                    size=fsize,
                                ))
                                info.total_size += fsize
                                info.file_count += 1
                            except OSError:
                                continue
                elif entry.is_file(follow_symlinks=False):
                    if self._is_ignored(entry.name):
                        continue
                    try:
                        fsize = entry.stat().st_size
                        info.files.append(FileInfo(
                            name=entry.name,
                            relative_path=entry.name,
                            size=fsize,
                        ))
                        info.total_size += fsize
                        info.file_count += 1
                    except OSError:
                        continue
        except PermissionError:
            pass

        return info

    def _normalize_folder_name(self, name: str) -> str:
        """
        Normalize a folder name for comparison.
        Strips trailing ' 2', ' 3', dates, etc.
        """
        # First, remove trailing time/date patterns like ' 2.26.52 PM' or ' 2:26:52 PM'
        normalized = re.sub(r'\s+\d{1,2}[\.:]\d{2}[\.:]\d{2}(?:\s*[AP]M)?$', '', name, flags=re.IGNORECASE)
        # Remove trailing date patterns like ' [2020]', ' (2000)'
        normalized = re.sub(r'\s*[\[\(]\d{4}[\]\)]$', '', normalized)
        # Remove trailing ' 2', ' 3', etc.
        normalized = re.sub(r'\s+\d+$', '', normalized)
        # Lowercase for comparison
        normalized = normalized.lower().strip()
        return normalized

    def _find_candidate_pairs(self, folders: list[str]) -> list[tuple[str, str, str]]:
        """
        Find pairs of folders that might be duplicates (works with relative paths).
        Returns list of (folder_a, folder_b, match_type).
        """
        candidates = []
        seen = set()

        # Strategy 1: Exact suffix match (e.g., "Folder" and "Folder 2")
        folder_set = set(folders)
        for folder in folders:
            if self._cancelled:
                break
            folder_name = Path(folder).name
            # Check for ' 2', ' 3', etc. suffix
            match = re.match(r'^(.+?)\s+(\d+)$', folder_name)
            if match:
                base_name = match.group(1)
                parent = Path(folder).parent
                base_folder = str(parent / base_name) if str(parent) != "." else base_name
                if base_folder in folder_set:
                    pair = tuple(sorted([base_folder, folder]))
                    if pair not in seen:
                        seen.add(pair)
                        candidates.append((base_folder, folder, "exact_suffix"))

        # Strategy 2: Normalized name grouping
        normalized_groups = defaultdict(list)
        for folder in folders:
            folder_name = Path(folder).name
            norm = self._normalize_folder_name(folder_name)
            if norm:  # skip empty normalizations
                normalized_groups[norm].append(folder)

        for norm_name, group in normalized_groups.items():
            if self._cancelled:
                break
            if len(group) >= 2:
                # Create pairs from all folders in the group
                for i in range(len(group)):
                    for j in range(i + 1, len(group)):
                        pair = tuple(sorted([group[i], group[j]]))
                        if pair not in seen:
                            seen.add(pair)
                            candidates.append((group[i], group[j], "normalized"))

        # Strategy 3: Fast prefix-grouped fuzzy matching for remaining folders
        unmatched = [f for f in folders if not any(f in pair for pair in seen)]
        prefix_groups = defaultdict(list)
        for f in unmatched:
            name_lower = Path(f).name.lower()
            prefix = name_lower[:3] if len(name_lower) >= 3 else name_lower
            prefix_groups[prefix].append(f)

        for prefix, group in prefix_groups.items():
            if self._cancelled:
                break
            if len(group) < 2:
                continue
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    name_i = Path(group[i]).name.lower()
                    name_j = Path(group[j]).name.lower()
                    ratio = SequenceMatcher(None, name_i, name_j).ratio()
                    if ratio >= FUZZY_THRESHOLD:
                        pair = tuple(sorted([group[i], group[j]]))
                        if pair not in seen:
                            seen.add(pair)
                            candidates.append((group[i], group[j], "fuzzy"))

        return candidates

    def _compare_folders(
        self, folder_a: FolderInfo, folder_b: FolderInfo, deep: bool = False
    ) -> tuple[FileComparison, float]:
        """
        Compare two folders and return comparison result + confidence score.
        """
        comparison = FileComparison()

        # Build lookup dicts by relative path
        files_a = {f.relative_path.lower(): f for f in folder_a.files}
        files_b = {f.relative_path.lower(): f for f in folder_b.files}

        names_a = set(files_a.keys())
        names_b = set(files_b.keys())

        common = names_a & names_b
        only_a = names_a - names_b
        only_b = names_b - names_a

        # Files only in one folder
        for name in only_a:
            f = files_a[name]
            comparison.only_in_a.append(f.to_dict())

        for name in only_b:
            f = files_b[name]
            comparison.only_in_b.append(f.to_dict())

        # Compare common files
        hash_match_count = 0
        tag_mismatch_count = 0
        for name in common:
            fa = files_a[name]
            fb = files_b[name]

            # Check for media metadata size variation (e.g. ID3 tags, Rekordbox/Serato cues)
            size_diff = abs(fa.size - fb.size)
            ext = os.path.splitext(fa.name)[1].lower()
            is_media = ext in ('.mp3', '.wav', '.aif', '.aiff', '.flac', '.m4a', '.mp4', '.wma', '.ogg', '.jpg', '.jpeg', '.png')
            is_metadata_variation = is_media and (size_diff < 500000 or (max(fa.size, fb.size) > 0 and size_diff / max(fa.size, fb.size) < 0.05))

            if fa.size != fb.size and not is_metadata_variation:
                comparison.size_mismatched.append({
                    "name": fa.name,
                    "relative_path": fa.relative_path,
                    "size_a": fa.size,
                    "size_b": fb.size,
                })
            elif is_metadata_variation:
                # Treat as matched but flag tag mismatch
                comparison.matched_files.append({
                    "name": fa.name,
                    "relative_path": fa.relative_path,
                    "size": min(fa.size, fb.size),
                    "md5": None,
                })
                tag_mismatch_count += 1
            elif deep:
                # Compute MD5 hashes
                hash_a = self._md5_file(os.path.join(folder_a.path, fa.relative_path))
                hash_b = self._md5_file(os.path.join(folder_b.path, fb.relative_path))
                if hash_a and hash_b and hash_a == hash_b:
                    fa.md5 = hash_a
                    fb.md5 = hash_b
                    comparison.matched_files.append({
                        "name": fa.name,
                        "relative_path": fa.relative_path,
                        "size": fa.size,
                        "md5": hash_a,
                    })
                    hash_match_count += 1
                elif hash_a and hash_b:
                    comparison.hash_mismatched.append({
                        "name": fa.name,
                        "relative_path": fa.relative_path,
                        "size": fa.size,
                        "md5_a": hash_a,
                        "md5_b": hash_b,
                    })
                else:
                    # Couldn't hash, treat as matched by size
                    comparison.matched_files.append({
                        "name": fa.name,
                        "relative_path": fa.relative_path,
                        "size": fa.size,
                        "md5": None,
                    })
            else:
                # Quick scan: same name + same size = probably the same
                comparison.matched_files.append({
                    "name": fa.name,
                    "relative_path": fa.relative_path,
                    "size": fa.size,
                    "md5": None,
                })

        # Calculate confidence score
        total_files = len(names_a | names_b)
        if total_files == 0:
            confidence = 95.0
        elif len(names_a) == 0 or len(names_b) == 0:
            if len(names_b) == 0:
                confidence = 95.0
            else:
                confidence = 80.0
        else:
            matched = len(comparison.matched_files)
            mismatched = len(comparison.size_mismatched) + len(comparison.hash_mismatched)
            unique = len(comparison.only_in_a) + len(comparison.only_in_b)

            # Base score from file overlap
            overlap_score = matched / total_files * 100

            # Penalty for mismatched files
            mismatch_penalty = mismatched / total_files * 50

            # Penalty for unique files (but less severe — could just be extras)
            unique_penalty = unique / total_files * 30

            confidence = max(0, overlap_score - mismatch_penalty - unique_penalty)

            # Apply minor penalty for files with tag/metadata variations (up to 5% total)
            if tag_mismatch_count > 0:
                tag_penalty = (tag_mismatch_count / total_files) * 5.0
                confidence = max(30.0, confidence - tag_penalty)

            # Boost for deep scan with all hashes matching
            if deep and mismatched == 0 and unique == 0 and matched == total_files and tag_mismatch_count == 0:
                confidence = 100.0

        return comparison, confidence

    def _md5_file(self, filepath: str) -> Optional[str]:
        """Compute MD5 hash of a file."""
        try:
            h = hashlib.md5()
            with open(filepath, "rb") as f:
                for chunk in iter(lambda: f.read(8192), b""):
                    h.update(chunk)
            return h.hexdigest()
        except (OSError, PermissionError):
            return None

    def _generate_recommendation(self, group: DuplicateGroup) -> str:
        """Generate a human-readable recommendation."""
        c = group.confidence
        if c >= 100:
            return f"Identical — safe to delete either copy. Recovers {group.space_recoverable_human}."
        elif c >= 95:
            return "Effectively identical — minor metadata differences only. Safe to delete."
        elif c >= 80:
            return "Mostly duplicate — review the unique files before deleting."
        elif c >= 60:
            return "Partial overlap — manual review recommended."
        else:
            return "Similar names but different content — probably not duplicates."

    def quick_scan(self) -> ScanReport:
        """
        Quick scan: compare folder names and file names/sizes only.
        No MD5 hashing. Fast.
        """
        return self._scan(deep=False)

    def deep_scan(self, group_ids: Optional[list[str]] = None) -> ScanReport:
        """
        Deep scan: compare with MD5 hashing.
        Optionally only scan specific groups (by ID).
        """
        return self._scan(deep=True, group_ids=group_ids)

    def _scan(self, deep: bool = False, group_ids: Optional[list[str]] = None) -> ScanReport:
        """Core scan logic."""
        start_time = time.time()
        self.report.scan_depth = "deep" if deep else "quick"
        self.report.scan_mode = self.mode
        self.report.status = "scanning"
        self.report.timestamp = time.strftime("%Y-%m-%d %H:%M:%S")

        # Step 1: Discover folders
        scan_depth_limit = None if deep else 5
        if scan_depth_limit is None:
            self._update_progress(5, "Discovering all folders recursively (Deep Scan - unlimited depth)...")
        else:
            self._update_progress(5, f"Discovering folders up to {scan_depth_limit} levels deep...")
            
        try:
            discovered_entries = self._discover_folders(self.scan_path, max_depth=scan_depth_limit)
        except PermissionError:
            self.report.status = "error"
            self.report.current_operation = "Permission denied"
            return self.report

        folders = []
        for entry in discovered_entries:
            if self._cancelled:
                self.report.status = "cancelled"
                return self.report
            rel_path = str(Path(entry.path).relative_to(self.scan_path))
            folders.append(rel_path)

        folders.sort(key=str.lower)
        self.report.total_folders = len(folders)

        groups = []

        if self.mode == "content":
            self._update_progress(10, f"Found {len(folders)} folders. Analyzing sizes for content match...")
            
            # Phase 1: Retrieve FolderInfo for all folders (needed since names are different)
            folder_infos = []
            for idx, folder_name in enumerate(folders):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report
                
                progress = 10 + (idx / max(len(folders), 1)) * 40
                self._update_progress(progress, f"Analyzing folder size: {folder_name}")
                
                path = self.scan_path / folder_name
                if path.exists():
                    info = self._get_folder_info(path)
                    # Skip empty folders
                    if info.file_count > 0 and info.total_size > 0:
                        folder_infos.append(info)

            # Phase 2: Group folders by (file_count, total_size)
            size_groups = defaultdict(list)
            for info in folder_infos:
                size_groups[(info.file_count, info.total_size)].append(info)

            # Find candidate pairs
            candidates = []
            seen = set()
            for key, group_list in size_groups.items():
                if len(group_list) >= 2:
                    for i in range(len(group_list)):
                        for j in range(i + 1, len(group_list)):
                            info_a = group_list[i]
                            info_b = group_list[j]
                            
                            # Exclude if normalized names are same (that's Mode 1)
                            norm_a = self._normalize_folder_name(info_a.name)
                            norm_b = self._normalize_folder_name(info_b.name)
                            if norm_a == norm_b:
                                continue
                                
                            pair = tuple(sorted([info_a.name, info_b.name]))
                            if pair not in seen:
                                seen.add(pair)
                                candidates.append((info_a, info_b, "content_match"))

            self._update_progress(50, f"Found {len(candidates)} candidate pairs with same size/files. Comparing contents...")
            
            # Phase 3: Compare each pair
            total_candidates = len(candidates)
            for idx, (folder_a, folder_b, match_type) in enumerate(candidates):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                progress = 50 + (idx / max(total_candidates, 1)) * 45
                self._update_progress(progress, f"Comparing contents: {folder_a.name} ↔ {folder_b.name}")

                comparison, confidence = self._compare_folders(folder_a, folder_b, deep=deep)

                # For content match, only include if they have significant overlap
                if confidence < 40:
                    continue

                group_id = str(uuid.uuid4())[:8]
                space_recoverable = min(folder_a.total_size, folder_b.total_size)

                group = DuplicateGroup(
                    id=group_id,
                    folder_a=folder_a,
                    folder_b=folder_b,
                    confidence=confidence,
                    match_type=match_type,
                    space_recoverable=space_recoverable,
                    comparison=comparison,
                    scan_depth="deep" if deep else "quick",
                )
                
                # Recommendation logic
                c = group.confidence
                size_str = _human_size_inline(group.space_recoverable)
                if c >= 100:
                    group.recommendation = f"Identical contents despite different names! Safe to delete either. Recovers {size_str}."
                elif c >= 95:
                    group.recommendation = "Effectively identical content — minor metadata differences only."
                elif c >= 80:
                    group.recommendation = "Mostly duplicate content — review unique files before deleting."
                elif c >= 60:
                    group.recommendation = "Partial content overlap — manual review recommended."
                else:
                    group.recommendation = "Content matches in size but files differ."

                groups.append(group)

        elif self.mode == "fuzzy_content":
            self._update_progress(10, f"Found {len(folders)} folders. Analyzing files for overlap...")
            
            # Phase 1: Retrieve FolderInfo for all folders
            folder_infos = []
            for idx, folder_name in enumerate(folders):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report
                
                progress = 10 + (idx / max(len(folders), 1)) * 40
                self._update_progress(progress, f"Reading folder files: {folder_name}")
                
                path = self.scan_path / folder_name
                if path.exists():
                    info = self._get_folder_info(path)
                    if info.file_count > 0:
                        folder_infos.append(info)

            # Phase 2: Index files by (filename, size)
            file_to_folders = defaultdict(list)
            info_by_path = {}
            for info in folder_infos:
                info_by_path[info.path] = info
                for f in info.files:
                    # Index by lowercased name and size
                    key = (f.name.lower(), f.size)
                    file_to_folders[key].append(info)

            # Count shared files between folder pairs
            shared_counts = defaultdict(int)
            for key, folder_list in file_to_folders.items():
                if len(folder_list) >= 2:
                    for i in range(len(folder_list)):
                        for j in range(i + 1, len(folder_list)):
                            info_a = folder_list[i]
                            info_b = folder_list[j]
                            pair = (info_a.path, info_b.path)
                            shared_counts[pair] += 1

            # Find candidate pairs
            candidates = []
            seen = set()
            for (path_a, path_b), shared_count in shared_counts.items():
                info_a = info_by_path[path_a]
                info_b = info_by_path[path_b]
                # Avoid duplicates in candidates list
                pair_names = tuple(sorted([info_a.name, info_b.name]))
                if pair_names in seen:
                    continue

                # Exclude if normalized names are same (that's Mode 1)
                norm_a = self._normalize_folder_name(info_a.name)
                norm_b = self._normalize_folder_name(info_b.name)
                if norm_a == norm_b:
                    continue

                min_files = min(info_a.file_count, info_b.file_count)
                if min_files == 0:
                    continue

                overlap_ratio = shared_count / min_files
                
                # Criteria: at least 50% overlap AND at least 2 matching files
                # (or if the folder only has 1 file, then 1 matching file is fine)
                if overlap_ratio >= 0.50 and shared_count >= min(2, min_files):
                    seen.add(pair_names)
                    candidates.append((info_a, info_b, "fuzzy_content_match"))

            self._update_progress(50, f"Found {len(candidates)} candidate pairs with similar contents. Comparing...")

            # Phase 3: Compare each pair
            total_candidates = len(candidates)
            for idx, (folder_a, folder_b, match_type) in enumerate(candidates):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                progress = 50 + (idx / max(total_candidates, 1)) * 45
                self._update_progress(progress, f"Comparing contents: {folder_a.name} ↔ {folder_b.name}")

                comparison, confidence = self._compare_folders(folder_a, folder_b, deep=deep)

                if confidence < 35:
                    continue

                group_id = str(uuid.uuid4())[:8]
                space_recoverable = min(folder_a.total_size, folder_b.total_size)

                group = DuplicateGroup(
                    id=group_id,
                    folder_a=folder_a,
                    folder_b=folder_b,
                    confidence=confidence,
                    match_type=match_type,
                    space_recoverable=space_recoverable,
                    comparison=comparison,
                    scan_depth="deep" if deep else "quick",
                )

                # Recommendation logic
                c = group.confidence
                size_str = _human_size_inline(group.space_recoverable)
                if c >= 100:
                    group.recommendation = f"Identical contents despite different names! Safe to delete either. Recovers {size_str}."
                elif c >= 80:
                    group.recommendation = f"High content overlap ({confidence:.0f}%) — review unique files before deleting."
                elif c >= 60:
                    group.recommendation = f"Moderate content overlap — manual review recommended."
                else:
                    group.recommendation = f"Some overlapping files, but contents differ."

                groups.append(group)

        elif self.mode == "empty_folders":
            self._update_progress(10, f"Discovering folders on Mac & Archive (up to {scan_depth_limit or 'unlimited'} levels deep)...")
            target_roots = []
            if self.scan_path and self.scan_path.exists():
                target_roots.append(self.scan_path)
            
            mac_paths = self.computer_paths if self.computer_paths else [
                Path(os.path.expanduser("~/Downloads")),
                Path(os.path.expanduser("~/Desktop"))
            ]
            for p in mac_paths:
                if p.exists() and p not in target_roots:
                    target_roots.append(p)

            # Discover all directories
            all_folders = []
            for root_path in target_roots:
                all_folders.extend(self._discover_folders(root_path, max_depth=scan_depth_limit))

            self.report.total_folders = len(all_folders)
            self._update_progress(30, f"Found {len(all_folders)} folders. Analyzing contents for empty/small status...")

            # Classify each discovered folder
            for idx, entry in enumerate(all_folders):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                progress = 30 + (idx / max(len(all_folders), 1)) * 65
                self._update_progress(progress, f"Analyzing: {entry.name}")

                path = Path(entry.path)
                info = self._get_folder_info(path)

                is_cat1 = (info.file_count == 0 and info.subfolder_count == 0)
                is_cat2 = (info.file_count < 5 and info.total_size < 1024 * 1024)
                is_cat3 = (info.total_size < 1024 * 1024)

                if not (is_cat1 or is_cat2 or is_cat3):
                    continue

                if is_cat1:
                    confidence = 100
                    recommendation = "Category 1: Folder is completely empty (0 files and 0 subfolders). Safe to delete."
                    match_type = "empty_0_files"
                elif is_cat2:
                    confidence = 80
                    recommendation = f"Category 2: Folder contains {info.file_count} files and is less than 1MB ({_human_size_inline(info.total_size)})."
                    match_type = "empty_under_5_files"
                else:
                    confidence = 60
                    recommendation = f"Category 3: Folder contains {info.file_count} files and is less than 1MB ({_human_size_inline(info.total_size)})."
                    match_type = "empty_under_1mb"

                group_id = str(uuid.uuid4())[:8]

                group = DuplicateGroup(
                    id=group_id,
                    folder_a=info,
                    folder_b=None,
                    confidence=confidence,
                    match_type=match_type,
                    space_recoverable=info.total_size,
                    comparison=None,
                    scan_depth="quick",
                )
                group.recommendation = recommendation
                groups.append(group)

        elif self.mode == "remix_service":
            self._update_progress(10, "Discovering folders for Remix Services...")
            target_roots = []
            if self.scan_path and self.scan_path.exists():
                target_roots.append(self.scan_path)
            
            mac_paths = self.computer_paths if self.computer_paths else [
                Path(os.path.expanduser("~/Downloads")),
                Path(os.path.expanduser("~/Desktop"))
            ]
            for p in mac_paths:
                if p.exists() and p not in target_roots:
                    target_roots.append(p)

            # Discover all directories
            all_folders = []
            for root_path in target_roots:
                all_folders.extend(self._discover_folders(root_path, max_depth=scan_depth_limit))

            self.report.total_folders = len(all_folders)
            self._update_progress(30, f"Found {len(all_folders)} folders. Matching against Remix Services...")

            # Group folders by matched remix service name
            service_groups = defaultdict(list)
            non_remix_folders = []
            for idx, entry in enumerate(all_folders):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                progress = 30 + (idx / max(len(all_folders), 1)) * 40
                self._update_progress(progress, f"Analyzing: {entry.name}")

                matched_service = None
                for service, patterns in load_remix_services().items():
                    for pattern in patterns:
                        if re.search(pattern, entry.name, re.IGNORECASE):
                            matched_service = service
                            break
                    if matched_service:
                        break

                if matched_service:
                    # Collect folder info
                    info = self._get_folder_info(Path(entry.path))
                    service_groups[matched_service].append(info)
                else:
                    non_remix_folders.append(str(entry.path))

            self.report.non_remix_count = len(non_remix_folders)
            self.report.non_remix_folders = non_remix_folders

            # Package into ScanReport groups
            self._update_progress(80, "Packaging remix service matches...")
            for service_name, folders_list in service_groups.items():
                total_size = sum(f.total_size for f in folders_list)
                
                # Mock folder_a representing the Remix Service itself
                dummy_info = FolderInfo(
                    path=str(target_roots[0] / service_name) if target_roots else f"/{service_name}",
                    name=service_name,
                    file_count=sum(f.file_count for f in folders_list),
                    total_size=total_size,
                )
                dummy_info.total_size_human = _human_size_inline(total_size)

                # Store matching folders in comparison.only_in_a
                # (so we don't pollute files, and keep list structured)
                comparison = FileComparison(
                    only_in_a=[f.to_dict() for f in folders_list]
                )

                group_id = str(uuid.uuid4())[:8]
                group = DuplicateGroup(
                    id=group_id,
                    folder_a=dummy_info,
                    folder_b=None,
                    confidence=len(folders_list),  # Use confidence field for folder count
                    match_type="remix_service",
                    space_recoverable=total_size,
                    comparison=comparison,
                    scan_depth="quick",
                )
                group.recommendation = f"Found {len(folders_list)} folders matching {service_name}."
                groups.append(group)

        elif self.mode == "local_only":
            self._update_progress(10, f"Discovering folders on Mac (up to {scan_depth_limit or 'unlimited'} levels deep)...")
            mac_paths = self.computer_paths if self.computer_paths else [
                Path(os.path.expanduser("~/Downloads")),
                Path(os.path.expanduser("~/Desktop"))
            ]
            
            # Collect all folders in all local paths
            local_folders = []
            for p in mac_paths:
                if p.exists():
                    local_folders.extend(self._discover_folders(p, max_depth=scan_depth_limit))

            self.report.total_folders = len(local_folders)
            self._update_progress(20, f"Found {len(local_folders)} folders on computer. Finding duplicate candidates...")

            # Find duplicate candidates among local_folders
            candidates = []
            seen = set()

            # Group by normalized names for normalization matches
            by_norm = defaultdict(list)
            by_name = {}
            for f in local_folders:
                by_name[f.name.lower()] = f
                norm = self._normalize_folder_name(f.name)
                if norm:
                    by_norm[norm].append(f)

            # Compare each folder with others in the list
            for i in range(len(local_folders)):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                path_a = local_folders[i]
                name_a_lower = path_a.name.lower()
                norm_a = self._normalize_folder_name(path_a.name)

                # Suffix check
                match = re.match(r'^(.+?)\s+(\d+)$', path_a.name)
                if match:
                    base_name = match.group(1).lower()
                    if base_name in by_name:
                        path_b = by_name[base_name]
                        if path_a.path != path_b.path:
                            pair = tuple(sorted([path_a.path, path_b.path]))
                            if pair not in seen:
                                candidates.append((path_a, path_b, "exact_suffix"))
                                seen.add(pair)

                # Normalized name check
                if norm_a in by_norm:
                    for path_b in by_norm[norm_a]:
                        if path_a.path != path_b.path:
                            pair = tuple(sorted([path_a.path, path_b.path]))
                            if pair not in seen:
                                candidates.append((path_a, path_b, "normalized"))
                                seen.add(pair)

                # Fuzzy sequence matcher check against remaining folders
                for j in range(i + 1, len(local_folders)):
                    path_b = local_folders[j]
                    pair = tuple(sorted([path_a.path, path_b.path]))
                    if pair in seen:
                        continue
                    ratio = SequenceMatcher(
                        None,
                        path_a.name.lower(),
                        path_b.name.lower(),
                    ).ratio()
                    if ratio >= FUZZY_THRESHOLD:
                        candidates.append((path_a, path_b, "fuzzy"))
                        seen.add(pair)

            self._update_progress(50, f"Found {len(candidates)} candidate pairs. Comparing contents...")

            total_candidates = len(candidates)
            for idx, (path_a, path_b, match_type) in enumerate(candidates):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                progress = 50 + (idx / max(total_candidates, 1)) * 45
                self._update_progress(progress, f"Comparing: {path_a.name} ↔ {path_b.name}")

                folder_a = self._get_folder_info(Path(path_a.path))
                folder_b = self._get_folder_info(Path(path_b.path))

                comparison, confidence = self._compare_folders(folder_a, folder_b, deep=deep)

                if confidence < 30:
                    continue

                group_id = str(uuid.uuid4())[:8]
                space_recoverable = min(folder_a.total_size, folder_b.total_size)

                group = DuplicateGroup(
                    id=group_id,
                    folder_a=folder_a,
                    folder_b=folder_b,
                    confidence=confidence,
                    match_type=match_type,
                    space_recoverable=space_recoverable,
                    comparison=comparison,
                    scan_depth="deep" if deep else "quick",
                )

                c = group.confidence
                size_str = _human_size_inline(group.space_recoverable)
                if folder_a.file_count == 0 and folder_b.file_count == 0:
                    group.recommendation = "Both folders are empty. Safe to delete either."
                elif folder_b.file_count == 0:
                    group.recommendation = "Folder B is empty. Safe to delete Folder B copy."
                elif folder_a.file_count == 0:
                    group.recommendation = "Folder A is empty. Safe to delete Folder A copy."
                else:
                    if c >= 100:
                        group.recommendation = f"Identical — safe to delete. Recovers {size_str}."
                    elif c >= 95:
                        group.recommendation = "Effectively identical — minor metadata differences only. Safe to delete."
                    elif c >= 80:
                        group.recommendation = "Mostly duplicate — review the unique files before deleting."
                    elif c >= 60:
                        group.recommendation = "Partial overlap — manual review recommended."
                    else:
                        group.recommendation = "Similar names but different content — probably not duplicates."

                groups.append(group)

        elif self.mode in ("mac_compare", "compilation_compare"):
            self._update_progress(10, f"Discovering folders on Mac & Archive (up to {scan_depth_limit or 'unlimited'} levels deep)...")
            folders_a = self._discover_folders(self.scan_path, max_depth=scan_depth_limit)

            folders_b = []
            mac_paths = self.computer_paths if self.computer_paths else [
                Path(os.path.expanduser("~/Downloads")),
                Path(os.path.expanduser("~/Desktop"))
            ]
            for p in mac_paths:
                if p.exists():
                    folders_b.extend(self._discover_folders(p, max_depth=scan_depth_limit))

            self.report.total_folders = len(folders_a) + len(folders_b)
            self._update_progress(20, f"Found {len(folders_a)} external folders and {len(folders_b)} Mac folders. Matching...")

            candidates = []
            seen = set()

            b_by_name = {f.name.lower(): f for f in folders_b}
            b_by_norm = defaultdict(list)
            for f in folders_b:
                norm = self._normalize_folder_name(f.name)
                if norm:
                    b_by_norm[norm].append(f)

            for entry_a in folders_a:
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                name_a_lower = entry_a.name.lower()
                norm_a = self._normalize_folder_name(entry_a.name)

                match = re.match(r'^(.+?)\s+(\d+)$', entry_a.name)
                if match:
                    base_name = match.group(1).lower()
                    if base_name in b_by_name:
                        candidates.append((entry_a, b_by_name[base_name], "exact_suffix"))
                        seen.add((entry_a.path, b_by_name[base_name].path))

                for entry_b in folders_b:
                    match_b = re.match(r'^(.+?)\s+(\d+)$', entry_b.name)
                    if match_b:
                        base_name_b = match_b.group(1).lower()
                        if base_name_b == name_a_lower:
                            pair = (entry_a.path, entry_b.path)
                            if pair not in seen:
                                candidates.append((entry_a, entry_b, "exact_suffix"))
                                seen.add(pair)

                if norm_a in b_by_norm:
                    for entry_b in b_by_norm[norm_a]:
                        pair = (entry_a.path, entry_b.path)
                        if pair not in seen:
                            candidates.append((entry_a, entry_b, "normalized"))
                            seen.add(pair)

                for entry_b in folders_b:
                    pair = (entry_a.path, entry_b.path)
                    if pair in seen:
                        continue
                    ratio = SequenceMatcher(
                        None,
                        entry_a.name.lower(),
                        entry_b.name.lower(),
                    ).ratio()
                    if ratio >= FUZZY_THRESHOLD:
                        candidates.append((entry_a, entry_b, "fuzzy"))
                        seen.add(pair)

            self._update_progress(50, f"Found {len(candidates)} candidate pairs. Comparing contents...")

            total_candidates = len(candidates)
            for idx, (entry_a, entry_b, match_type) in enumerate(candidates):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                progress = 50 + (idx / max(total_candidates, 1)) * 45
                self._update_progress(progress, f"Comparing: {entry_a.name} ↔ {entry_b.name}")

                folder_a = self._get_folder_info(Path(entry_a.path))
                folder_b = self._get_folder_info(Path(entry_b.path))

                comparison, confidence = self._compare_folders(folder_a, folder_b, deep=deep)

                if confidence < 30:
                    continue

                group_id = str(uuid.uuid4())[:8]
                space_recoverable = min(folder_a.total_size, folder_b.total_size)

                group = DuplicateGroup(
                    id=group_id,
                    folder_a=folder_a,
                    folder_b=folder_b,
                    confidence=confidence,
                    match_type=match_type,
                    space_recoverable=space_recoverable,
                    comparison=comparison,
                    scan_depth="deep" if deep else "quick",
                )

                c = group.confidence
                size_str = _human_size_inline(group.space_recoverable)
                if folder_a.file_count == 0 and folder_b.file_count == 0:
                    group.recommendation = "Both folders are empty. Safe to delete either."
                elif folder_b.file_count == 0:
                    group.recommendation = "Folder B is empty. Safe to delete Folder B copy."
                elif folder_a.file_count == 0:
                    group.recommendation = "Folder A is empty. Safe to delete Folder A copy."
                else:
                    if c >= 100:
                        group.recommendation = f"Identical — safe to delete from Downloads/Desktop. Recovers {size_str}."
                    elif c >= 95:
                        group.recommendation = "Effectively identical — minor metadata differences only. Safe to delete."
                    elif c >= 80:
                        group.recommendation = "Mostly duplicate — review the unique files before deleting."
                    elif c >= 60:
                        group.recommendation = "Partial overlap — manual review recommended."
                    else:
                        group.recommendation = "Similar names but different content — probably not duplicates."

                groups.append(group)

        else:
            # Mode 1: name-based
            self._update_progress(10, f"Found {len(folders)} folders. Finding candidates...")
            
            # Step 2: Find candidate pairs
            candidates = self._find_candidate_pairs(folders)
            self._update_progress(20, f"Found {len(candidates)} candidate pairs. Comparing...")
            
            # Step 3: Compare each pair
            total_candidates = len(candidates)
            for idx, (name_a, name_b, match_type) in enumerate(candidates):
                if self._cancelled:
                    self.report.status = "cancelled"
                    return self.report

                progress = 20 + (idx / max(total_candidates, 1)) * 75
                self._update_progress(progress, f"Comparing: {name_a} ↔ {name_b}")

                path_a = self.scan_path / name_a
                path_b = self.scan_path / name_b

                if not path_a.exists() or not path_b.exists():
                    continue

                folder_a = self._get_folder_info(path_a)
                folder_b = self._get_folder_info(path_b)

                group_id = str(uuid.uuid4())[:8]

                comparison, confidence = self._compare_folders(folder_a, folder_b, deep=deep)

                # Only include groups with meaningful overlap
                if confidence < 30:
                    continue

                # Calculate recoverable space (the smaller folder)
                space_recoverable = min(folder_a.total_size, folder_b.total_size)

                group = DuplicateGroup(
                    id=group_id,
                    folder_a=folder_a,
                    folder_b=folder_b,
                    confidence=confidence,
                    match_type=match_type,
                    space_recoverable=space_recoverable,
                    comparison=comparison,
                    scan_depth="deep" if deep else "quick",
                )
                
                # Recommendation logic
                c = group.confidence
                size_str = _human_size_inline(group.space_recoverable)
                if folder_a.file_count == 0 and folder_b.file_count == 0:
                    group.recommendation = "Both folders are empty. Safe to delete either."
                elif folder_b.file_count == 0:
                    group.recommendation = "Folder B is empty. Safe to delete Folder B copy."
                elif folder_a.file_count == 0:
                    group.recommendation = "Folder A is empty. Safe to delete Folder A copy."
                else:
                    if c >= 100:
                        group.recommendation = f"Identical — safe to delete either copy. Recovers {size_str}."
                    elif c >= 95:
                        group.recommendation = "Effectively identical — minor metadata differences only. Safe to delete."
                    elif c >= 80:
                        group.recommendation = "Mostly duplicate — review the unique files before deleting."
                    elif c >= 60:
                        group.recommendation = "Partial overlap — manual review recommended."
                    else:
                        group.recommendation = "Similar names but different content — probably not duplicates."

                groups.append(group)

        # Sort by confidence (highest first)
        groups.sort(key=lambda g: g.confidence, reverse=True)

        # Finalize report
        self.report.groups = groups
        self.report.total_groups = len(groups)
        self.report.total_recoverable = sum(g.space_recoverable for g in groups if g.confidence >= 80) if self.mode != "remix_service" else 0
        self.report.scan_duration_seconds = time.time() - start_time
        self.report.status = "complete"
        self._update_progress(100, "Scan complete!")

        return self.report


def _human_size_inline(size_bytes: int) -> str:
    """Convert bytes to human-readable string (standalone version)."""
    if size_bytes == 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    size = float(size_bytes)
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    return f"{size:.1f} {units[i]}"


# --- CLI entry point ---

if __name__ == "__main__":
    import sys

    scan_path = sys.argv[1] if len(sys.argv) > 1 else "/Volumes/X31"
    print(f"🔍 Scanning: {scan_path}")

    def progress(pct, msg):
        print(f"  [{pct:.0f}%] {msg}")

    scanner = Scanner(scan_path, progress_callback=progress)
    report = scanner.quick_scan()

    output_path = os.path.join(os.path.dirname(__file__), "scan_results.json")
    report.save(output_path)

    print(f"\n✅ Scan complete!")
    print(f"   Folders scanned: {report.total_folders}")
    print(f"   Duplicate groups: {report.total_groups}")
    print(f"   Recoverable space: {report.to_dict()['total_recoverable_human']}")
    print(f"   Duration: {report.to_dict()['scan_duration_human']}")
    print(f"   Results saved to: {output_path}")
