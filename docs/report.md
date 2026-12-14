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
| _після завершення реалізації_ | Розділ 5: фінальна схема взаємодії елементів | — |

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

## 5. Фінальна схема взаємодії елементів

> **Статус:** ще не додано. Розділ буде заповнено після завершення реалізації, із позначкою дати та хешем коміту.

Розділ має містити:

1. Схему компонентів у робочій конфігурації: вебфреймворк, `build_application()`, контейнери MongoDB, Neo4j, Elasticsearch і Redis (доповнення рис. 9).
2. Схеми послідовності основних сценаріїв (CRUD, пошук із кешем, картка бренду, рекомендації, генерація даних), звірені з реалізованим кодом.
3. Перелік відмінностей від проєктних схем (рис. 1–8, рис. 10) і стан проблем із п. 1.8.
