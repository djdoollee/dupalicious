"""
Dupalicious — Data models for scan results.
"""

import os
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Optional


@dataclass
class FileInfo:
    """Information about a single file."""
    name: str
    relative_path: str
    size: int
    md5: Optional[str] = None

    def to_dict(self):
        return asdict(self)


@dataclass
class FolderInfo:
    """Information about a scanned folder."""
    path: str
    name: str
    file_count: int = 0
    total_size: int = 0
    files: list[FileInfo] = field(default_factory=list)
    has_subfolders: bool = False
    subfolder_count: int = 0

    def to_dict(self):
        return {
            "path": self.path,
            "name": self.name,
            "file_count": self.file_count,
            "total_size": self.total_size,
            "total_size_human": human_size(self.total_size),
            "files": [f.to_dict() for f in self.files],
            "has_subfolders": self.has_subfolders,
            "subfolder_count": self.subfolder_count,
        }


@dataclass
class FileComparison:
    """Comparison result between files in two folders."""
    matched_files: list[dict] = field(default_factory=list)       # files identical in both
    size_mismatched: list[dict] = field(default_factory=list)      # same name, different size
    only_in_a: list[dict] = field(default_factory=list)            # only in folder A
    only_in_b: list[dict] = field(default_factory=list)            # only in folder B
    hash_mismatched: list[dict] = field(default_factory=list)      # same name+size, different hash

    def to_dict(self):
        return asdict(self)


@dataclass
class DuplicateGroup:
    """A group of folders suspected to be duplicates."""
    id: str
    folder_a: FolderInfo
    folder_b: Optional[FolderInfo]
    confidence: float                  # 0.0 - 100.0
    match_type: str                    # "exact_suffix", "normalized", "fuzzy"
    space_recoverable: int = 0         # bytes that could be freed
    comparison: Optional[FileComparison] = None
    recommendation: str = ""
    scan_depth: str = "quick"          # "quick" or "deep"

    def to_dict(self):
        conf_color = confidence_color(self.confidence)
        conf_label = confidence_label(self.confidence)
        rec = self.recommendation

        # If Folder B (Mac) contains 0 unique files, but Folder A (X31) has some unique files,
        # it is a subset and 100% safe to delete B because A has everything B has and more.
        if self.comparison and len(self.comparison.only_in_b) == 0 and len(self.comparison.only_in_a) > 0:
            conf_color = "pink"
            conf_label = "B Redundant"
            rec = "Safe to delete Folder B — Folder A (X31) contains all tracks in Folder B (plus extra tracks)."

        return {
            "id": self.id,
            "folder_a": self.folder_a.to_dict(),
            "folder_b": self.folder_b.to_dict() if self.folder_b else None,
            "confidence": round(self.confidence, 1),
            "confidence_label": conf_label,
            "confidence_color": conf_color,
            "match_type": self.match_type,
            "match_type_label": match_type_label(self.match_type),
            "space_recoverable": self.space_recoverable,
            "space_recoverable_human": human_size(self.space_recoverable),
            "comparison": self.comparison.to_dict() if self.comparison else None,
            "recommendation": rec,
            "scan_depth": self.scan_depth,
        }


@dataclass
class ScanReport:
    """Complete scan report."""
    timestamp: str = ""
    scan_path: str = ""
    scan_depth: str = "quick"
    total_folders: int = 0
    total_groups: int = 0
    total_recoverable: int = 0
    groups: list[DuplicateGroup] = field(default_factory=list)
    scan_duration_seconds: float = 0.0
    status: str = "pending"            # "pending", "scanning", "complete", "error"
    progress: float = 0.0             # 0.0 - 100.0
    current_operation: str = ""
    scan_mode: str = "name"
    non_remix_count: Optional[int] = None
    non_remix_folders: list[str] = field(default_factory=list)

    def to_dict(self):
        d = {
            "timestamp": self.timestamp,
            "scan_path": self.scan_path,
            "scan_depth": self.scan_depth,
            "total_folders": self.total_folders,
            "total_groups": self.total_groups,
            "total_recoverable": self.total_recoverable,
            "total_recoverable_human": human_size(self.total_recoverable),
            "scan_duration_seconds": round(self.scan_duration_seconds, 1),
            "scan_duration_human": human_duration(self.scan_duration_seconds),
            "status": self.status,
            "progress": round(self.progress, 1),
            "current_operation": self.current_operation,
            "scan_mode": self.scan_mode,
            "groups": [g.to_dict() for g in self.groups],
        }
        if self.non_remix_count is not None:
            d["non_remix_count"] = self.non_remix_count
            d["non_remix_folders"] = self.non_remix_folders
        return d

    def save(self, path: str):
        """Save report to JSON file."""
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)

    @staticmethod
    def load(path: str) -> dict:
        """Load report from JSON file. Returns default fallback structure if missing or corrupted."""
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
        except Exception as e:
            print(f"ERROR: Failed to load results file {path}: {e}")
            
        return {
            "status": "none",
            "progress": 0,
            "current_operation": "",
            "total_folders": 0,
            "total_files": 0,
            "space_recoverable": 0,
            "groups": [],
            "scan_mode": "",
            "scan_depth": "quick",
            "timestamp": ""
        }


# --- Helper functions ---

def human_size(size_bytes: int) -> str:
    """Convert bytes to human-readable string."""
    if size_bytes == 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    size = float(size_bytes)
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    return f"{size:.1f} {units[i]}"


def human_duration(seconds: float) -> str:
    """Convert seconds to human-readable duration."""
    if seconds < 60:
        return f"{seconds:.0f}s"
    elif seconds < 3600:
        m, s = divmod(int(seconds), 60)
        return f"{m}m {s}s"
    else:
        h, rem = divmod(int(seconds), 3600)
        m, s = divmod(rem, 60)
        return f"{h}h {m}m {s}s"


def confidence_label(confidence: float) -> str:
    """Get human-readable label for confidence level."""
    if confidence >= 100:
        return "Identical"
    elif confidence >= 95:
        return "Effectively Identical"
    elif confidence >= 80:
        return "Mostly Duplicate"
    elif confidence >= 60:
        return "Partial Overlap"
    else:
        return "Not Duplicates"


def confidence_color(confidence: float) -> str:
    """Get CSS color class for confidence level."""
    if confidence >= 95:
        return "green"
    elif confidence >= 80:
        return "yellow"
    elif confidence >= 60:
        return "orange"
    else:
        return "red"


def match_type_label(match_type: str) -> str:
    """Get human-readable label for match type."""
    labels = {
        "exact_suffix": "Name + Suffix (e.g., 'Folder 2')",
        "normalized": "Normalized Name Match",
        "fuzzy": "Fuzzy Name Match",
        "content_match": "Identical Content (Different Names)",
        "fuzzy_content_match": "Similar Content (Different Names)",
        "empty_0_files": "Category 1: Completely Empty (0 files, 0 subfolders)",
        "empty_under_5_files": "Category 2: Small (< 5 files, < 1MB)",
        "empty_under_1mb": "Category 3: Very Small (< 1MB)",
    }
    return labels.get(match_type, match_type)
