# Звіт про роботу

**Курсова робота з ДБІС — інформаційна система про модних дизайнерів, бренди, колекції та моделі одягу (пакет `fashion`)**
Автори: Mariia Pavliuk, Adelina Khytrenko, Kadina Diana

## Журнал звіту

| Дата | Що додано | Стан коду |
|---|---|---|
| 14.12.2026 | Розділ 1: огляд архітектури, схеми модулів і класів, проєктні схеми взаємодії, результати огляду | `main`, коміт `a89086f` — сигнатури без реалізації |
| 14.12.2026 | Розділ 2: контейнеризація — рішення та обґрунтування, схема розгортання, власний образ і зв'язка «застосунок + MongoDB» | `MongoDesignerRepository` реалізовано, додано Docker-файли |
| 14.12.2026 | Розділ 3: аналіз потреб системи — RDBMS чи NoSQL | — |
| 14.12.2026 | Розділ 4: теорема CAP — компроміси за частинами системи та надійність БД | — |
| 15.12.2026 | Розділ 5: обрані СУБД і версії, схема проєкту з назвами СУБД | — |
| 15.12.2026 | Розділ 6: MongoDB — дані, запити на запис і пошук, генератор даних | реалізовано всі адаптери MongoDB, CRUD-сервіси, генератор |
| 15.12.2026 | Розділ 7: вебінтерфейс — повний шлях запиту від браузера до БД | FastAPI + односторінковий фронтенд |
| 15.12.2026 | Розділ 8: партиціювання і шардинг MongoDB, порівняння швидкості запису | кластер: config-сервер, 3 шарди, mongos |
| 15.12.2026 | Розділ 9: map-reduce по шардах та інтерфейс результатів | `ShardMapReduceService` |
| 15.12.2026 | Розділ 10: третя технологія — Elasticsearch, повнотекстовий пошук в UI | Elasticsearch 8.17 |
| 15.12.2026 | Розділ 11: звірка з методичними вказівками і варіантом 11, виправлення невідповідностей: Neo4j, Redis, панель керування, логування з конфігурації, тести, навантаження, відмова шарду | Neo4j 5, Redis 7, pytest; нова палітра UI |
| _після завершення реалізації_ | Розділ 12: фінальна схема взаємодії елементів | — |

---

## 1. Огляд архітектури — 14.12.2026

> **Стан коду на дату огляду:** гілка `main`, коміт `a89086f` («Заглушки»). Усі класи та сигнатури методів визначено, але тіла методів і `build_application()` у `main.py` ще порожні. Тому схеми нижче показують **запроєктовані** зв'язки: їх встановлено за імпортами модулів і типами параметрів конструкторів.

### 1.1 Архітектурний стиль і склад модулів

Проєкт побудовано за гексагональною архітектурою (Ports & Adapters):

`Controller → Facade → Service → Repository (порт) ← Adapter → MongoDB / Neo4j / Elasticsearch / Redis`

| Шар | Модуль | Вміст |
|---|---|---|
| Домен | [`domain/models.py`](../fashion/domain/models.py) | Сутності `Designer`, `Brand`, `Collection`, `Garment` |
| Прикладний | [`application/dto.py`](../fashion/application/dto.py) | 17 DTO для вводу та виводу |
| | [`application/ports_in.py`](../fashion/application/ports_in.py) | Вхідні порти: 6 інтерфейсів `*UseCase` |
| | [`application/facades.py`](../fashion/application/facades.py) | 6 фасадів, що реалізують `*UseCase` |
| | [`application/services.py`](../fashion/application/services.py) | 9 сервісів |
| | [`application/ports_out.py`](../fashion/application/ports_out.py) | Вихідні порти: `CrudRepository[T]` і 8 інтерфейсів сховищ |
| | [`application/mappers.py`](../fashion/application/mappers.py) | 4 мапери «сутність ↔ DTO» |
| Адаптери | [`adapters/inbound.py`](../fashion/adapters/inbound.py) | 5 REST-контролерів і `DataGenerator` |
| | [`adapters/outbound.py`](../fashion/adapters/outbound.py) | 8 реалізацій вихідних портів |
| Збирання | [`main.py`](../fashion/main.py) | `build_application()`: клієнти БД → адаптери → сервіси → фасади → контролери |

### 1.2 Схема модулів

```mermaid
flowchart TB
    main["main.py<br/>composition root<br/>build_application()"]

    subgraph ADP["fashion.adapters — адаптери"]
        inbound["inbound.py<br/>REST-контролери, DataGenerator"]
        outbound["outbound.py<br/>репозиторії MongoDB, Neo4j,<br/>Elasticsearch, Redis"]
    end

    subgraph APP["fashion.application — прикладний рівень"]
        ports_in["ports_in.py<br/>вхідні порти (UseCase)"]
        facades["facades.py<br/>фасади"]
        services["services.py<br/>сервіси"]
        ports_out["ports_out.py<br/>вихідні порти (Repository)"]
        mappers["mappers.py<br/>мапери"]
        dto["dto.py<br/>DTO"]
    end

    subgraph DOM["fashion.domain — домен"]
        models["models.py<br/>Designer, Brand, Collection, Garment"]
    end

    subgraph STORES["Зовнішні сховища"]
        mongo[("MongoDB")]
        neo[("Neo4j")]
        es[("Elasticsearch")]
        redis[("Redis")]
    end

    main -.->|збирає| inbound
    main -.->|збирає| facades
    main -.->|збирає| services
    main -.->|збирає| outbound

    inbound --> ports_in
    inbound --> dto
    facades -->|реалізує| ports_in
    facades --> services
    facades --> dto
    ports_in --> dto
    services --> ports_out
    services --> dto
    services -.->|планується| mappers
    mappers --> models
    mappers --> dto
    ports_out --> models
    ports_out --> dto
    outbound -->|реалізує| ports_out
    outbound --> models
    outbound --> dto

    outbound ==> mongo
    outbound ==> neo
    outbound ==> es
    outbound ==> redis
```

**Рис. 1.** Схема модулів і залежностей між ними (станом на 14.12.2026, коміт `a89086f`).
Суцільна стрілка означає, що модуль імпортує цільовий модуль. Підпис «реалізує» означає, що модуль містить реалізації інтерфейсів цільового модуля. Пунктир позначає залежність, яку передбачає архітектура, але якої ще немає в коді. Подвійна стрілка — звернення до зовнішнього сховища.

Усі залежності спрямовані до центру: `domain` не імпортує нічого з проєкту, `application` не імпортує `adapters`, а адаптери залежать лише від портів.

### 1.3 Доменна модель

```mermaid
classDiagram
    direction LR
    class Designer {
        +UUID id
        +str name
        +str biography
        +str style
    }
    class Brand {
        +UUID id
        +str name
        +UUID head_designer_id
        +str style_category
    }
    class Collection {
        +UUID id
        +str title
        +str season
        +int year
        +str concept_description
        +str press_release
        +str video_url
        +UUID brand_id
        +list~UUID~ designer_ids
    }
    class Garment {
        +UUID id
        +UUID collection_id
        +str type
        +str name
        +str material
    }

    Brand "0..*" --> "1" Designer : head_designer_id
    Collection "0..*" --> "1" Brand : brand_id
    Collection "0..*" --> "0..*" Designer : designer_ids
    Garment "0..*" --> "1" Collection : collection_id
```

**Рис. 2.** Доменна модель: сутності та зв'язки між ними (станом на 14.12.2026, коміт `a89086f`). Сутності посилаються одна на одну через UUID, а не через вкладені об'єкти.

Розміщення даних у сховищах (за описами портів і сервісів):

