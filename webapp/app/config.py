import os

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data"))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")

MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "200"))
JOB_TTL_S = int(os.environ.get("JOB_TTL_S", "7200"))
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "2"))
FORCE_DIFFLIB = os.environ.get("FORCE_DIFFLIB", "") in ("1", "true", "yes")
DIFF_ENGINE = os.environ.get("DIFF_ENGINE", "structured").strip().lower()
if DIFF_ENGINE not in ("structured", "legacy"):
    DIFF_ENGINE = "structured"

# Server render scales. The PNG for bucket z is rendered at z * BASE_RENDER_SCALE
# times the page's point size, so bucket 1.0 ≈ 108 DPI.
ZOOM_BUCKETS = [0.75, 1.0, 1.5, 2.0, 3.0]
BASE_RENDER_SCALE = 1.5

# Per-job page-PNG cache: prune oldest files when the count exceeds this.
PAGE_CACHE_MAX_FILES = 600
PAGE_CACHE_PRUNE_TO = 450

SWEEP_INTERVAL_S = 300
