"""Тест на паузу запису: коли вільної оперативної пам'яті менше за межу, генератор не пише
нових пакетів і продовжує, лише коли пам'яті стане більше за межу продовження."""
import threading

from fashion.adapters.system_memory import LinuxMemoryProbe
from fashion.adapters.workers.generator import DataGenerator
from fashion.application.ports_out import MemoryProbe


class FakeProbe(MemoryProbe):
    """Повертає заздалегідь задані значення вільної пам'яті, останнє — далі без змін."""
    def __init__(self, values, pause_below_mb=500, resume_above_mb=1000):
        self.values, self.pause_below_mb, self.resume_above_mb = list(values), pause_below_mb, resume_above_mb
        self.reads = 0

    def available_mb(self):
        self.reads += 1
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


class FakeFacade:
    def __init__(self, probe):
        self.probe, self.saved_after_reads = probe, []

    def save_batch(self, batch):
        self.saved_after_reads.append(self.probe.reads)


class FakeWorkers:
    def __init__(self):
        self.counters = {}

    def report(self, worker, counters):
        for name, value in counters.items():
            self.counters[name] = self.counters.get(name, 0) + value


def _write_meminfo(root, available_kb):
    (root / "proc").mkdir(parents=True, exist_ok=True)
    (root / "proc" / "meminfo").write_text(f"MemTotal: 16000000 kB\nMemAvailable: {available_kb} kB\n")


def test_probe_reads_meminfo_and_container_limit(tmp_path):
    _write_meminfo(tmp_path, 2048 * 1024)
    assert LinuxMemoryProbe(1024, root=str(tmp_path)).available_mb() == 2048

    cgroup = tmp_path / "sys" / "fs" / "cgroup"
    cgroup.mkdir(parents=True)
    (cgroup / "memory.max").write_text(str(1024 * 2 ** 20))
    (cgroup / "memory.current").write_text(str(900 * 2 ** 20))
    assert LinuxMemoryProbe(1024, root=str(tmp_path)).available_mb() == 124   # ліміт контейнера тісніший

    assert LinuxMemoryProbe(1024, root=str(tmp_path / "nothing")).available_mb() is None
    assert LinuxMemoryProbe(1024).resume_above_mb == 1536


def test_generator_pauses_while_memory_is_low_and_resumes():
    probe = FakeProbe([300, 300, 700, 1200])          # пауза, пауза, ще мало (<1000), вистачає
    facade, workers = FakeFacade(probe), FakeWorkers()
    generator = DataGenerator(facade, rate_per_second=0, seed=1, workers=workers, memory=probe)
    generator.MEMORY_POLL_SECONDS = 0.01
    assert generator.run(count=20) == 20
    assert facade.saved_after_reads and min(facade.saved_after_reads) >= 4   # жодного запису під час паузи
    assert workers.counters["memory_pauses"] == 1 and not generator.memory_paused


def test_hysteresis_does_not_flap_near_limit():
    probe = FakeProbe([450, 550, 900, 1100, 600, 450])
    generator = DataGenerator(FakeFacade(probe), memory=probe)
    states = [generator._memory_low() for _ in range(6)]
    assert states == [True, True, True, False, False, True]


def test_stop_during_memory_pause_writes_nothing():
    probe = FakeProbe([100])
    facade = FakeFacade(probe)
    generator = DataGenerator(facade, rate_per_second=0, memory=probe)
    generator.MEMORY_POLL_SECONDS = 0.01
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    assert generator.run(stop=stop) == 0 and facade.saved_after_reads == []
