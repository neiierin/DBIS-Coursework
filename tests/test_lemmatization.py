"""Тест на лематизацію: українські слова в індексі й у запиті зводяться до словникової форми
(аналізатор ukrainian, плагін analysis-ukrainian), тож будь-яка форма знаходить усі інші."""
import pytest

from fashion.adapters.storage.elasticsearch_index import ES_INDEX_VERSION, ES_MAPPINGS, elasticsearch_client
from fashion.application.dto import SearchRequestDto


def test_all_text_fields_are_lemmatized():
    text_fields = {(index, field): spec for index, mapping in ES_MAPPINGS.items()
                   for field, spec in mapping["properties"].items() if spec["type"] == "text"}
    assert text_fields
    assert all(spec.get("analyzer") == "ukrainian" for spec in text_fields.values()), text_fields


def test_word_forms_reduce_to_lemma(app, search):
    es = elasticsearch_client(app.settings.es_url)
    tokens = es.indices.analyze(index=app.search_index.alias("collections"), field="critic_review",
                                text="колекціями шовкових суконь у Києві")["tokens"]
    lemmas = {t["token"] for t in tokens}
    assert {"колекція", "шовковий", "сукня", "Київ"} <= lemmas, lemmas
    assert app.search_index.alias("collections") + "_v" + str(ES_INDEX_VERSION) in es.indices.get_alias(
        name=app.search_index.alias("collections"))


@pytest.mark.parametrize("query", ["шовкова сукня", "шовкову сукню", "шовкових суконь"])
def test_other_word_form_is_found(app, search, batch_factory, marker, query):
    """У документі — «шовковими сукнями»; фраза в лапках шукається без нечіткого пошуку,
    тож знайти її можна лише через спільну лему."""
    batch = batch_factory(garments=0, text=marker)
    batch.collections[0].critic_review = f"Показ {marker} шовковими сукнями відкрив сезон."
    app.generation_facade.save_batch(batch)
    app.search_index.refresh()

    found = search.search(SearchRequestDto(query=f'"{marker} {query}"', entity_types=["collection"]))
    assert [h.entity_id for h in found.hits] == [batch.collections[0].id]

    other = search.search(SearchRequestDto(query=f'"{marker} вовняна сукня"', entity_types=["collection"]))
    assert other.total == 0
