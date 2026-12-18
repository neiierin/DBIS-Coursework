"""Map-reduce по шардах MongoDB: кількість моделей одягу за матеріалом."""
import time
from collections import defaultdict

from fashion.application.dto import (
    MapReduceResultDto, MaterialStatDto, ShardDistributionDto, ShardMapResultDto, ShardSummaryDto,
)
from fashion.application.errors import DependencyUnavailableError
from fashion.application.ports_out import ShardQueryRepository


class ShardMapReduceService:
    """Статистика матеріалів моделей одягу: map на кожному шарді, reduce тут.

    Стійкість: map читає з будь-якого живого члена набору реплік, тож падіння 1 або 2 з 3
    членів шарду на результат не впливає (первинний вузол для читання не потрібен). Лише
    коли недоступні всі 3 члени шарду, результат стає частковим (unavailable_shards)."""
    QUERY = "Кількість моделей одягу за матеріалом і найпоширеніший тип для кожного матеріалу"

    def __init__(self, shard_repository: ShardQueryRepository):
        self._shards = shard_repository

    def garment_material_statistics(self) -> MapReduceResultDto:
        started = time.perf_counter()
        partials = self._shards.map_garment_materials()          # map + combine на шардах
        map_ms = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        rows = self._reduce([p for p in partials if p.available])   # reduce
        reduce_ms = (time.perf_counter() - started) * 1000

        # Вибір доступності над повнотою (AP для аналітики): шард, у якому не живий жоден член
        # набору реплік, пропускається — користувач бачить частковий результат з позначкою,
        # які шарди не враховано, замість помилки 503 на всю сторінку.
        # Перевірка через mongos тоді неможлива (mongos теж не дістане той шард) — пропускаємо.
        unavailable = [p.shard for p in partials if not p.available]
        router_ms, router_check_ok, router_error = 0.0, None, ""
        if unavailable:
            router_error = "шард недоступний: mongos його теж не дістане"
        else:
            started = time.perf_counter()
            try:
                via_router = self._shards.aggregate_garment_materials_via_router()
                router_check_ok = {r.material: r.total for r in rows} == via_router
            except DependencyUnavailableError as error:
                # Map напряму вдався (живий член шарду відповідає), а mongos — ні: шард без
                # первинного вузла ще не оновив метадані маршрутизації. Результат map повний.
                router_error = str(error)
            router_ms = (time.perf_counter() - started) * 1000

        return MapReduceResultDto(
            query=self.QUERY,
            total_documents=sum(p.documents for p in partials),
            rows=rows,
            shards=[ShardSummaryDto(p.shard, p.host, p.documents,
                                    sum(len(types) for types in p.counts.values()), p.elapsed_ms,
                                    p.available, p.error)
                    for p in partials],
            map_ms=round(map_ms, 2),
            reduce_ms=round(reduce_ms, 3),
            router_ms=round(router_ms, 2),
            router_check_ok=router_check_ok,
            router_error=router_error,
            unavailable_shards=unavailable,
        )

    @staticmethod
    def _reduce(partials: list[ShardMapResultDto]) -> list[MaterialStatDto]:
        totals: dict[str, int] = defaultdict(int)
        by_shard: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        by_type: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for partial in partials:
            for material, types in partial.counts.items():
                for garment_type, count in types.items():
                    totals[material] += count
                    by_shard[material][partial.shard] += count
                    by_type[material][garment_type] += count
        rows = []
        for material, total in sorted(totals.items(), key=lambda item: (-item[1], item[0])):
            top_type, top_count = max(by_type[material].items(), key=lambda item: (item[1], item[0]))
            rows.append(MaterialStatDto(material, total, dict(by_shard[material]), top_type, top_count))
        return rows

    def shard_distribution(self) -> list[ShardDistributionDto]:
        return self._shards.document_distribution()
