"""Скільки оперативної пам'яті ще вільно: /proc/meminfo і, якщо контейнеру задано ліміт, cgroup v2."""
from pathlib import Path

from fashion.application.ports_out import MemoryProbe


class LinuxMemoryProbe(MemoryProbe):
    def __init__(self, pause_below_mb: float, resume_above_mb: float | None = None, root: str = "/"):
        self.pause_below_mb = pause_below_mb
        self.resume_above_mb = resume_above_mb if resume_above_mb is not None else pause_below_mb + 512
        self._root = Path(root)

    def available_mb(self) -> float | None:
        free = []
        try:
            for line in (self._root / "proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    free.append(int(line.split()[1]) / 1024)
                    break
        except OSError:
            pass
        try:   # ліміт контейнера (docker run -m): вільно лише до нього
            cgroup = self._root / "sys/fs/cgroup"
            limit = (cgroup / "memory.max").read_text().strip()
            if limit != "max":
                free.append((int(limit) - int((cgroup / "memory.current").read_text())) / 2 ** 20)
        except (OSError, ValueError):
            pass
        return min(free) if free else None   # не Linux — даних немає, пауз не буде
