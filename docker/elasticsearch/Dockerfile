# Elasticsearch + analysis-ukrainian: лематизація за словником Morfologik
# («колекції», «колекцією» -> «колекція»), щоб пошук знаходив усі форми слова.
FROM docker.elastic.co/elasticsearch/elasticsearch:8.17.0
RUN bin/elasticsearch-plugin install --batch analysis-ukrainian
