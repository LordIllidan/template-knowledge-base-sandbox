# PostgreSQL 18 with Apache AGE (graph, openCypher) and pgvector (vectors) for development, tests and as a
# reference for production. Managed services work too if they offer both extensions and allow
# shared_preload_libraries = 'age' (e.g. Azure Database for PostgreSQL).
FROM apache/age:release_PG18_1.8.0@sha256:47a0b054c3663a3e64a25fc0c5a982f1b58348019274b326a691cdf77f78eb58

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-18-pgvector=1.0.0-1.pgdg13+1 \
    && rm -rf /var/lib/apt/lists/*

CMD ["postgres", "-c", "shared_preload_libraries=age"]
