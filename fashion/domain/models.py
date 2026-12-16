# Доменні моделі
from dataclasses import dataclass, field
from uuid import UUID

# Сезони колекцій: у БД зберігається код, у текстах і в UI — українська назва
SEASON_LABELS = {
    "SS": "весна-літо",
    "FW": "осінь-зима",
    "Resort": "круїзна",
    "Pre-Fall": "передосіння",
}
SEASONS = tuple(SEASON_LABELS)

# Designer
@dataclass
class Designer:
    id: UUID
    name: str
    biography: str
    style: str
    version: int = 1   # оптимістичне блокування: +1 при кожному оновленні

# Brand
@dataclass
class Brand:
    id: UUID
    name: str
    head_designer_id: UUID
    style_category: str
    version: int = 1

# Collection
@dataclass
class Collection:
    id: UUID
    title: str
    season: str
    year: int
    concept_description: str
    press_release: str
    video_url: str
    brand_id: UUID
    designer_ids: list[UUID] = field(default_factory=list)
    critic_review: str = ""
    brand_style: str = ""   # копія стилю бренду: фільтр за стилем без звернення до брендів
    version: int = 1

# Garment
@dataclass
class Garment:
    id: UUID
    collection_id: UUID
    type: str
    name: str
    material: str
    version: int = 1