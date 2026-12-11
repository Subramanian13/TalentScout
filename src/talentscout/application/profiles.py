"""Current candidate profile versions (the source of truth used to detect stale assessments)."""
import json
from pathlib import Path
from threading import Lock


class ProfileVersionProvider:
    """File-backed provider; reloads when the file changes. Production: a profile service/DB."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._mtime = -1.0
        self._versions: dict[str, int] = {}
        self._lock = Lock()

    def versions(self, ids: list[str]) -> dict[str, int | None]:
        with self._lock:
            mtime = self.path.stat().st_mtime
            if mtime != self._mtime:
                rows = json.loads(self.path.read_text())
                self._versions = {r["id"]: int(r.get("profile_version", 1)) for r in rows}
                self._mtime = mtime
            return {pid: self._versions.get(pid) for pid in ids}