| Дані | MongoDB (джерело істини) | Neo4j (граф зв'язків) | Elasticsearch (пошук) | Redis (кеш) |
|---|---|---|---|---|
| Designer | документ | вузол, `(Дизайнер)-[:РОЗРОБИВ]->(Колекція)` | індекс: біографія | — |
| Brand | документ | вузол | — | — |
| Collection | документ | вузол, `(Колекція)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(Бренд)` | індекс: концепція, прес-реліз | — |
| Garment | документ | — | — | — |
| Результати пошуку | — | — | — | `SearchResultDto`, TTL 300 с |

### 1.4 Класи прикладного рівня: вхідна сторона

Умовні позначення на рис. 3–5 (UML):

- суцільна лінія зі стрілкою — асоціація: клас зберігає посилання, отримане через конструктор;
- пунктир із порожнім трикутником — реалізація інтерфейсу (порту);
- суцільна лінія з порожнім трикутником — успадкування;
- пунктир зі стрілкою — залежність: клас лише використовує тип;
- зафарбований / порожній ромб — композиція / агрегація DTO.

```mermaid
classDiagram
    direction TB

    class BrandController
    class DesignerController
    class CollectionController
    class SearchController
    class RecommendationController
    class DataGenerator {
        +float rate_per_second
        +run() None
    }

    class DesignerUseCase {
        <<interface>>
        +create_designer(dto) DesignerDto
        +get_designer(designer_id) DesignerDetailsDto
        +list_designers(page, size) list~DesignerDto~
        +update_designer(designer_id, dto) DesignerDto
        +delete_designer(designer_id) None
    }
    class BrandUseCase {
        <<interface>>
        +create_brand(dto) BrandDto
        +get_brand(brand_id) BrandDetailsDto
        +list_brands(page, size) list~BrandDto~
        +update_brand(brand_id, dto) BrandDto
        +delete_brand(brand_id) None
    }
    class CollectionUseCase {
        <<interface>>
        +create_collection(dto) CollectionDto
        +get_collection(collection_id) CollectionDetailsDto
        +filter_collections(f) list~CollectionDto~
        +update_collection(collection_id, dto) CollectionDto
        +delete_collection(collection_id) None
        +add_garment(dto) GarmentDto
        +delete_garment(garment_id) None
    }
    class SearchUseCase {
        <<interface>>
        +search(request) SearchResultDto
    }
    class RecommendationUseCase {
        <<interface>>
        +recommend_for_brand(brand_id) RecommendationDto
        +recommend_for_collection(collection_id) RecommendationDto
    }
    class GenerationUseCase {
        <<interface>>
        +save_designer(dto) DesignerDto
        +save_brand(dto) BrandDto
        +save_collection(dto) CollectionDto
        +save_garment(dto) GarmentDto
    }

    class DesignerFacade
    class BrandFacade
    class CollectionFacade
    class SearchFacade
    class RecommendationFacade
    class GenerationFacade

    class DesignerInformationService
    class BrandInformationService
    class CollectionInformationService
    class GarmentInformationService
    class CollaborationService
    class BrandRecommendationService
    class FullTextSearchService
    class SearchCacheService
    class DataGenerationService

    DesignerController --> DesignerUseCase
    BrandController --> BrandUseCase
    CollectionController --> CollectionUseCase
    SearchController --> SearchUseCase
    RecommendationController --> RecommendationUseCase
    DataGenerator --> GenerationUseCase

    DesignerUseCase <|.. DesignerFacade
    BrandUseCase <|.. BrandFacade
    CollectionUseCase <|.. CollectionFacade
    SearchUseCase <|.. SearchFacade
    RecommendationUseCase <|.. RecommendationFacade
    GenerationUseCase <|.. GenerationFacade

    DesignerFacade --> DesignerInformationService
    DesignerFacade --> CollaborationService
    BrandFacade --> BrandInformationService
    BrandFacade --> CollaborationService
    CollectionFacade --> CollectionInformationService
    CollectionFacade --> GarmentInformationService
    CollectionFacade --> BrandInformationService
    CollectionFacade --> DesignerInformationService
    SearchFacade --> FullTextSearchService
    SearchFacade --> SearchCacheService
    RecommendationFacade --> BrandRecommendationService
    RecommendationFacade --> CollectionInformationService
    GenerationFacade --> DataGenerationService
```

**Рис. 3.** Вхідні адаптери, вхідні порти, фасади та сервіси (станом на 14.12.2026, коміт `a89086f`). Контролери знають лише інтерфейси `*UseCase`; конкретні фасади підставляє `build_application()`.

### 1.5 Класи прикладного рівня: вихідна сторона

```mermaid
classDiagram
    direction TB

    class DesignerInformationService
    class BrandInformationService
    class CollectionInformationService
    class GarmentInformationService
    class CollaborationService
    class BrandRecommendationService
    class FullTextSearchService
    class SearchCacheService
    class DataGenerationService

    class CrudRepository~T~ {
        <<interface>>
        +create(entity) T
        +get_by_id(id) Optional~T~
        +get_all(page, size) list~T~
        +update(id, entity) T
        +delete(id) None
    }
    class DesignerRepository {
        <<interface>>
    }
    class BrandRepository {
        <<interface>>
        +find_by_style_category(style_category) list~Brand~
    }
    class CollectionRepository {
        <<interface>>
        +find_by_filter(f) list~Collection~
        +find_by_brand_id(brand_id) list~Collection~
    }
    class GarmentRepository {
        <<interface>>
        +find_by_collection_id(collection_id) list~Garment~
    }
    class RelationGraphRepository {
        <<interface>>
        +link_designer_to_collection(designer_id, collection_id) None
        +link_collection_to_brand(collection_id, brand_id) None
        +find_collaborations(designer_id) list~CollaborationDto~
        +delete_node(entity_id) None
    }
    class RecommendationGraphRepository {
        <<interface>>
        +find_similar_brand_ids(brand_id, limit) list~UUID~
    }
    class SearchIndexRepository {
        <<interface>>
        +search(request) SearchResultDto
        +index_collection(collection) None
        +index_designer(designer) None
        +delete_from_index(entity_type, entity_id) None
    }
    class CacheRepository {
        <<interface>>
        +get(key) object
        +put(key, value, ttl_seconds) None
        +invalidate(prefix) None
    }

    class MongoDesignerRepository
    class MongoBrandRepository
    class MongoCollectionRepository
    class MongoGarmentRepository
    class Neo4jRelationRepository
    class Neo4jRecommendationRepository
    class ElasticsearchSearchRepository
    class RedisCacheRepository

    class MongoDB {
        <<database>>
    }
    class Neo4j {
        <<database>>
    }
    class Elasticsearch {
        <<database>>
    }
    class Redis {
        <<database>>
    }

    DesignerInformationService --> DesignerRepository
    BrandInformationService --> BrandRepository
    CollectionInformationService --> CollectionRepository
    GarmentInformationService --> GarmentRepository
    CollaborationService --> DesignerRepository
    CollaborationService --> CollectionRepository
    CollaborationService --> RelationGraphRepository
    BrandRecommendationService --> RecommendationGraphRepository
    BrandRecommendationService --> BrandRepository
    BrandRecommendationService --> GarmentRepository
    FullTextSearchService --> SearchIndexRepository
    SearchCacheService --> CacheRepository
    DataGenerationService --> DesignerRepository
    DataGenerationService --> BrandRepository
    DataGenerationService --> CollectionRepository
    DataGenerationService --> GarmentRepository
    DataGenerationService --> SearchIndexRepository
    DataGenerationService --> RelationGraphRepository
    DataGenerationService --> CacheRepository

    CrudRepository <|-- DesignerRepository : T=Designer
    CrudRepository <|-- BrandRepository : T=Brand
    CrudRepository <|-- CollectionRepository : T=Collection
    CrudRepository <|-- GarmentRepository : T=Garment

    DesignerRepository <|.. MongoDesignerRepository
    BrandRepository <|.. MongoBrandRepository
    CollectionRepository <|.. MongoCollectionRepository
    GarmentRepository <|.. MongoGarmentRepository
    RelationGraphRepository <|.. Neo4jRelationRepository
    RecommendationGraphRepository <|.. Neo4jRecommendationRepository
    SearchIndexRepository <|.. ElasticsearchSearchRepository
    CacheRepository <|.. RedisCacheRepository

    MongoDesignerRepository --> MongoDB
    MongoBrandRepository --> MongoDB
    MongoCollectionRepository --> MongoDB
    MongoGarmentRepository --> MongoDB
    Neo4jRelationRepository --> Neo4j
    Neo4jRecommendationRepository --> Neo4j
    ElasticsearchSearchRepository --> Elasticsearch
    RedisCacheRepository --> Redis
```

**Рис. 4.** Сервіси, вихідні порти, адаптери та сховища (станом на 14.12.2026, коміт `a89086f`). Сервіси залежать лише від інтерфейсів портів. `DataGenerationService` — єдиний сервіс, що звертається до всіх чотирьох сховищ.

### 1.6 DTO і мапери

```mermaid
classDiagram
    direction LR

    class Designer {
        <<entity>>
    }
    class Brand {
        <<entity>>
    }
    class Collection {
        <<entity>>
    }
    class Garment {
        <<entity>>
    }

    class DesignerMapper {
        +to_dto(entity) DesignerDto
        +to_entity(dto) Designer
    }
    class BrandMapper {
        +to_dto(entity) BrandDto
        +to_entity(dto) Brand
    }
    class CollectionMapper {
        +to_dto(entity) CollectionDto
        +to_entity(dto) Collection
    }
    class GarmentMapper {
        +to_dto(entity) GarmentDto
        +to_entity(dto) Garment
    }

    class CollaborationDto {
        +UUID collection_id
        +str collection_title
        +int year
    }
    class SearchResultDto {
        +int total
    }
    class SearchHitDto {
        +str entity_type
        +UUID entity_id
        +str title
        +str highlight
        +float score
    }

    DesignerMapper ..> Designer
    DesignerMapper ..> DesignerDto
    BrandMapper ..> Brand
    BrandMapper ..> BrandDto
    CollectionMapper ..> Collection
    CollectionMapper ..> CollectionDto
    GarmentMapper ..> Garment
    GarmentMapper ..> GarmentDto

    DesignerDetailsDto "1" *-- "1" DesignerDto : designer
    DesignerDetailsDto "1" o-- "0..*" CollectionDto : collections
    DesignerDetailsDto "1" o-- "0..*" CollaborationDto : collaborations
    CollaborationDto "1" *-- "1" DesignerDto : partner_designer

    BrandDetailsDto "1" *-- "1" BrandDto : brand
    BrandDetailsDto "1" *-- "1" DesignerDto : head_designer
    BrandDetailsDto "1" o-- "0..*" CollaborationDto : collaborations

    CollectionDetailsDto "1" *-- "1" CollectionDto : collection
    CollectionDetailsDto "1" *-- "1" BrandDto : brand
    CollectionDetailsDto "1" o-- "0..*" DesignerDto : designers
    CollectionDetailsDto "1" o-- "0..*" GarmentDto : garments

    SearchResultDto "1" *-- "0..*" SearchHitDto : hits
    RecommendationDto "1" o-- "0..*" BrandDto : similar_brands
    RecommendationDto "1" o-- "0..*" GarmentDto : same_collection_garments
```

**Рис. 5.** Складені DTO відповідей і мапери «сутність ↔ DTO» (станом на 14.12.2026, коміт `a89086f`). `to_entity` приймає відповідний `*CreateDto`. Вхідні DTO (`*CreateDto`, `CollectionFilterDto`, `SearchRequestDto`) не мають зв'язків з іншими DTO, тому на схемі не показані.

### 1.7 Проєктні схеми взаємодії

Нижче — основні сценарії в тому вигляді, як їх передбачає поточний дизайн. Реалізації ще немає, тому ці схеми проєктні; фінальна схема буде в розділі 2. На схемах показано конкретні адаптери, хоча сервіси звертаються до них через інтерфейси портів.

```mermaid
sequenceDiagram
    autonumber
    actor U as Клієнт
    participant BC as BrandController
    participant BF as BrandFacade
    participant BIS as BrandInformationService
    participant CS as CollaborationService
    participant MB as MongoBrandRepository
    participant MD as MongoDesignerRepository
    participant N as Neo4jRelationRepository

    U->>BC: GET /api/brands/{id}
    BC->>BF: get_brand(brand_id)
    BF->>BIS: get_by_id(brand_id)
    BIS->>MB: get_by_id(brand_id)
    MB-->>BIS: Brand
    BIS-->>BF: BrandDto
    BF->>CS: get_head_designer(head_designer_id)
    CS->>MD: get_by_id(head_designer_id)
    MD-->>CS: Designer
    CS-->>BF: DesignerDto
    BF->>CS: get_collaborations(head_designer_id)
    CS->>N: find_collaborations(designer_id)
    N-->>CS: list[CollaborationDto]
    CS-->>BF: list[CollaborationDto]
    BF-->>BC: BrandDetailsDto
    BC-->>U: 200 OK, JSON
```

**Рис. 6.** Картка бренду: бренд → головний дизайнер → його колаборації (проєктна схема, 14.12.2026).

```mermaid
sequenceDiagram
    autonumber
    actor U as Клієнт
    participant SC as SearchController
    participant SF as SearchFacade
    participant SCS as SearchCacheService
    participant FTS as FullTextSearchService
    participant R as RedisCacheRepository
    participant E as ElasticsearchSearchRepository

    U->>SC: GET /api/search?q=...
    SC->>SF: search(SearchRequestDto)
    SF->>SCS: get_cached(request)
    SCS->>R: get(key)
    alt результат є в кеші
        R-->>SCS: SearchResultDto
        SCS-->>SF: SearchResultDto
    else кеш порожній
        R-->>SCS: None
        SCS-->>SF: None
        SF->>FTS: search(request)
        FTS->>E: search(request)
        E-->>FTS: SearchResultDto
        FTS-->>SF: SearchResultDto
        SF->>SCS: put_cached(request, result)
        SCS->>R: put(key, result, ttl_seconds=300)
    end
    SF-->>SC: SearchResultDto
    SC-->>U: 200 OK, JSON
```

**Рис. 7.** Повнотекстовий пошук із кешуванням (проєктна схема, 14.12.2026).

```mermaid
sequenceDiagram
    autonumber
    participant G as DataGenerator
    participant GF as GenerationFacade
    participant DGS as DataGenerationService
    participant M as MongoCollectionRepository
    participant E as ElasticsearchSearchRepository
    participant N as Neo4jRelationRepository
    participant R as RedisCacheRepository

    G->>GF: save_collection(CollectionCreateDto)
    GF->>DGS: save_collection(dto)
    Note over DGS: CollectionMapper.to_entity(dto)<br/>генерація UUID
    DGS->>M: create(collection)
    M-->>DGS: Collection
    DGS->>E: index_collection(collection)
    loop для кожного designer_id
        DGS->>N: link_designer_to_collection(designer_id, collection_id)
    end
    DGS->>N: link_collection_to_brand(collection_id, brand_id)
    DGS->>R: invalidate(prefix)
    DGS-->>GF: CollectionDto
    GF-->>G: CollectionDto
```

**Рис. 8.** Запис згенерованої колекції: спершу MongoDB, потім Elasticsearch і Neo4j, наприкінці скидання кешу (проєктна схема, 14.12.2026).

### 1.8 Результати огляду

#### Сильні сторони

- **Залежності спрямовані до центру.** Домен ні від чого не залежить, прикладний рівень не знає про адаптери (рис. 1). Це перевірено за імпортами.
- **Залежності через абстракції (DIP).** Контролери працюють лише з інтерфейсами `*UseCase`, сервіси — лише з інтерфейсами репозиторіїв. Тому будь-яке сховище можна замінити фейком у тестах.
- **Порти розділено за сховищем і відповідальністю.** Наприклад, `RelationGraphRepository` і `RecommendationGraphRepository` — окремі інтерфейси. Спільний CRUD винесено в узагальнений `CrudRepository[T]`.
- **Ролі сховищ визначено явно.** MongoDB — джерело істини; Elasticsearch, Neo4j і Redis — похідні сховища, які оновлюються після запису в MongoDB.
- **Одна точка збирання залежностей** — `main.build_application()`.

#### Виявлені проблеми та рекомендації

**Високий пріоритет**

1. **CRUD через API не оновлює Elasticsearch, Neo4j і Redis.** Індексацію, зв'язки в графі та скидання кешу передбачено лише в `DataGenerationService` ([services.py:87-99](../fashion/application/services.py#L87-L99)). CRUD-фасади працюють через `*InformationService`, яким доступна тільки MongoDB ([services.py:12-49](../fashion/application/services.py#L12-L49)). Як наслідок, колекцію, створену через API, не знайде пошук, і в графі вона не матиме зв'язків. Після видалення в Neo4j та Elasticsearch лишаться «осиротілі» записи, а кеш повертатиме застарілі результати.
   *Рекомендація:* винести синхронізацію в окремий сервіс, наприклад `ProjectionSyncService` з методами `on_saved(...)` і `on_deleted(...)`, що залежить від `SearchIndexRepository`, `RelationGraphRepository` і `CacheRepository`. Викликати його і з CRUD-фасадів, і з `DataGenerationService`.

2. **Немає способу отримати колекції дизайнера.** `CollaborationService.get_collections(designer_id)` ([services.py:59](../fashion/application/services.py#L59)) має шукати колекції за дизайнером, але `CollectionRepository` вміє шукати лише за фільтром і за брендом ([ports_out.py:38-42](../fashion/application/ports_out.py#L38-L42)).
   *Рекомендація:* додати в порт `find_by_designer_id(designer_id)` (у MongoDB — запит за масивом `designer_ids`). Інший варіант — брати id колекцій із графа (`:РОЗРОБИВ`) і завантажувати їх через `get_by_ids(ids)`.

3. **Фільтр колекцій за стилем не має даних.** У `CollectionFilterDto` є поле `style` ([dto.py:91](../fashion/application/dto.py#L91)), а в сутності `Collection` стилю немає ([models.py:22-32](../fashion/domain/models.py#L22-L32)): він зберігається в `Brand.style_category` і `Designer.style`. `CollectionInformationService` має доступ лише до `CollectionRepository` ([services.py:34](../fashion/application/services.py#L34)), тож не може перетворити стиль на перелік брендів.
   *Рекомендація:* у сервісі спершу знаходити бренди через `BrandRepository.find_by_style_category`, а в порт колекцій передавати список `brand_ids`. Інший варіант — денормалізувати `style_category` бренду в документ колекції.

**Середній пріоритет**

4. **Граф не містить даних, які має повертати `find_collaborations`.** Порт повертає `CollaborationDto` з повним `DesignerDto`, назвою і роком колекції ([ports_out.py:58](../fashion/application/ports_out.py#L58), [dto.py:22-27](../fashion/application/dto.py#L22-L27)). Проте через порт у Neo4j записуються лише ідентифікатори (методи `link_*`). Адаптеру графа довелося б звертатися до MongoDB, тобто до чужого сховища.
   *Рекомендація:* нехай порт повертає пари `(partner_designer_id, collection_id)`, а `CollaborationService` доповнює їх із MongoDB через репозиторії та мапери. Інший варіант — додати в порт методи `upsert_designer` і `upsert_collection`, що записують у граф потрібні властивості.

5. **Критерій схожості брендів не узгоджено з даними.** `BrandRecommendationService` шукає «схожі бренди за стилістикою» ([services.py:63-69](../fashion/application/services.py#L63-L69)) через запит до Neo4j ([ports_out.py:63-65](../fashion/application/ports_out.py#L63-L65)). Але `style_category` у граф ніхто не записує: вузол бренду з'являється лише через `link_collection_to_brand`.
   *Рекомендація:* зафіксувати критерій. Якщо схожість — за спільними дизайнерами, граф уже має потрібні зв'язки. Якщо за стилістикою — можна скористатися наявним `BrandRepository.find_by_style_category` або додати в граф метод `upsert_brand(brand)`.

6. **Мапери не підключено, і не визначено, де генерується UUID.** `services.py` не імпортує `mappers.py`, тож модуль мапери ізольований (пунктир на рис. 1). Крім того, `to_entity(*CreateDto)` має повертати сутність уже з `id`.
   *Рекомендація:* генерувати `uuid4()` у мапері або сервісі до першого запису, щоб той самий id потрапив у MongoDB, Neo4j і Elasticsearch.

7. **Сценарії запису дублюються.** `GenerationUseCase` ([ports_in.py:62-71](../fashion/application/ports_in.py#L62-L71)) повторює методи `create_*` трьох CRUD-портів, а `DataGenerationService` залежить від семи портів ([services.py:89-95](../fashion/application/services.py#L89-L95)).
   *Рекомендація:* після виправлення п. 1 `DataGenerator` може викликати ті самі CRUD-порти. Тоді `GenerationUseCase`, `GenerationFacade` і `DataGenerationService` можна прибрати або залишити лише для пакетного запису.

8. **Не визначено цілісність посилань під час видалення.** Невідомо, що стається з брендом, коли видаляють його головного дизайнера (`Brand.head_designer_id`), зі списками `designer_ids` у колекціях і з моделями одягу видаленої колекції. У портах немає методів для перевірки чи каскадного видалення.
   *Рекомендація:* обрати політику — заборона або каскад — і додати відповідні методи, наприклад `BrandRepository.find_by_head_designer_id` і `GarmentRepository.delete_by_collection_id`.

**Низький пріоритет**

9. **Імпорти через `*`.** `from fashion.application.dto import *` у [ports_in.py:4](../fashion/application/ports_in.py#L4), [services.py:3](../fashion/application/services.py#L3), [facades.py:3](../fashion/application/facades.py#L3) і [inbound.py:4](../fashion/adapters/inbound.py#L4) приховує справжні залежності (для схем їх довелося встановлювати вручну) і заважає лінтерам. Варто замінити на явні імпорти.
10. **Немає файлів `__init__.py`.** Пакети `fashion`, `domain`, `application` і `adapters` зараз працюють як namespace-пакети. Для pytest, mypy та автоматичної генерації діаграм (pyreverse) краще звичайні пакети.
11. **Надлишкові параметри в `CollectionController`** ([inbound.py:38-39](../fashion/adapters/inbound.py#L38-L39)). `add_garment` отримує `collection_id` двічі: у шляху запиту і в `GarmentCreateDto.collection_id`. `delete_garment` передає в порт лише `garment_id` ([ports_in.py:47](../fashion/application/ports_in.py#L47)), тож ніщо не перевіряє, що модель одягу належить саме цій колекції.
12. **`CollectionRepository.find_by_brand_id` не потрібен жодному сервісному методу**, а в картці бренду (`BrandDetailsDto`) немає колекцій бренду. Варто або додати колекції в картку, або прибрати метод.

#### Що ще не реалізовано

Це не вади архітектури, але без цього не буде фінальної схеми взаємодії:

- тіла всіх методів і `build_application()` порожні;
- контролери не прив'язані до вебфреймворку: маршрути вказано лише в коментарях;
- немає `requirements.txt` або `pyproject.toml` із драйверами MongoDB, Neo4j, Elasticsearch і Redis;
- немає тестів.

---

## 2. Контейнеризація — 14.12.2026

### 2.1 Рішення

Використовуємо **Docker** для образів і контейнерів та **Docker Compose** для опису й запуску всього середовища однією командою.

| Що | Рішення | Обґрунтування |
|---|---|---|
| СУБД: MongoDB, Neo4j, Elasticsearch, Redis | **Контейнеризуємо всі** | Чотири різні СУБД довго встановлювати вручну на комп'ютер кожного учасника, і версії розійдуться. Тег образу (`mongo:7` тощо) фіксує версію для всієї команди. Середовище піднімається командою `docker compose up` і видаляється без слідів у системі. Дані зберігаються в іменованих томах і переживають перезапуск. |
| Застосунок `fashion` | **Контейнеризуємо** (власний образ, [`Dockerfile`](../Dockerfile)) | Однакові Python 3.12 і залежності в усіх. Застосунок і СУБД запускаються разом, що зручно для демонстрації та захисту. Під час розробки код можна запускати й без контейнера: порти СУБД відкриті на `localhost`. |
| Логи застосунку | **Монтування каталогу з комп'ютера** (`./logs` → `/app/logs`) | Файл лежить на комп'ютері, тож лог не зникає після видалення контейнера. |
| Kubernetes, Docker Swarm | **Не використовуємо** | Система працює на одному комп'ютері, вимог до масштабування й відмовостійкості немає, тож оркестратор лише ускладнив би роботу. |
| Podman та інші середовища | **Не використовуємо** | Podman сумісний із Docker, але Docker Desktop уже встановлено, і Compose-файл переноситься між ОС без змін. |

Обмеження, які врахуємо під час додавання решти сховищ:

- Elasticsearch у контейнері потребує 1–2 ГБ пам'яті; розмір купи треба задати явно через `ES_JAVA_OPTS`.
- MongoDB зараз працює без автентифікації — це прийнятно лише для локальної розробки. Паролі (зокрема для Neo4j) передаватимемо через файл `.env`, який не потрапляє в git.

### 2.2 Схема розгортання

```mermaid
flowchart LR
    client["Клієнт API<br/>(планується)"]

    subgraph HOST["Комп'ютер розробника — Docker Desktop"]
        logs[["./logs/app.log<br/>каталог на комп'ютері"]]
        vmongo[("том mongo-data")]

        subgraph NET["мережа Compose dbis-coursework_default"]
            app["контейнер fashion-app<br/>образ fashion-app:dev<br/>python:3.12-slim + пакет fashion<br/>(контролери, сервіси, адаптери)"]
            mongo[("контейнер fashion-mongo<br/>mongo:7")]
            neo[("neo4j<br/>планується")]
            es[("elasticsearch<br/>планується")]
            redis[("redis<br/>планується")]
        end
    end

    client -.->|"HTTP localhost:8000"| app
    app -->|"mongodb://mongo:27017"| mongo
    app -.->|"bolt://neo4j:7687"| neo
    app -.->|"http://elasticsearch:9200"| es
    app -.->|"redis://redis:6379"| redis
    app -->|"запис /app/logs"| logs
    mongo --- vmongo

    classDef planned stroke-dasharray: 5 5
    class client,neo,es,redis planned
```

**Рис. 9.** Схема розгортання (станом на 14.12.2026). Суцільні лінії позначають уже налаштоване, пунктирні — заплановане.

Як це пов'язано з рис. 4: усі класи застосунку, зокрема адаптери, працюють в одному контейнері `fashion-app`. Кожне сховище з рис. 4 — окремий контейнер. Адаптери звертаються до сховищ за іменем сервісу в мережі Compose (`mongo`, `neo4j`, …), а адреси передаються через змінні оточення.

### 2.3 Власний образ і зв'язка двох контейнерів

| Файл | Призначення |
|---|---|
| [`Dockerfile`](../Dockerfile) | Образ `fashion-app:dev`: `python:3.12-slim`, залежності з `requirements.txt`, пакет `fashion`. Розмір — 191 МБ. |
| [`docker-compose.yml`](../docker-compose.yml) | Два контейнери: `fashion-mongo` (`mongo:7`, перевірка готовності через `ping`) і `fashion-app`. Застосунок стартує лише після того, як MongoDB готова. |
| [`requirements.txt`](../requirements.txt) | `pymongo` |
| [`fashion/docker_demo.py`](../fashion/docker_demo.py) | Зберігає дизайнера в MongoDB, читає його назад, порівнює й пише результат у stdout та у файл `/app/logs/app.log`. |
| [`fashion/adapters/outbound.py`](../fashion/adapters/outbound.py) | Реалізовано `MongoDesignerRepository` (усі CRUD-методи). Демо працює через справжній адаптер архітектури, а не через окремий скрипт. |
| [`.dockerignore`](../.dockerignore), [`.gitignore`](../.gitignore) | Не потрапляють в образ: git, документація, логи. Каталог `logs/` не комітиться. |

Запуск:

```
docker compose up --build    # збирає образ і запускає обидва контейнери
docker logs fashion-app      # вивід застосунку
docker compose down          # видаляє контейнери; логи в ./logs і дані в томі mongo-data лишаються
```

Результат першого запуску (`docker logs fashion-app`; той самий текст записано в `./logs/app.log`):

```
2026-12-14 21:40:11,714 INFO [f3e22759cfdb] fashion.docker_demo: Старт. MongoDB: mongodb://mongo:27017, база: fashion, лог-файл: /app/logs/app.log
2026-12-14 21:40:11,720 INFO [f3e22759cfdb] fashion.docker_demo: Підключено до MongoDB 7.0.50
2026-12-14 21:40:11,733 INFO [f3e22759cfdb] fashion.docker_demo: Збережено: Designer(id=UUID('4b24cc59-9160-4914-9832-6c53ba22cdcf'), name='Demo Designer 93637d', biography='Тестовий запис, створений з контейнера застосунку.', style='minimalism')
2026-12-14 21:40:11,734 INFO [f3e22759cfdb] fashion.docker_demo: Прочитано: Designer(id=UUID('4b24cc59-9160-4914-9832-6c53ba22cdcf'), name='Demo Designer 93637d', biography='Тестовий запис, створений з контейнера застосунку.', style='minimalism')
2026-12-14 21:40:11,735 INFO [f3e22759cfdb] fashion.docker_demo: Усього дизайнерів у базі: 1
2026-12-14 21:40:11,735 INFO [f3e22759cfdb] fashion.docker_demo: Перевірка пройдена: записаний і прочитаний документ збігаються
```

**Перевірка збереження логів.** Після `docker compose down` обидва контейнери видалено, а `./logs/app.log` лишився на комп'ютері. Після повторного запуску з новим контейнером (`9a11ca1ffefa`) у той самий файл дописалися нові рядки:

```
2026-12-14 21:40:28,684 INFO [9a11ca1ffefa] fashion.docker_demo: Підключено до MongoDB 7.0.50
2026-12-14 21:40:28,686 INFO [9a11ca1ffefa] fashion.docker_demo: Збережено: Designer(id=UUID('336382ba-3295-4fa3-afed-323fdcfebeb3'), name='Demo Designer fc3f3a', ...)
2026-12-14 21:40:28,688 INFO [9a11ca1ffefa] fashion.docker_demo: Усього дизайнерів у базі: 2
```

У квадратних дужках — id контейнера, тож у файлі видно, з якого запуску кожен рядок. Лічильник `2` показує, що дані MongoDB теж пережили видалення контейнера: вони зберігаються в томі `mongo-data`.

---

## 3. Аналіз потреб системи: RDBMS чи NoSQL — 14.12.2026

### 3.1 Що потрібно системі від сховища даних

| № | Потреба | Звідки випливає |
|---|---|---|
| П1 | Зберігати й редагувати дизайнерів, бренди, колекції та моделі одягу (CRUD), фільтрувати колекції за сезоном, роком і стилем | `*UseCase`, `CollectionFilterDto` |
| П2 | Зберігати великі тексти (концепція колекції, прес-реліз, біографія) і поля, набір яких відрізняється для різних типів одягу | `Collection`, `Designer`, `Garment` |
| П3 | Обходити зв'язки «дизайнер → колекція → бренд», знаходити колаборації (дизайнери, що працювали над спільними колекціями) | `CollaborationService`, `RelationGraphRepository` |
| П4 | Рекомендувати схожі бренди | `BrandRecommendationService` |
| П5 | Повнотекстовий пошук із ранжуванням за релевантністю та підсвічуванням збігів | `SearchHitDto.score`, `SearchHitDto.highlight` |
| П6 | Швидко відповідати на повторювані пошукові запити | `SearchCacheService` |
| П7 | Витримувати постійний потік записів від генератора даних | `DataGenerator(rate_per_second)` |
| П8 | Не втрачати дані й не допускати посилань на неіснуючі сутності | `Brand.head_designer_id`, `Collection.brand_id`, `designer_ids` |

### 3.2 Що з цього підходить для реляційної СУБД, а що — для NoSQL

| Потреба | Реляційна СУБД (напр. PostgreSQL) | NoSQL | Чим закриваємо |
|---|---|---|---|
| П1 CRUD і фільтри | Добре: таблиці, індекси, `WHERE` за кількома полями | Добре: документи MongoDB, складені індекси | **MongoDB** |
| П2 Тексти й змінний набір полів | Поля різних типів одягу — це або багато `NULL`-стовпців, або окремі таблиці, або `JSONB` | Документ зберігає колекцію разом із масивом `designer_ids`; поля можна додавати без міграцій | **MongoDB** |
| П3 Колаборації | Можливо через рекурсивні `WITH RECURSIVE` і таблицю зв'язку `collection_designer`, але кожен рівень обходу — ще одне з'єднання таблиць | Neo4j зберігає зв'язки напряму; запит колаборацій на Cypher — один шаблон шляху | **Neo4j** |
| П4 Схожі бренди | Підрахунок спільних дизайнерів — кілька з'єднань і групувань | Обхід графа «бренд ← колекція ← дизайнер → колекція → бренд» | **Neo4j** |
| П5 Повнотекстовий пошук | Є `tsvector`/`ts_rank`, але ранжування й підтримка мов слабші, нечіткий пошук — лише через розширення | Elasticsearch: аналізатори мов, BM25, нечіткий пошук, готове підсвічування | **Elasticsearch** |
| П6 Кеш | Не призначена для цього | Redis: дані в пам'яті, TTL для ключів | **Redis** |
| П7 Потік записів | Витримує, але масштабується переважно вертикально | MongoDB масштабується горизонтально (шардинг) | **MongoDB** |
| П8 Цілісність | **Сильна сторона:** зовнішні ключі, `ON DELETE`, ACID-транзакції | MongoDB не має зовнішніх ключів; транзакції на кілька документів — лише в наборі реплік | **MongoDB + перевірки в сервісах** (див. п. 1.8, проблема 8) |

### 3.3 Висновок

Обираємо **комбінацію NoSQL-сховищ** (polyglot persistence), кожне — для свого типу запитів:

- **MongoDB** — основне сховище і джерело істини. Документна модель відповідає сутностям системи: колекція з текстами й списком дизайнерів читається одним запитом без з'єднань.
- **Neo4j** — зв'язки, колаборації та рекомендації, тобто запити, які в SQL перетворюються на ланцюжки з'єднань.
- **Elasticsearch** — повнотекстовий пошук за концепціями, прес-релізами та біографіями.
- **Redis** — кеш результатів пошуку.

**Реляційну СУБД не використовуємо.** Чесно зазначимо, що базову частину (П1, П8) PostgreSQL закрив би не гірше, а цілісність посилань — навіть краще. Проте реляційна СУБД програє у трьох ключових функціях системи — графових запитах (П3, П4), пошуку (П5) і кешуванні (П6). Тож вона не зменшила б кількість сховищ, а лише замінила б MongoDB. Реляційна СУБД стала б доречною, якби в системі з'явилися дані, яким потрібні суворі транзакції: користувачі, замовлення, оплати. Зараз таких даних немає.

**Ціна такого вибору** і як ми її компенсуємо:

- Цілісність посилань не гарантує СУБД — її перевіряють сервіси перед записом і видаленням.
- Одні й ті самі дані лежать у чотирьох сховищах, тож їх треба синхронізувати, і між сховищами можливі тимчасові розбіжності. Як ми це вирішуємо — у розділі 4.

---

## 4. Теорема CAP: компроміси та надійність — 14.12.2026

### 4.1 Вихідні положення

Теорема CAP стверджує: якщо зв'язок між вузлами розподіленої БД розірвано (**P** — стійкість до розділення мережі), система мусить обрати одне з двох:

- **C** — узгодженість (цілісність): кожне читання бачить останній запис;
- **A** — доступність: кожен запит отримує відповідь.

Тому вибір насправді стоїть не «з трьох обрати два», а «C чи A на час розриву». Від **P** відмовитися можна лише одним способом — не розподіляти БД, тобто тримати її на одному вузлі. Тоді немає ні реплік, ні масштабування, а відмова вузла означає відмову системи.

У системі чотири сховища з різною роллю, тож компроміс обираємо **окремо для кожної частини**, а не для системи загалом. Зараз (п. 2) кожне сховище працює в одному контейнері. Аналіз нижче — для цільового розгортання з репліками.

### 4.2 Компроміси за частинами системи

| Частина системи | Сховище | Чим жертвуємо | Що отримуємо | Як компенсуємо |
|---|---|---|---|---|
| Дані про дизайнерів, бренди, колекції, одяг (запис через API) | MongoDB, набір реплік із 3 вузлів | **Доступністю запису (обираємо CP).** Під час розриву записує лише сторона з більшістю вузлів; поки обирається новий первинний вузол (до ~10–12 с), запис недоступний | Підтверджений запис не загубиться і не буде відкочений. Це джерело істини, з якого відновлюються всі інші сховища | `writeConcern: majority`, `readConcern: majority` для картки сутності; драйвер сам повторює запис після виборів (`retryWrites`) |
| Перегляд каталогу (списки, фільтри) | MongoDB, читання з вторинних вузлів | **Узгодженістю читання.** Список може відставати від останнього запису на долі секунди | Каталог доступний, навіть коли первинний вузол недоступний; навантаження розподіляється між репліками | `readPreference: secondaryPreferred` лише для списків; картку сутності після редагування читаємо з первинного вузла |
| Запис від генератора даних | MongoDB | **Частиною гарантій збереження** (необов'язково). Можна підтверджувати запис одним вузлом (`w: 1`) | Більша пропускна здатність потоку записів (П7) | Згенеровані дані можна створити знову; пакетний запис `insert_many` |
| Повнотекстовий пошук | Elasticsearch | **Узгодженістю (обираємо AP для системи загалом).** Індекс оновлюється після MongoDB і стає видимим для пошуку з затримкою (`refresh_interval` = 1 с) | Пошук працює швидко й залишається доступним за наявності реплік шардів | Індекс — похідні дані: його можна перебудувати з MongoDB; синхронізація через outbox (п. 4.3) |
| Колаборації та рекомендації | Neo4j (Community — лише один вузол) | **Розподіленістю та доступністю цієї функції.** Кластер Neo4j є лише в комерційній редакції; якщо вузол недоступний, рекомендацій немає | Простота; граф узгоджений із MongoDB з невеликою затримкою | Рекомендації — необов'язкова частина відповіді: адаптер повертає порожній список, решта картки працює. Граф можна перебудувати з MongoDB |
| Кеш пошуку | Redis | **Узгодженістю.** Кеш може повертати результат, застарілий на час до TTL (300 с) | Швидка відповідь на повторювані запити, менше навантаження на Elasticsearch | Скидання кешу після змін даних; якщо Redis недоступний — запит іде одразу в Elasticsearch. Кеш не зберігаємо на диск: він не містить даних, які не можна відновити |

**Узагальнення:** суворо узгодженою (CP) робимо лише MongoDB як джерело істини. Решта сховищ — похідні: вони жертвують узгодженістю заради доступності й швидкості (AP) і в найгіршому разі перебудовуються з MongoDB. Отже, втрата будь-якого похідного сховища не призводить до втрати даних, а лише тимчасово погіршує окрему функцію.

### 4.3 Узгодженість між сховищами

Між MongoDB, Elasticsearch, Neo4j і Redis немає спільної транзакції. Якщо записати дані в MongoDB, а оновлення Elasticsearch не вдасться, сховища розійдуться — і ніщо цього не виправить. Це та сама проблема 1 з п. 1.8, але з погляду надійності.

Щоб розбіжність була тимчасовою, а не постійною, використовуємо **шаблон outbox** (кінцева узгодженість):

```mermaid
flowchart LR
    api["Сервіс<br/>(CRUD або генератор)"]
    subgraph MONGO["MongoDB — одна транзакція"]
        data[("колекція даних<br/>designers, brands, ...")]
        outbox[("колекція outbox<br/>подія: тип, id, дія")]
    end
    worker["Обробник подій<br/>(ProjectionSyncService)"]
    es[("Elasticsearch")]
    neo[("Neo4j")]
    redis[("Redis")]

    api -->|"1. запис сутності"| data
    api -->|"1. запис події"| outbox
    worker -->|"2. читає необроблені події"| outbox
    worker -->|"3. upsert за UUID"| es
    worker -->|"3. upsert за UUID"| neo
    worker -->|"3. скидання кешу"| redis
    worker -->|"4. позначає подію виконаною"| outbox
```

**Рис. 10.** Синхронізація похідних сховищ через outbox (проєктна схема, 14.12.2026).

1. Сервіс в одній транзакції MongoDB записує сутність і подію про зміну. Або записується все, або нічого.
2. Обробник читає необроблені події й оновлює Elasticsearch, Neo4j і кеш.
3. Оновлення ідемпотентні (`upsert` за UUID сутності), тому повторна обробка тієї самої події безпечна. Після збою обробник просто повторює подію.
4. Подію позначено виконаною лише після успіху в усіх сховищах.

Транзакції MongoDB працюють лише в наборі реплік — це ще одна причина розгортати MongoDB саме так.

### 4.4 Як забезпечуємо надійність БД

| Захід | Сховище | Від чого захищає |
|---|---|---|
| Набір реплік із 3 вузлів, `writeConcern: majority`, журнал (увімкнено за замовчуванням) | MongoDB | Відмова вузла, втрата підтвердженого запису |
| Регулярні резервні копії (`mongodump`) за межами контейнера | MongoDB | Помилкове видалення, пошкодження даних |
| Дані в іменованих томах Docker (вже налаштовано для MongoDB, п. 2) | усі | Видалення або перезапуск контейнера |
| Outbox + ідемпотентні `upsert` + повторні спроби | Elasticsearch, Neo4j, Redis | Розбіжність сховищ після збою |
| Команда повної перебудови індексу й графа з MongoDB | Elasticsearch, Neo4j | Втрата або пошкодження похідного сховища |
| Репліки шардів (`number_of_replicas ≥ 1` за кількох вузлів) | Elasticsearch | Відмова вузла пошуку |
| Тайм-аути в адаптерах і запасна поведінка: без кешу, без рекомендацій | Redis, Neo4j | Недоступна допоміжна СУБД «кладе» весь запит |
| Перевірки готовності (`healthcheck`) і `restart: unless-stopped` у Compose | усі | Застосунок стартує раніше за СУБД; контейнер падає |
| Перевірка посилань у сервісах перед записом і видаленням | MongoDB | Посилання на неіснуючого дизайнера чи бренд (замість зовнішніх ключів SQL) |

---

## 5. Обрані СУБД — 15.12.2026

### 5.1 Рішення

| СУБД | Версія і образ Docker | Драйвер Python | Роль у системі | Що зберігає | Стан |
|---|---|---|---|---|---|
| **MongoDB** Community | 7.0, `mongo:7` | `pymongo` 4 | Основне сховище, джерело істини; найбільший обсяг даних | Колекції документів `designers`, `brands`, `collections`, `garments` | **Підключено** (розділ 6) |
| **Neo4j** Community | 5, `neo4j:5-community` | `neo4j` 5 | Граф зв'язків: колаборації, рекомендації | Вузли дизайнерів, колекцій, брендів; зв'язки `:РОЗРОБИВ`, `:ПРЕДСТАВЛЕНА_БРЕНДОМ` | **Підключено** (розділ 11) |
| **Elasticsearch** | 8, `docker.elastic.co/elasticsearch/elasticsearch:8.x` | `elasticsearch` 8 (основна версія клієнта має збігатися з версією сервера) | Повнотекстовий пошук | Індекси `collections` (концепція, прес-реліз) і `designers` (біографія) | **Підключено** (розділ 10, 8.17.0) |
| **Redis** | 7, `redis:7-alpine` | `redis` 5 | Кеш | Ключі `search:*` → результат пошуку, TTL 300 с (у реалізації — 60 с, п. 11.5) | **Підключено** (розділ 11) |

Конкретний патч-реліз Elasticsearch зафіксуємо, коли додаватимемо його в `docker-compose.yml`.

### 5.2 Чому не інші СУБД

| СУБД | Чому не обрано |
|---|---|
| MariaDB, PostgreSQL | Реляційна модель розглянута в розділі 3: вона не замінює граф, пошук і кеш, а лише замінила б MongoDB. |
| CockroachDB | Розподілена SQL-СУБД із сильною узгодженістю. Це та сама реляційна модель, а кластер на кількох вузлах нам не потрібен (розділ 4). |
| Cassandra | Розрахована на величезні потоки записів і запити за наперед відомим ключем: під кожен запит потрібна окрема таблиця. У нас тисячі документів і довільні фільтри (сезон, рік, стиль, бренд, дизайнер), а від основного сховища потрібна сильна узгодженість (розділ 4). |
| ArangoDB | Поєднує документи й граф і могла б замінити MongoDB + Neo4j. Але для Cypher і MongoDB є значно більше документації та навчальних матеріалів. |
| OpenSearch | Відгалуження Elasticsearch із майже тим самим API; обрали оригінал через документацію і клієнт. |
| Memcached | Лише «ключ → значення»: немає пошуку ключів за префіксом, потрібного для скидання кешу `search:*`. |

### 5.3 Схема проєкту з обраними СУБД

```mermaid
flowchart LR
    gen["DataGenerator<br/>генератор даних"]
    api["REST-контролери<br/>(планується)"]

    subgraph APP["fashion.application"]
        facades["фасади<br/>(*UseCase)"]
        services["сервіси"]
        ports["вихідні порти<br/>(*Repository)"]
    end

    subgraph ADP["fashion.adapters.outbound"]
        ma["Mongo*Repository<br/>pymongo 4"]
        na["Neo4j*Repository<br/>neo4j 5"]
        ea["ElasticsearchSearchRepository<br/>elasticsearch 8"]
        ra["RedisCacheRepository<br/>redis"]
    end

    mongo[("MongoDB 7.0<br/>designers, brands,<br/>collections, garments")]
    neo[("Neo4j 5 Community<br/>:РОЗРОБИВ,<br/>:ПРЕДСТАВЛЕНА_БРЕНДОМ")]
    es[("Elasticsearch 8<br/>індекси collections,<br/>designers")]
    redis[("Redis 7<br/>search:*, TTL 300 с")]

    gen --> facades
    api -.-> facades
    facades --> services
    services --> ports
    ma -->|реалізує| ports
    na -.->|реалізує| ports
    ea -.->|реалізує| ports
    ra -.->|реалізує| ports
    ma ==> mongo
    na -.-> neo
    ea -.-> es
    ra -.-> redis

    classDef planned stroke-dasharray: 5 5
    class api,na,ea,ra,neo,es,redis planned
```

**Рис. 11.** Схема проєкту з обраними СУБД і драйверами (станом на 15.12.2026). Суцільні лінії позначають уже працюючий шлях даних (генератор → MongoDB), пунктирні — заплановане.

---

## 6. MongoDB: дані та запити — 15.12.2026

MongoDB — основне сховище: у ньому зберігаються всі сутності, і з нього відновлюються інші сховища. Зв'язок із застосунком — через адаптери [`outbound.py`](../fashion/adapters/outbound.py), які реалізують вихідні порти. Ідентифікатор документа `_id` — UUID сутності; клієнт створюється з параметром `uuidRepresentation="standard"`.

### 6.1 Колекції, схема документів та індекси

Під час запуску застосунок викликає `init_mongo_schema()`. Ця функція створює колекції з валідатором `$jsonSchema` та індекси; повторний виклик безпечний. Документ, що не відповідає схемі, MongoDB відхиляє: під час перевірки вставка колекції з `season: "Winter"` і `year: 3000` завершилась помилкою `121 Document failed validation`.

| Колекція | Поля документа | Правила валідатора | Індекси |
|---|---|---|---|
| `designers` | `_id`, `name`, `biography`, `style` | усі поля обов'язкові; `_id` — UUID; `name`, `style` — непорожні рядки | `name` |
| `brands` | `_id`, `name`, `head_designer_id`, `style_category` | усі обов'язкові; `head_designer_id` — UUID | `style_category_name` (`style_category`, `name`), `head_designer_id`, `name` |
| `collections` | `_id`, `title`, `season`, `year`, `concept_description`, `press_release`, `video_url`, `brand_id`, `designer_ids` | усі обов'язкові; `season` ∈ {`SS`, `FW`, `Resort`, `Pre-Fall`}; `year` — ціле 1900–2100; `video_url` починається з `http(s)://`; `designer_ids` — масив UUID | `season_year_title`, `year_title`, `brand_year_title`, `designer_ids` (індекс за елементами масиву) |
| `garments` | `_id`, `collection_id`, `type`, `name`, `material` | усі обов'язкові; `collection_id` — UUID | `collection_name` (`collection_id`, `name`) |

Сезони: `SS` — весна-літо, `FW` — осінь-зима, `Resort` — круїзна, `Pre-Fall` — передосіння. Додаткові поля валідатор не забороняє: модель можна розширювати без міграцій (розділ 3).

Приклади документів із бази, створених генератором (вивід `mongosh`):

```js
// designers
{ _id: UUID('497830a6-2cf5-4dee-a07a-fce8e49b02ec'), name: 'Іван Савчук',
  biography: 'Іван Савчук. Стиль: класика. Освіта: Львівська національна академія мистецтв. Студія у Харкові. Ключова тема робіт — сад після дощу.',
  style: 'класика' }

// brands
{ _id: UUID('a1e85573-9287-49e3-94c5-5eead09f5b0a'), name: 'Maison Ora',
  head_designer_id: UUID('96d54389-4495-477f-974b-7c8a0c100800'), style_category: 'етно' }

// collections
{ _id: UUID('75859c71-c7a1-459d-9a72-afe52d74f0ec'), title: 'Вільний простір', season: 'Pre-Fall', year: 2026,
  concept_description: 'Колекція «Вільний простір» досліджує тему «індустріальна спадщина» через стиль «стрітвір». Основні матеріали — бавовна і перероблений поліестер, палітра — землиста.',
  press_release: 'Maison Ora представляє колекцію «Вільний простір» сезону Pre-Fall 2026. Над колекцією працювали дизайнери: 1.',
  video_url: 'https://video.example.com/collections/90045582c806',
  brand_id: UUID('a1e85573-9287-49e3-94c5-5eead09f5b0a'),
  designer_ids: [ UUID('497830a6-2cf5-4dee-a07a-fce8e49b02ec') ] }

// garments
{ _id: UUID('89d714b4-e237-470a-a8ec-1fd62f07ec3b'), collection_id: UUID('75859c71-c7a1-459d-9a72-afe52d74f0ec'),
  type: 'светр', name: 'Светр «Дана»', material: 'бавовна' }
```

### 6.2 Запити на запис

Спільна частина CRUD реалізована один раз у базовому класі `_MongoRepository`; чотири репозиторії лише задають колекцію, тип сутності та порядок сортування.

| Метод порту | Операція MongoDB | Хто викликає |
|---|---|---|
| `create(entity)` | `insert_one({_id: <UUID>, ...поля сутності})` | `*InformationService.create`, `DataGenerationService.save_*` |
| `update(id, entity)` | `replace_one({_id: id}, документ)`; якщо `matched_count == 0` — помилка `LookupError` | `*InformationService.update` |
| `delete(id)` | `delete_one({_id: id})` | `*InformationService.delete`, `CollectionFacade.delete_collection` |
| — | `create_collection(validator)` / `collMod`, `create_indexes` | `init_mongo_schema()` під час старту |

### 6.3 Запити на пошук

Для кожного запиту виконано `explain("executionStats")` на згенерованих даних. Усі запити використовують індекс (`IXSCAN`), і кількість переглянутих документів дорівнює кількості повернутих.

| Метод порту | Фільтр і сортування | Індекс | Результат перевірки |
|---|---|---|---|
| `get_by_id(id)` | `{_id: id}` | `_id` | 1 документ |
| `get_by_ids(ids)` | `{_id: {$in: ids}}`, сорт. за полем за замовчуванням | `_id` | дизайнери колекції |
| `get_all(page, size)` | `{}`, сорт. за `name` (колекції — `year` ↓, `title`), `skip(page*size)`, `limit(size)` | `name` / `year_title` | 5 дизайнерів |
| `BrandRepository.find_by_style_category(s)` | `{style_category: s}`, сорт. `name` | `style_category_name` | 4 з 4 переглянутих |
| `BrandRepository.find_by_head_designer_id(id)` | `{head_designer_id: id}` | `head_designer_id` | 1 з 1 |
| `CollectionRepository.find_by_filter(f, brand_ids)` | `{season, year, brand_id: {$in: brand_ids}}` — лише задані умови; сорт. `year` ↓, `title`; пагінація з `f` | `season_year_title` або `brand_year_title` | 6 з 6 (сезон + рік) |
| `CollectionRepository.find_by_brand_id(id)` | `{brand_id: id}` | `brand_year_title` | 3 з 3 |
| `CollectionRepository.find_by_designer_id(id)` | `{designer_ids: id}` — збіг з елементом масиву | `designer_ids` | 27 з 27 |
| `GarmentRepository.find_by_collection_id(id)` | `{collection_id: id}`, сорт. `name` | `collection_name` | 1 з 1 |

**Фільтр колекцій за стилем.** Стиль належить бренду, тому `CollectionInformationService.filter` спершу знаходить бренди стилю (`find_by_style_category`), а потім передає їхні id у `find_by_filter` як умову `brand_id: {$in: [...]}`. Так виправлено проблему 3 з п. 1.8.

**Картка колекції** (`CollectionFacade.get_collection`) складається з чотирьох запитів за індексами: колекція за `_id`, бренд за `_id`, дизайнери через `$in`, моделі одягу за `collection_id`.

### 6.4 Цілісність посилань

У MongoDB немає зовнішніх ключів, тому посилання перевіряють сервіси (проблема 8 з п. 1.8):

- бренд можна створити лише з наявним головним дизайнером; колекцію — з наявними брендом і дизайнерами; модель одягу — з наявною колекцією. Інакше — `NotFoundError`;
- не можна видалити дизайнера, який очолює бренд або є автором колекції, і бренд, у якого є колекції. Інакше — `IntegrityViolationError`;
- видалення колекції через `CollectionFacade` спершу видаляє її моделі одягу (каскад).

### 6.5 Генератор даних

`DataGenerator` ([inbound.py](../fashion/adapters/inbound.py)) створює правдоподібні дані українською: імена дизайнерів, біографії, назви брендів і колекцій, концепції, прес-релізи, моделі одягу з матеріалами. Порядок генерації враховує посилання: спершу по одному дизайнеру, бренду й колекції, далі тип сутності обирається випадково з вагами — дизайнер 10 %, бренд 5 %, колекція 25 %, модель одягу 60 %. Записи йдуть через `GenerationFacade` → `DataGenerationService` → репозиторії MongoDB. Коли буде реалізовано адаптери Elasticsearch, Neo4j і Redis, той самий сервіс почне оновлювати і їх: точки виклику вже є, а відповідні параметри поки дорівнюють `None`.

Разовий запуск (команди оновлено 15.12.2026: постійний генератор тепер керується з панелі в UI, див. п. 11.4):

```
docker compose run --rm tools python -m fashion.main generate --count 1000 --rate 50   # 1000 записів, 50 записів/с
docker compose run --rm tools python -m fashion.main queries                          # усі запити з п. 6.2–6.3
```

Лог генератора (`./logs/generate.log`; час у логах — UTC):

```
2026-12-14 22:10:37,858 INFO [cf546bd36869] fashion.generator: Генерація: 1000 записів, 50.0 записів/с
2026-12-14 22:10:39,943 INFO [cf546bd36869] fashion.generator: Згенеровано 100: {'designer': 10, 'brand': 4, 'collection': 26, 'garment': 60}
...
2026-12-14 22:10:58,879 INFO [cf546bd36869] fashion.generator: Генерацію завершено: 1000 записів за 21.0 с ({'designer': 84, 'brand': 51, 'collection': 254, 'garment': 611})
```

Після генерації в базі: 86 дизайнерів (84 від генератора + 2 з перевірки Docker у розділі 2), 51 бренд, 254 колекції, 611 моделей одягу.

### 6.6 Результат виконання запитів

Вивід команди `queries` (`./logs/queries.log`, скорочено):

```
fashion.main: designers.get_all(page=0, size=5): ['Demo Designer 93637d', 'Demo Designer fc3f3a', 'Іван Гончар', 'Іван Коваль', 'Іван Коваль']
fashion.main: brands.find_by_style_category('етно'): 4 брендів
fashion.main: brands.find_by_head_designer_id(96d54389-…): ['Maison Ora']
fashion.main: collections.find_by_filter(season=Pre-Fall, year=2026): 6 колекцій
fashion.main: CollectionInformationService.filter(style='етно') -> brand_id $in: 7 колекцій
fashion.main: collections.find_by_brand_id(a1e85573-…): 3 колекцій
fashion.main: collections.find_by_designer_id(497830a6-…): 27 колекцій
fashion.main: garments.find_by_collection_id(75859c71-…): ['Светр «Дана»']
fashion.main: CollectionFacade.get_collection: «Вільний простір» Pre-Fall 2026, бренд Maison Ora, дизайнери ['Іван Савчук'], моделей одягу 1
fashion.main: create: DesignerDto(id=UUID('4302a465-…'), name='Тимчасовий Дизайнер', biography='Запис для перевірки CRUD.', style='мінімалізм')
fashion.main: update: DesignerDto(id=UUID('4302a465-…'), name='Тимчасовий Дизайнер', biography='Біографію оновлено.', style='авангард')
fashion.main: delete: після видалення get_by_id -> None
fashion.main: Видалення головного дизайнера відхилено: Designer 96d54389-… є головним дизайнером бренду
fashion.main: Бренд із неіснуючим головним дизайнером відхилено: Designer 4302a465-… не знайдено
```

### 6.7 Зміни в архітектурі порівняно з розділом 1

- **Нові методи портів:** `CrudRepository.get_by_ids`, `BrandRepository.find_by_head_designer_id`, `CollectionRepository.find_by_designer_id`; `find_by_filter` отримав параметр `brand_ids`.
- **Сервіси CRUD отримали додаткові репозиторії** для перевірки посилань: наприклад, `BrandInformationService(brand, designer, collection)`. Тому зв'язки «сервіс → порт» на рис. 4 доповнилися.
- **Нові модулі:** [`errors.py`](../fashion/application/errors.py) (`NotFoundError`, `IntegrityViolationError`) і [`logging_setup.py`](../fashion/logging_setup.py). У домені з'явилася константа `SEASONS`.
- **Реалізовано:** мапери, `main.build_application()` для MongoDB, `CollectionFacade`, `GenerationFacade` і `DataGenerator`.
- **Стан проблем із п. 1.8:**
  - виправлено проблеми 2 (колекції дизайнера), 3 (фільтр за стилем), 6 (мапери й генерація UUID) і 8 (цілісність посилань);
  - проблему 9 виправлено в `services.py`;
  - проблема 1 (синхронізація похідних сховищ під час CRUD) лишається до підключення Elasticsearch, Neo4j і Redis.

---

## 7. Вебінтерфейс — 15.12.2026

### 7.1 Рішення

Вебінтерфейс і REST API віддає один процес: `python -m fashion.main serve`, сервіс `web` у `docker-compose.yml`, адреса http://localhost:8000.

- **Бекенд — FastAPI.** Маршрути в [web.py](../fashion/adapters/web.py) лише перетворюють HTTP-запит на виклик REST-контролера з [inbound.py](../fashion/adapters/inbound.py). Самі контролери від вебфреймворку не залежать. Помилки прикладного рівня перетворюються на HTTP-статуси: `NotFoundError` → 404, `IntegrityViolationError` → 409.
- **Фронтенд — односторінковий застосунок на чистому JavaScript** без збирання ([web_static/](../fashion/adapters/web_static/)). Внизу кожної сторінки показано, через які шари пройшов запит і скільки тривала відповідь.
- **Документація API** генерується автоматично: http://localhost:8000/docs. Там можна виконати й запити на запис (`POST`, `PUT`, `DELETE`).

| Сторінка | Запит | Контролер → фасад → сервіс → репозиторій |
|---|---|---|
| Колекції (фільтр за сезоном, роком, стилем; пагінація) | `GET /api/collections` | `CollectionController.filter` → `CollectionFacade` → `CollectionInformationService.filter` → `MongoCollectionRepository.find_by_filter` |
| Картка колекції: бренд, дизайнери, моделі одягу | `GET /api/collections/{id}` | `CollectionController.get` → `CollectionFacade.get_collection` → 4 сервіси → 4 Mongo-репозиторії |
| Дизайнери, картка дизайнера з колекціями | `GET /api/designers`, `/{id}` | `DesignerController` → `DesignerFacade` → `DesignerInformationService`, `CollaborationService` → `MongoDesignerRepository`, `MongoCollectionRepository` |
| Бренди, картка бренду з головним дизайнером і колекціями | `GET /api/brands`, `/{id}` | `BrandController` → `BrandFacade` → `BrandInformationService`, `CollaborationService`, `CollectionInformationService` |
| Пошук (розділ 10) | `GET /api/search` | `SearchController` → `SearchFacade` → `FullTextSearchService` → `ElasticsearchSearchRepository` |
| Шарди і map-reduce (розділ 9) | `GET /api/analytics/*` | `AnalyticsController` → `AnalyticsFacade` → `ShardMapReduceService` → `MongoShardQueryRepository` |

### 7.2 Шлях запиту

```mermaid
sequenceDiagram
    autonumber
    actor U as Користувач
    participant B as Браузер (app.js)
    participant W as FastAPI (web.py)
    participant C as CollectionController
    participant F as CollectionFacade
    participant S as InformationService x4
    participant P as Mongo*Repository
    participant M as mongos
    participant SH as шард із потрібними даними

    U->>B: відкриває картку колекції
    B->>W: GET /api/collections/{id}
    W->>C: get(collection_id)
    C->>F: get_collection(collection_id)
    F->>S: get_by_id, get_by_ids, get_by_collection
    S->>P: get_by_id, get_by_ids, find_by_collection_id
    P->>M: find за _id, за _id $in, за collection_id
    M->>SH: лише шард, що містить ключ (SINGLE_SHARD)
    SH-->>M: документи
    M-->>P: документи
    P-->>S: сутності Collection, Brand, Designer, Garment
    S-->>F: DTO (через мапери)
    F-->>C: CollectionDetailsDto
    C-->>W: CollectionDetailsDto
    W-->>B: 200, JSON
    B-->>U: картка колекції
```

**Рис. 12.** Повний шлях запиту картки колекції — від браузера до шарду MongoDB і назад (станом на 15.12.2026).

![Список колекцій із фільтром](img/ui-collections.png)

**Рис. 13.** Сторінка «Колекції» з фільтром «весна-літо 2024». Внизу показано шлях запиту через шари. Знімок оновлено 15.12.2026: нова палітра, назви сезонів українською (розділ 11).

![Картка колекції](img/ui-collection.png)

**Рис. 14.** Картка колекції: дані з чотирьох колекцій MongoDB, зібрані `CollectionFacade`.

### 7.3 Що змінилося в коді

- **Реалізовано:** контролери `Designer`, `Brand`, `Collection`, `Search` і новий `AnalyticsController`; фасади `DesignerFacade`, `BrandFacade`, `SearchFacade`. Параметр кешу у `SearchFacade` поки дорівнює `None`: Redis ще не підключено.
- **`BrandDetailsDto` отримав список колекцій бренду** — це проблема 12 з п. 1.8.
- **`CollectionController.add_garment` бере колекцію зі шляху запиту, а не з тіла.** Це частково закриває проблему 11.
- **`CollaborationService.get_collaborations` повертає порожній список,** доки Neo4j не підключено.

---

## 8. Партиціювання і шардинг — 15.12.2026

### 8.1 Що і як розбиваємо

Найбільше даних зберігає MongoDB (розділ 5), тож шардинг реалізовано для неї. Обсяги колекцій суттєво різняться: за вагами генератора 60 % записів — моделі одягу, 25 % — колекції, 10 % — дизайнери і 5 % — бренди.

Розглянуто три види партиціювання:

| Вид | Рішення |
|---|---|
| Функціональне (різні дані — в різні СУБД) | Уже є: документи — MongoDB, пошук — Elasticsearch, граф — Neo4j, кеш — Redis (розділи 3, 5) |
| Горизонтальне в MongoDB (шардинг) | **Реалізовано:** `collections` і `garments` розподілено між трьома шардами |
| За діапазоном року (range) | **Відхилено для основного ключа:** нові колекції мають поточний рік, тож увесь запис ішов би на один «гарячий» шард. Можливе пізніше як зональний шардинг — архів старих сезонів на окремому шарді |

### 8.2 Ключі шардування

| Колекція | Ключ | Чому | Запити на один шард (перевірено `explain` через mongos) | Запити до всіх шардів |
|---|---|---|---|---|
| `collections` | `{_id: "hashed"}` | Рівномірний розподіл; найчастіший запит — картка колекції за `_id` | `get_by_id` | `find_by_filter`, `find_by_brand_id`, `find_by_designer_id` |
| `garments` | `{collection_id: "hashed"}` | Усі моделі колекції лежать на одному шарді; картка колекції читає їх з одного шарду | `find_by_collection_id` | `get_by_id` (рідкісний запит) |
| `designers`, `brands` | не шардуються | Невеликі довідники; лежать на первинному шарді бази | усі запити | — |

Розглянуті альтернативи:

- `garments` за хешованим `_id` — тоді `find_by_collection_id`, основний запит до моделей одягу, опитував би всі шарди.
- `collections` за `brand_id` — картка бренду читалася б з одного шарду, зате картка колекції за `_id` опитувала б усі, а великі бренди давали б нерівномірні шарди.

Обмеження обраної схеми:

- Унікальність `_id` у `garments` MongoDB гарантує лише в межах шарду. Для UUID v4 збіг практично неможливий.
- Шардувати треба порожні колекції. Тоді MongoDB одразу розкладає діапазони хешів по всіх шардах. Для вже заповненої колекції балансувальник MongoDB 7 переносить дані лише за великої різниці обсягів між шардами (сотні МБ), тож невеликий набір лишився б на одному шарді. Тому `init_mongo_sharding()` ([outbound.py](../fashion/adapters/outbound.py)) шардує колекції під час першого запуску застосунку, ще до генератора.

### 8.3 Кластер у Docker

```mermaid
flowchart LR
    browser["Браузер<br/>localhost:8000"]
    subgraph NET["Docker Compose: мережа dbis-coursework_default"]
        web["fashion-web<br/>FastAPI + UI"]
        tools["generator, tools<br/>(профіль tools)"]
        mongos["fashion-mongos<br/>маршрутизатор mongos<br/>localhost:27017"]
        cfg[("fashion-cfg<br/>config-сервер, cfgrs")]
        s1[("fashion-shard1<br/>shard1rs")]
        s2[("fashion-shard2<br/>shard2rs")]
        s3[("fashion-shard3<br/>shard3rs")]
        es[("fashion-elasticsearch<br/>8.17, 3 шарди індексу")]
    end

    browser --> web
    web --> mongos
    tools --> mongos
    mongos --> cfg
    mongos --> s1 & s2 & s3
    web -.->|"map-reduce: напряму"| s1
    web -.-> s2
    web -.-> s3
    web --> es
    tools --> es
```

**Рис. 15.** Схема розгортання з шардованим кластером MongoDB (станом на 15.12.2026). Пунктир — прямі запити до шардів у map-фазі (розділ 9). Ця схема замінює рис. 9.

- **Ініціалізація.** Наборами реплік і шардами займаються одноразові контейнери `mongo-rs-init` і `mongo-cluster-init` (скрипти в [docker/mongo/](../docker/mongo/)). Застосунок стартує лише після них.
- **Склад кластера.** Кожен шард — набір реплік з одного вузла: шард MongoDB зобов'язаний бути набором реплік. У робочому розгортанні в кожному шарді було б по 3 вузли (розділ 4).
- **Підключення застосунку.** Застосунок підключається до `mongos` так само, як раніше до окремого `mongod`. Змінилася лише змінна `MONGO_URI`, код репозиторіїв той самий.

Розподіл після генерації 2000 записів (сторінка «Шарди і map-reduce», `GET /api/analytics/distribution`):

| Шард | designers | brands | collections | garments |
|---|---|---|---|---|
| shard1rs | 0 | 0 | 152 | 404 |
| shard2rs (первинний шард бази) | 208 | 92 | 177 | 389 |
| shard3rs | 0 | 0 | 150 | 428 |

### 8.4 Швидкість запису: один шард проти трьох

Методика ([benchmark.py](../fashion/benchmark.py), `docker compose run --rm tools python -m fashion.main benchmark --docs 200000`):

- **Документи** — такі самі, як у `garments`: 500 різних `collection_id`.
- **Три сценарії:**
  1. запис напряму в набір реплік одного шарду, в обхід `mongos` — «наче інших шардів немає»;
  2. через `mongos` у незашардовану колекцію — усі дані лягають на один шард;
  3. через `mongos` у колекцію, зашардовану за `{collection_id: "hashed"}` на 3 шарди.
- **Підготовка і повтори.** Перед кожним прогоном колекцію створюють заново. Кожен прогін повторено 3 рази, у таблиці — медіана.
- **Умови.** Підтвердження запису за замовчуванням (`w: majority`). Усі контейнери працюють на одному комп'ютері (Windows 11, Docker Desktop).

| Режим запису | 1 шард напряму | 1 шард через mongos | 3 шарди через mongos | 3 шарди проти 1 шарду (через mongos) |
|---|---|---|---|---|
| `insert_many` пакетами по 1000, 8 потоків, 200 000 док. | **167 840** док./с | 140 521 док./с | 161 420 док./с | **+14,9 %** |
| `insert_one`, 8 потоків, 20 000 док. | 2 025 док./с | 1 878 док./с | 1 751 док./с | −6,8 % |
| `insert_one`, 32 потоки, 20 000 док. | 2 612 док./с | 2 301 док./с | 2 414 док./с | +4,9 % |

У сценарії 3 документи розподілилися так: 64 612 / 70 180 / 65 208 (пакетний режим) і 6 910 / 6 238 / 6 852 (32 потоки).

**Аналіз:**

1. **Маршрутизатор має ціну.** Запис через `mongos` в один шард на 16 % повільніший, ніж напряму. Це додатковий мережевий перехід і розбір запиту.
2. **Пакетний запис виграє від шардів.** `mongos` розбиває кожен пакет із 1000 документів на три частини й надсилає їх шардам паралельно. Три процеси `mongod` записують одночасно, тому три шарди на 15 % швидші за один шард через `mongos` і майже компенсують витрати на маршрутизатор.
3. **Поодинокий запис від шардів майже не виграє.** Кожен `insert_one` — окремий обмін «запит — підтвердження» з очікуванням журналу (`w: majority`). Швидкість обмежує кількість одночасних запитів і затримка одного запиту, а не потужність `mongod`. Із 32 потоками шарди дають +5 %, із 8 — навіть −7 %: це межа похибки плюс зайвий перехід через `mongos`.
4. **Головна причина скромного виграшу — один комп'ютер.** Усі шарди ділять ті самі процесор, диск і віртуальну машину Docker Desktop, а клієнт — один процес Python. Шардинг пришвидшує запис тоді, коли кожен шард працює на окремому сервері зі своїм диском: пропускна здатність тоді зростає майже пропорційно кількості шардів.

**Висновок.** Для поточних обсягів (тисячі — сотні тисяч документів) вистачило б одного набору реплік. Шардинг потрібен тоді, коли дані чи потік записів перевищать можливості одного сервера. Архітектура до цього вже готова: репозиторії працюють однаково з окремим `mongod` і з `mongos`.

---

## 9. Map-reduce по шардах — 15.12.2026

### 9.1 Рішення

Запит: **«кількість моделей одягу за матеріалом і найпоширеніший тип для кожного матеріалу»**. Він обробляє всю найбільшу колекцію (`garments`), розподілену між трьома шардами.

Розглянуті варіанти:

- **Команда `mapReduce` MongoDB** — застаріла з версії 5.0.
- **Apache Spark** — потребує окремого JVM-кластера, що надмірно для таких обсягів.
- **Обрано: власний map-reduce у застосунку** з прямими підключеннями до кожного шарду. Так видно кожну фазу окремо, а результат звіряється з агрегацією через `mongos`. Внутрішньо `mongos` робить те саме: частковий `$group` на шардах і злиття результатів.

```mermaid
flowchart LR
    ui["UI: «Шарди і map-reduce»"] --> ctrl["AnalyticsController"] --> fac["AnalyticsFacade"] --> svc["ShardMapReduceService"]
    svc -->|"map_garment_materials()"| repo["MongoShardQueryRepository"]
    repo -->|"потік 1: $group"| s1[("shard1rs")]
    repo -->|"потік 2: $group"| s2[("shard2rs")]
    repo -->|"потік 3: $group"| s3[("shard3rs")]
    s1 -->|"часткові лічильники"| red["reduce у сервісі:<br/>сума за матеріалом,<br/>найчастіший тип"]
    s2 --> red
    s3 --> red
    red --> dto["MapReduceResultDto"] --> view["таблиця і діаграма внеску шардів"]
    svc -.->|"перевірка: той самий підсумок через mongos"| mongos[("mongos")]
```

**Рис. 16.** Map-reduce по шардах (станом на 15.12.2026).

- **Map + combine** (`MongoShardQueryRepository`, [outbound.py](../fashion/adapters/outbound.py)). Адаптер отримує список шардів командою `listShards`. Далі він паралельно, у трьох потоках, виконує на кожному шарді `$group` за парою (матеріал, тип). Так кожен шард повертає вже згруповані лічильники, а не всі документи.
- **Reduce** (`ShardMapReduceService`, [services.py](../fashion/application/services.py)) сумує лічильники всіх шардів за матеріалом, рахує внесок кожного шарду та знаходить найпоширеніший тип.
- **Перевірка.** Підсумок порівнюється з агрегацією `$group` через `mongos`.
- **Нові класи за архітектурою:** вхідний порт `AnalyticsUseCase`, вихідний порт `ShardQueryRepository`, DTO `MapReduceResultDto`, `ShardMapResultDto`, `MaterialStatDto`, `ShardDistributionDto`.

### 9.2 Результат

![Сторінка «Шарди і map-reduce»](img/ui-analytics.png)

**Рис. 17.** Інтерфейс результатів: підсумки, map-результат кожного шарду, reduce за матеріалами з внеском шардів і розподіл документів (станом на 15.12.2026).

| Шард | Документів | Груп (матеріал × тип) | Час map, мс |
|---|---|---|---|
| shard1rs | 404 | 117 | 2,1 |
| shard2rs | 389 | 116 | 2,2 |
| shard3rs | 428 | 113 | 2,1 |

- **Обсяг.** Оброблено 1221 документ. Map на трьох шардах паралельно — 3,4 мс; перший виклик — 22 мс, бо застосунок щойно під'єднується до шардів. Reduce — 0,14 мс, та сама агрегація через `mongos` — 2,1 мс.
- **Перевірка.** Підсумки map-reduce і `mongos` **збігаються**.
- **Перші рядки результату:** шовк — 141, бавовна — 134, денім — 132.
- **Обмеження.** Пряме читання з шарду може побачити «осиротілі» документи, якщо саме переноситься діапазон між шардами (`mongos` їх відфільтровує). Тому перевірка з `mongos` показується в UI.

---

## 10. Третя технологія: Elasticsearch — 15.12.2026

### 10.1 Що зроблено

Підключено **Elasticsearch 8.17.0** (`docker.elastic.co/elasticsearch/elasticsearch:8.17.0`, клієнт `elasticsearch` 8). Статус Elasticsearch у табл. 5.1 тепер «Підключено».

- **Індекси.** `collections` (назва, концепція, прес-реліз, сезон, рік, бренд) і `designers` (ім'я, біографія, стиль). У кожному індексі 3 первинні шарди — це партиціювання на боці Elasticsearch. Реплік 0, бо вузол один.
- **Синхронізація з MongoDB.** `DataGenerationService` і CRUD-сервіси дизайнерів і колекцій оновлюють індекс після запису в MongoDB, а після видалення видаляють документ з індексу. Цим проблему 1 з п. 1.8 закрито для Elasticsearch; для Neo4j і Redis вона лишається до їх підключення. Команда `python -m fashion.main reindex` перебудовує індекс з MongoDB (розділ 4).
- **Запит.** `multi_match` за полями з вагами: `title^3`, `name^3`, `style^2`, `concept_description`, `press_release`, `biography`. Параметр `fuzziness: AUTO` допускає помилки й інші закінчення слів. Збіги підсвічуються тегом `<mark>`. Текст екранує сам Elasticsearch (`encoder: html`), тому вставка в сторінку безпечна.
- **UI.** Нова сторінка «Пошук»: поле запиту, вибір типів (колекції, дизайнери), результати з релевантністю, підсвічуванням і посиланнями на картки.

### 10.2 Результат

![Сторінка «Пошук»](img/ui-search.png)

**Рис. 18.** Повнотекстовий пошук за запитом «вишивки народної»: підсвічено форми «народна вишивка» (знімок оновлено 15.12.2026 — після оптимізації підсвічування і підключення кешу Redis, п. 11.5).

Обмеження: Elasticsearch не має вбудованого аналізатора української морфології. Різні форми слова зараз знаходить нечіткий пошук. Точніший результат дав би плагін `analysis-ukrainian`.

### 10.3 Запуск

```
docker compose up -d                                              # усі сервіси, веб: http://localhost:8000
docker compose run --rm tools python -m fashion.main generate --count 2000 --rate 0   # 2000 записів
docker compose run --rm tools python -m fashion.main benchmark    # порівняння швидкості запису (розділ 8.4)
```

---

## 11. Звірка з методичними вказівками та доопрацювання — 15.12.2026

Проєкт звірено з методичними вказівками до курсової роботи (файл «Курсова робота з Баз даних та інформаційних систем.pdf») і з **варіантом 11 «Модні бренди та Дизайнери»**. У цьому розділі — що не збігалося, що виправлено й додано, і що ще лишається.

### 11.1 Варіант 11: вимоги теми і де вони реалізовані

| Вимога варіанту | Реалізація | Стан |
|---|---|---|
| Сутності: бренди, модельєри (дизайнери), колекції, моделі одягу | `Brand`, `Designer`, `Collection`, `Garment` ([models.py](../fashion/domain/models.py)); колекції MongoDB `brands`, `designers`, `collections`, `garments` | є (розділ 6) |
| Зв'язки (Дизайнер)-[:РОЗРОБИВ]->(Колекція), (Колекція)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(Бренд) | Граф Neo4j; додатково (Дизайнер)-[:ГОЛОВНИЙ_ДИЗАЙНЕР]->(Бренд) | **додано** (п. 11.4) |
| Повнотекстовий пошук: концепції колекцій, прес-релізи показів, біографії дизайнерів | Elasticsearch, індекси `collections` і `designers` | є (розділ 10); пришвидшено (п. 11.5) |
| UI: фільтр за сезоном (весна-літо), роком, стилем | Сторінка «Колекції»; сезони тепер показано українською: весна-літо, осінь-зима, круїзна, передосіння (у БД — коди `SS`, `FW`, `Resort`, `Pre-Fall`) | **виправлено** |
| Бренд → головний дизайнер → його попередні колаборації | Картка бренду: головний дизайнер (MongoDB) і таблиця колаборацій (обхід графа Neo4j) | **додано** (раніше — заглушка «Neo4j ще не підключений») |
| Посилання на відео показу | Картка колекції і картка моделі одягу: «▶ дивитися показ» | є |
| Рекомендації: схожі бренди за стилістикою або речі з тієї ж колекції | `GET /api/brands/{id}/recommendations`, нова картка моделі одягу `GET /api/garments/{id}` (речі з тієї ж колекції + схожі бренди) | **додано** |

### 11.2 Вимоги методичних вказівок: стан після доопрацювання

| Вимога (розділ методички) | Було | Стало |
|---|---|---|
| Гексагональна архітектура + CQRS «або схожий принцип» (1) | гексагональна, CQRS не виділено | Команди пишуть лише в MongoDB; `ReadModelProjector` оновлює моделі читання — індекс Elasticsearch і граф Neo4j — та скидає кеш Redis. Запити на пошук, колаборації та рекомендації читають саме моделі читання. Це розділення запису й читання в дусі CQRS (п. 11.3) |
| Генератор: швидкість від 10 до 500, краще до 5000 записів/с; даних — на 30 хв найвищого навантаження (1.1) | одиночні `insert_one`, ≈50–180 записів/с, кількість задавалась наперед | пакетний запис, від 10 до **5000/с** (виміряно ≈4800–5000 док./с через MongoDB + Elasticsearch + Neo4j); генерація безкінечна, словники дають ≈9800 назв колекцій (п. 11.4) |
| Поліглотне сховище, шардинг ≥ 3 нод (2.1) | MongoDB 3 шарди + Elasticsearch | + Neo4j і Redis — **4 різні СУБД** (бонус «більше ніж 3 БД») |
| Кеш Redis з нормалізацією запиту: регістр, порядок слів, відмінки (2.3; критерій 1.2) | не було | **додано** (п. 11.5) |
| UI: слайдер швидкості запису, слайдер фонового читання, статистика раз на секунду, статистика збору (переглянуто / збережено в БД), останні пошуки зі статусом «Знайдено»/«Пусто» (3) | не було | **додано**: сторінка «Панель керування» (п. 11.6) |
| Логування з конфігураційного файлу, рівні ERROR / WARNING / INFO / DEBUG (4) | рівень INFO у коді | **додано**: `fashion/config/logging.json` і `logging.debug.json` (п. 11.7) |
| Автоматизовані тести на запис (серіалізація, ключ шардування, потрібний шард, без втрат) і на пошук (позитивний і негативний) (5) | не було | **додано**: 16 тестів pytest (п. 11.8) |
| Затримка < 100 мс під навантаженням ≥ 10 RPS (критерій 2) | не вимірювалось; пошук ≈170–500 мс | p95 ≈ 32–36 мс при 10, 20 і 50 RPS під час запису 1000 док./с (п. 11.9) |
| Відключення шарду під час роботи і його повернення без втрати даних (звіт, п. 6.ii) | не перевірялось | перевірено: 0 втрачених записів (п. 11.10) |
| Реплікація основної БД (бонус) | шард = набір реплік з 1 вузла | **ще не зроблено** — наступний етап |
| Реактивний бекенд (asyncio), брокер повідомлень (бонус) | — | не зроблено; синхронний FastAPI витримує вимоги з запасом (п. 11.9) |
| Розділи звіту: вузькі місця і діаграма пропускної здатності, аналіз ризиків, відхилені рішення, висновки (звіт, пп. 6–9) | частково (розділи 3, 4, 8) | виміри для них зібрано в пп. 11.4, 11.9, 11.10; окремі розділи — наступний етап |

### 11.3 Архітектура після доопрацювання

```mermaid
flowchart LR
    ui["Браузер<br/>SPA: панель керування,<br/>колекції, бренди, пошук, шарди"]
    subgraph BACK["Бекенд (FastAPI, fashion-web)"]
        ctl["REST-контролери"]
        fac["фасади (*UseCase)"]
        svc["сервіси"]
        proj["ReadModelProjector<br/>(CQRS-проєкції)"]
        smp["MonitoringService<br/>+ фоновий потік вимірів"]
    end
    gen["fashion-generator<br/>DataGenerator, 0…5000/с"]
    rd["fashion-reader<br/>ShadowReader, 0…2000/с"]
    redis[("Redis 7<br/>кеш search:*,<br/>control:*:rate, stats:*")]
    mongo[("MongoDB 7<br/>mongos → 3 шарди<br/>джерело істини")]
    es[("Elasticsearch 8.17<br/>пошук")]
    neo[("Neo4j 5<br/>граф зв'язків")]

    ui -->|"HTTP /api"| ctl --> fac --> svc
    svc -->|"1. кеш пошуку"| redis
    svc -->|"2. при промаху"| es
    svc -->|"картки, фільтри"| mongo
    svc -->|"колаборації,<br/>рекомендації"| neo
    svc -->|"команди (запис)"| mongo
    svc --> proj
    proj -->|"індексація"| es
    proj -->|"MERGE вузлів і ребер"| neo
    proj -.->|"скидання кешу"| redis
    smp -->|"кількість документів<br/>раз на секунду"| mongo
    smp --> redis
    gen -->|"цільова швидкість,<br/>лічильники"| redis
    gen -->|"пакети: insert_many"| mongo
    gen --> es & neo
    rd -->|"цільова швидкість,<br/>лічильники, затримки"| redis
    rd -->|"картки колекцій і брендів"| mongo & neo
```

**Рис. 19.** Архітектура «UI → бекенд → кеш → БД» після доопрацювання (станом на 15.12.2026). Генератор і фоновий читач — окремі контейнери з тим самим образом; швидкість їм задає UI через Redis.

Нові класи:

- **Вихідні порти й адаптери:** `StorageStatsRepository` (`MongoStorageStatsRepository`), `SearchLogRepository` (`RedisSearchLogRepository`), `WorkerControlRepository` (`RedisWorkerControlRepository`), реалізовані `Neo4jRelationRepository`, `Neo4jRecommendationRepository`, `RedisCacheRepository`; у `CrudRepository` з'явився `create_many`, у `CollectionRepository` — `sample_ids`.
- **Вхідні порти:** `MonitoringUseCase` (UI) і `WorkerUseCase` (генератор, читач); їх реалізує `MonitoringFacade`. `GenerationUseCase` тепер має один метод `save_batch`.
- **Сервіси:** `ReadModelProjector`, `SearchCacheService`, `SearchStatisticsService`, `MonitoringService`, реалізований `BrandRecommendationService`.
- **Вхідні адаптери:** `ShadowReader`, `MonitorController`, `RecommendationController`; `DataGenerator` переписано на пакети з керованою швидкістю.
- **Помилки:** `DependencyUnavailableError` — недоступні Neo4j чи Redis не ламають картку: колаборації й рекомендації повертаються порожніми, а збої сховищ у HTTP перетворюються на 503 замість 500.

### 11.4 Neo4j і генератор

**Граф.** Вузли `Designer {id, name, style}`, `Brand {id, name, style_category}`, `Collection {id, title, season, year}`. Ребра `(:Designer)-[:РОЗРОБИВ]->(:Collection)`, `(:Collection)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(:Brand)`, `(:Designer)-[:ГОЛОВНИЙ_ДИЗАЙНЕР]->(:Brand)`. Обмеження унікальності на `id` трьох міток, індекс на `Brand.style_category`. Запис — пакетний `UNWIND … MERGE`, тому повтор пакета нічого не дублює. Повні картки (біографії, концепції) лишаються в MongoDB.

| Запит | Cypher (скорочено) |
|---|---|
| Колаборації дизайнера | `MATCH (d:Designer {id})-[:РОЗРОБИВ]->(c)<-[:РОЗРОБИВ]-(p) WHERE p <> d RETURN p, c ORDER BY c.year DESC` |
| Схожі бренди | `MATCH (b {id})<-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]-()<-[:РОЗРОБИВ]-(d)-[:РОЗРОБИВ]->()-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(o)` — спершу бренди того ж стилю, далі за кількістю спільних дизайнерів; якщо мало, доповнюються брендами того ж `style_category` |

![Картка бренду](img/ui-brand.png)

**Рис. 20.** Картка бренду: головний дизайнер, його попередні колаборації з графа Neo4j, колекції бренду (станом на 15.12.2026).

![Картка моделі одягу](img/ui-garment.png)

**Рис. 21.** Картка моделі одягу з рекомендаціями: речі з тієї ж колекції (MongoDB, один шард завдяки ключу `collection_id`) і схожі бренди (Neo4j).

**Генератор** ([inbound.py](../fashion/adapters/inbound.py)):

- **Пакети.** Кожні 0,1 с генератор створює стільки записів, скільки «належить» за цільовою швидкістю, і записує їх одним пакетом: `insert_many(ordered=False)` у MongoDB (у порядку дизайнери → бренди → колекції → моделі одягу), bulk-індексація в Elasticsearch, `UNWIND` у Neo4j.
- **Швидкість.** Генератор щопівсекунди читає її з Redis (`control:generator:rate`), тож UI змінює її без перезапуску. Якщо БД не встигає більше ніж на секунду, генератор не наздоганяє сплеском.
- **Пам'ять.** Посилання беруться з кільцевих буферів останніх 20 000 id кожного типу, тож пам'ять не росте за години роботи.
- **Тексти за темою.** Біографії (освіта, студія, техніка, покази, відзнаки), концепції (тема, стиль, матеріали, палітра, силует, техніка), прес-релізи з українською назвою сезону («сезону весна-літо 2024 на Ukrainian Fashion Week»). Словник назв колекцій розширено до 24 × 24 × 16 варіантів: раніше 144 назви повторювалися на першій сторінці списку.
- **Без втрат.** Пакет, який не вдалося записати, повторюється з наростаючою паузою (0,5 → 10 с) до успіху. Id призначає генератор, дублікати `_id` при повторі ігноруються.

Виміряна швидкість (усе на одному комп'ютері, швидкість — з лічильника документів MongoDB):

| Цільова швидкість | Фактично, док./с | Навантаження CPU |
|---|---|---|
| 500 записів/с | 495–501 | — |
| 1000 записів/с | 980–1024 | — |
| 5000 записів/с | 4770–5074 | генератор 42 %, Neo4j 68 %, mongos 32 %, Elasticsearch 10 % |

За годину на 5000/с це ≈18 млн документів, тобто вимогу «даних на 30 хвилин» генератор виконує з запасом.

### 11.5 Redis: кеш пошуку з нормалізацією

Порядок у `SearchFacade`: Redis → при промаху Elasticsearch → запис у кеш на 60 с → запис у статистику пошуку.

Нормалізація (`normalize_query` у [services.py](../fashion/application/services.py)):

1. нижній регістр, без розділових знаків, апострофи зведено до одного вигляду;
2. легкий стемінг: відкидається відмінкове закінчення українського слова, основа — щонайменше 3 літери. «вишивка», «вишивки», «вишивкою», «вишивку» → «вишивк»;
3. повтори прибрано, слова відсортовано.

Ключ кешу: `search:<типи>:<сторінка>:<розмір>:<основи>`. Приклади з логу:

```
Пошук «народна вишивка» [search:collection,designer:0:20:вишивк народн]: Знайдено (15075), 173.4 мс, кеш: ні
Пошук «вишивки народної» [search:collection,designer:0:20:вишивк народн]: Знайдено (15075), 0.4 мс, кеш: так
Пошук «морське узбережжя» [search:collection,designer:0:20:морськ узбережж]: Знайдено (10064), 354.8 мс, кеш: ні
Пошук «Узбережжя морське» [search:collection,designer:0:20:морськ узбережж]: Знайдено (10064), 0.3 мс, кеш: так
```

Рішення щодо узгодженості:

- **Генератор кеш не скидає.** Інакше при тисячах записів за секунду кеш не влучав би ніколи. Результат застаріває щонайбільше на TTL = 60 с — узгодженість «з часом», як і передбачено для кешу в розділі 4.
- **Ручні зміни через API** скидають ключі `search:*` одразу.
- **Витіснення.** Redis запущено з `maxmemory 256mb` і політикою `volatile-lru`: витісняються лише ключі з TTL (кеш), а не налаштування швидкості.

**Пришвидшення пошуку без кешу.** Вимір показав, що 90 % часу запиту займало підсвічування: для нечіткого запиту Elasticsearch розгортав fuzzy-терміни заново для кожного документа (p50 168 мс, p95 315–517 мс). Тепер для підсвічування використовується окремий `highlight_query` — точні слова плюс префікси основ (`вишивк*`). Він підсвічує ті самі форми слова, а нечіткий пошук лишився для відбору документів (`prefix_length: 1`, `max_expansions: 20`).

| Пошук в Elasticsearch (≈72 тис. колекцій, ≈29 тис. дизайнерів) | p50, мс | p95, мс |
|---|---|---|
| До: нечітке підсвічування | 134–168 | 315–517 |
| Після: `highlight_query` з основами | 41 | 58 |
| Повтор із кешу Redis | 0,3 | 0,4 |

### 11.6 Панель керування

![Панель керування](img/ui-monitor.png)

**Рис. 22.** Панель керування під час запису 1000 записів/с і фонового читання 100 читань/с (станом на 15.12.2026).

- **Слайдери** генератора (0–5000 записів/с) і фонового читання (0–2000 читань/с) з кнопками-пресетами та полем для точного значення: `PUT /api/monitor/rates` → Redis. Генератор і читач підхоплюють нову швидкість за ≤ 0,5 с.
- **Статистика раз на секунду** (`GET /api/monitor/stats`):
  - згенеровано записів («переглянуто ресурсів»);
  - успішно збережено документів у MongoDB — запит до БД (`estimatedDocumentCount` кожної колекції, ≈4 мс);
  - швидкість запису, обчислена саме з цього лічильника БД;
  - кількість і швидкість фонових читань, затримка p50/p95, частка повторів, помилки.

  Виміри робить фоновий потік у вебпроцесі: історія за 2 хвилини є одразу, і скільки б вкладок не було відкрито, до БД іде один запит за секунду.
- **Графіки** запису і читання за останні 2 хвилини. Кожен ряд — на окремому графіку зі своєю віссю; пунктиром позначено цільову швидкість. При наведенні показано точне значення, під графіками є таблиця значень.
- **Останні пошукові запити:** час, запит, нормалізований ключ, статус «✓ Знайдено» / «∅ Пусто», кількість, чи з кешу, час відповіді.
- **Фонове читання** (`ShadowReader`, окремий контейнер) відкриває картки колекцій (MongoDB) і брендів (MongoDB + Neo4j) у 16 потоках. Нові id беруться випадковою вибіркою `$sample`, повтор — з уже прочитаних (≈10 %, межа 20 %; виміряно 4,6–6,7 %). Якщо БД не встигає, читання пропускаються, а не накопичуються в черзі.

**Палітра UI** — `#496f5d` (зелений: шапка, кнопки, посилання, графік запису), `#664c43` (коричневий: заголовки, рядок шляху запиту, графік читання), `#eae2b7` (кремовий фон), `#cb8589` (рожевий: підсвічування збігів, акценти), `#796465` (другорядний текст). Шарди позначено зеленим, рожевим і коричневим. Перевірка палітри: сусідні кольори добре розрізняються, зокрема за порушень кольоросприйняття (ΔE ≥ 13). Проте палітра приглушена, а рожевий має контраст 2,7 : 1 до фону. Тому колір ніде не єдиний носій значення: поруч завжди є назва шарду і число.

### 11.7 Логування

Конфігурація — JSON-файл для `logging.config.dictConfig`, обирається змінною `LOG_CONFIG`; `LOG_LEVEL` швидко перевизначає рівень логерів `fashion.*`:

- [`fashion/config/logging.json`](../fashion/config/logging.json) — INFO, типовий;
- [`fashion/config/logging.debug.json`](../fashion/config/logging.debug.json) — DEBUG.

| Рівень | Що пишеться |
|---|---|
| ERROR | пакет генератора не записано (з номером спроби), шард/вузол MongoDB недоступний, проєкцію в Elasticsearch/Neo4j не оновлено |
| WARNING | Redis недоступний (кеш пропущено), Neo4j недоступний (картка без колаборацій), помилка фонового читання, повтор транзакції Neo4j |
| INFO | скільки записів згенеровано, зміна швидкості, кожен пошуковий запит із ключем кешу, статусом, кількістю і часом |
| DEBUG | кожна команда MongoDB з колекцією, вузлом і часом відповіді; запити Neo4j з вузлом і часом; GET/SET Redis із hit/miss; пошук Elasticsearch з вузлом, часом і кількістю шардів; час MongoDB і проєкцій для кожного пакета |

Приклади (`LOG_CONFIG=fashion/config/logging.debug.json`):

```
DEBUG fashion.db.mongo: find fashion.collections -> mongos:27017 1.17 мс
DEBUG fashion.db.neo4j: collaborations -> 172.19.0.9:7687 0 мс (перший рядок 0 мс)
DEBUG fashion.db.redis: GET search:collection,designer:0:20:гір тиш (miss) -> redis 1.82 мс
INFO  elastic_transport.transport: POST http://elasticsearch:9200/collections,designers/_search [status:200 duration:0.007s]
DEBUG fashion.db.elasticsearch: search 'тиша гір' -> elasticsearch:9200 took 4 мс, шардів 6
INFO  fashion.services: Пошук «тиша гір» [search:collection,designer:0:20:гір тиш]: Знайдено (13994), 13.1 мс, кеш: ні
DEBUG fashion.db.redis: GET search:collection,designer:0:20:гір тиш (hit) -> redis 0.21 мс
INFO  fashion.services: Пошук «гір тиша» [search:collection,designer:0:20:гір тиш]: Знайдено (13994), 1.1 мс, кеш: так
INFO  fashion.generator: Швидкість генератора: 0.0 -> 500.0 записів/с
ERROR fashion.generator: Пакет із 13 записів не записано (спроба 1): batch op errors occurred, … 'code': 133, 'errmsg': 'Write results unavailable from shard2rs …
ERROR fashion.web: MongoDB недоступна: … Could not find host matching read preference { mode: "primary" } for set shard2rs
WARNING fashion.reader: Помилка читання: … Could not find host matching read preference { mode: "primary" } for set shard2rs
```

### 11.8 Автоматизовані тести

`docker compose run --rm tests` — pytest у контейнері застосунку проти живого кластера. Тести пишуть в окрему базу MongoDB `fashion_test` (видаляється після тестів) і окрему базу Redis №1; документи в Elasticsearch і вузли Neo4j прибираються після кожного тесту.

| Файл | Тести |
|---|---|
| [test_write.py](../tests/test_write.py) — запис | (1) серіалізація: `_id` і `designer_ids` — BSON binary subtype 4, `year` — ціле, зворотне читання дає той самий об'єкт; (2) 25 моделей одягу однієї колекції: план `explain` через `mongos` має рівно один шард, і пряме читання кожного шарду знаходить усі 25 лише на ньому; (3) колекція за хешованим `_id` фізично лежить на шарді, який обирає `mongos`; (4) 200 документів без втрат, повтор того самого пакета не дублює; (5) проєкція в Neo4j: колаборація двох дизайнерів |
| [test_search.py](../tests/test_search.py) — пошук | позитивний: документ з унікальним маркером знаходиться (через фасад і через HTTP), маркер підсвічено; негативний: неіснуючий маркер → `total = 0`, `hits = []`, HTTP 200, а не 500; порожній запит → 200; кеш: інший порядок слів, регістр і відмінок дають той самий ключ і влучання |
| [test_units.py](../tests/test_units.py) — без БД | нормалізація (порядок, регістр, відмінки, розділові знаки, латиниця), різні ключі для різних запитів, reduce map-reduce, мапери |

```
tests/test_search.py::test_positive_marker_is_found PASSED               [  6%]
tests/test_search.py::test_positive_marker_via_http PASSED               [ 12%]
tests/test_search.py::test_negative_unknown_marker_returns_empty PASSED  [ 18%]
tests/test_search.py::test_negative_via_http_is_not_500 PASSED           [ 25%]
tests/test_search.py::test_cache_normalized_key_hits PASSED              [ 31%]
tests/test_units.py::test_normalize_word_order_and_case PASSED           [ 37%]
tests/test_units.py::test_normalize_case_forms PASSED                    [ 43%]
tests/test_units.py::test_normalize_punctuation_duplicates_and_latin PASSED [ 50%]
tests/test_units.py::test_different_queries_have_different_keys PASSED   [ 56%]
tests/test_units.py::test_reduce_merges_partial_results PASSED           [ 62%]
tests/test_units.py::test_mapper_roundtrip_keeps_ids PASSED              [ 68%]
tests/test_write.py::test_document_is_serialized_correctly PASSED        [ 75%]
tests/test_write.py::test_garments_go_to_one_shard_by_shard_key PASSED   [ 81%]
tests/test_write.py::test_collection_routed_by_hashed_id PASSED          [ 87%]
tests/test_write.py::test_no_data_loss_and_idempotent_retry PASSED       [ 93%]
tests/test_write.py::test_graph_projection_written PASSED                [100%]
======================== 16 passed, 1 warning in 3.66s =========================
```

### 11.9 Навантажувальний тест API

`docker compose run --rm tools python -m fashion.main loadtest --rps 10 20 50 --seconds 20` ([loadtest.py](../fashion/loadtest.py)).

- **Суміш запитів:** картка колекції 40 %, фільтр колекцій 20 %, рекомендації бренду (Neo4j) 20 %, пошук 20 %. Половина пошуків — нові запити, половина — ті самі слова в іншому порядку, тобто влучання в кеш.
- **Умови:** одночасно генератор пише 1000 записів/с, фоновий читач — 100 читань/с; ≈600 тис. документів у MongoDB.

| Цільові RPS | Фактичні RPS | Помилки | p50, мс | p95, мс | max, мс | p95 картки колекції | p95 рекомендацій | p95 пошуку |
|---|---|---|---|---|---|---|---|---|
| 10 | 10,0 | 0 | 7,7 | 36,3 | 91,4 | 8,9 | 14,9 | 44,8 |
| 20 | 20,0 | 0 | 7,4 | 32,8 | 78,9 | 9,2 | 12,7 | 46,0 |
| 50 | 50,0 | 0 | 7,0 | 32,1 | 94,2 | 10,9 | 14,7 | 49,7 |

Вимога «затримка < 100 мс при ≥ 10 RPS» виконується з запасом навіть під час запису. Межу, з якої система «сідає», і графіки RPS/затримки буде зібрано в окремому розділі про вузькі місця.

### 11.10 Відключення шарду під час запису

Сценарій: генератор пише 500 записів/с, фоновий читач — 100 читань/с. О 01:01:00 виконано `docker stop fashion-shard2`, о 01:02:23 — `docker start fashion-shard2` (шард був недоступний 83 с).

| | До | Після | Різниця |
|---|---|---|---|
| Документів у MongoDB (точний `count_documents`) | 590 755 | 606 962 | **+16 207** |
| Згенеровано записів (лічильник генератора) | 588 755 | 604 962 | **+16 207** |

**Жоден запис не втрачено і не задубльовано.** Пакет, що був у роботі під час відмови (13 записів), генератор повторював із паузою; після повернення шарду його записано, і запис відновився до 500/с приблизно за 10 с.

Що відбувалося під час відмови:

- **Запис зупинився повністю.** `shard2rs` — первинний шард бази, на ньому лежать незашардовані `designers` і `brands`, а кожен пакет генератора їх містить. До того ж третина колекцій і моделей одягу за хешем потрапляє саме на `shard2rs`.
- **Читання.** Запити, що зачіпають `shard2rs` (картка колекції читає бренд), чекали ≈15 с і завершувалися помилкою. API тепер повертає на них **503** з поясненням, а не 500. Фоновий читач зафіксував 80 помилок, решту читань пропускав, щоб не накопичувати черги.
- **Що працювало далі:** панель керування, пошук (Elasticsearch і Redis), колаборації й рекомендації (Neo4j).

Висновок: дані не губляться — MongoDB з журналом і томом Docker, генератор з ідемпотентними повторами. Але без реплік відмова одного вузла зупиняє запис і частину читань. Тому наступний етап — реплікація шардів (бонус методички).

### 11.11 Що ще лишається

1. **Реплікація шардів:** по 3 вузли в наборі реплік або схема «4 репліки з різними комбінаціями шардів» із методички; читання з вторинних вузлів; повтор тесту з п. 11.10.
2. **Окремі розділи звіту за структурою методички:**
   - вступ;
   - вузькі місця і діаграма пропускної здатності;
   - аналіз ризиків для кожного компонента;
   - графіки RPS і затримки до точки насичення;
   - чи сповільнюється запис з часом;
   - відхилені рішення;
   - висновки.
3. **Фінальна схема взаємодії** (розділ 12).

---

## 12. Фінальна схема взаємодії елементів

> **Статус:** ще не додано. Розділ буде заповнено після завершення реалізації, із позначкою дати та хешем коміту.

Розділ має містити:

1. Схему компонентів у робочій конфігурації: вебфреймворк, `build_application()`, контейнери MongoDB, Neo4j, Elasticsearch і Redis (доповнення рис. 9).
2. Схеми послідовності основних сценаріїв (CRUD, пошук із кешем, картка бренду, рекомендації, генерація даних), звірені з реалізованим кодом.
3. Перелік відмінностей від проєктних схем (рис. 1–8, 10–12, 15, 16) і стан проблем із п. 1.8.
