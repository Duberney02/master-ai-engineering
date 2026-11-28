## MODIFIED Requirements

### Requirement: Tablas de transcripciones y documentación técnica
Una migración Alembic SHALL crear `transcript_chunks` y `technical_doc_chunks` con las mismas columnas estructurales
que la tabla de chunks de presupuestos (FK a `documents` con `ON DELETE CASCADE`, `chunk_type`, `content`,
`embedding vector(1536)`, `metadata` JSONB, `created_at`, `content_tsv` generada), con sus índices GIN sobre
`metadata` y `content_tsv`. Una migración posterior (`0006_hnsw_multi_index`, que revisa `0005_multi_index_chunks`) SHALL crear en
ambas tablas un índice HNSW con `CREATE INDEX CONCURRENTLY IF NOT EXISTS` (dentro de `autocommit_block()`) sobre
`(embedding::halfvec(1536))` con `halfvec_cosine_ops`, `m = 16` y `ef_construction = 128`
(`transcript_chunks_embedding_halfvec_idx` y `technical_doc_chunks_embedding_halfvec_idx`), con la misma expresión que usa
la consulta de recuperación. La migración SHALL omitirse en dialectos distintos de PostgreSQL, y `downgrade` SHALL
eliminarlos con `DROP INDEX CONCURRENTLY IF EXISTS`. La tabla `chunks` existente SHALL conservar su nombre, su índice y
su contrato con `POST /search`.

#### Scenario: Migración limpia
- **WHEN** se ejecuta `alembic upgrade head` y después `alembic check`
- **THEN** ambas terminan con éxito y `alembic check` no informa de cambios pendientes

#### Scenario: Compatibilidad de /search
- **WHEN** se aplica la migración multi-índice
- **THEN** `POST /search` devuelve los mismos resultados que antes

#### Scenario: Índices HNSW en las colecciones nuevas
- **WHEN** se ejecuta `alembic upgrade head`
- **THEN** `pg_indexes` contiene ambos índices `hnsw` con `halfvec_cosine_ops`, y `EXPLAIN` de la consulta de recuperación usa el índice con el mismo cast.

#### Scenario: Migración reversible
- **WHEN** se ejecuta `alembic downgrade 0005_multi_index_chunks` y luego `alembic upgrade head`
- **THEN** ambos terminan sin error y `alembic check` no detecta diferencias.
