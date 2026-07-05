# 💿 Dupalicious

**DJ Music Library Duplicate Finder**

A tool to find and review duplicate folders in large DJ music libraries. Scans folder names for duplicates, compares file contents, and presents results in a beautiful dark-themed dashboard with confidence scores.

## Features

- **Quick Scan** — Compares folder names and file sizes (fast, seconds)
- **Deep Scan** — Adds MD5 hash verification (slower, accurate)
- **Confidence Scoring** — 100% = identical, down to 30% = similar names
- **Side-by-side comparison** — See exactly which files match, differ, or are unique
- **Per-group deep scan** — Verify individual pairs with MD5 without scanning everything
- **Filters & search** — Filter by confidence, sort by size, search by name
- **Safe mode** — No deletion. Recommendations only.

## Setup

```bash
cd Dupalicious
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

### Web Dashboard (recommended)

```bash
python app.py
```

Open http://localhost:5555 in your browser.

### CLI Scanner (standalone)

```bash
python scanner.py /Volumes/X31
```

Outputs `scan_results.json` with all findings.

## How It Works

1. **Discovery** — Scans top-level folders in your music library
2. **Candidate Detection** — Finds pairs with similar names (e.g., "Folder" and "Folder 2")
3. **Content Comparison** — Compares file names, sizes, and optionally MD5 hashes
4. **Confidence Scoring** — Calculates how likely two folders are true duplicates
5. **Review** — You review results in the dashboard and decide what to delete manually
