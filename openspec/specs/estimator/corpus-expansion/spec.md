# estimator/corpus-expansion Specification

## Purpose
Ampliar de forma incremental el corpus indexado con trabajos observables, sin duplicados y con estadísticas de los índices HNSW de todas las colecciones.

## Requirements

### Requirement: POST /embeddings/index/runs
El servicio SHALL exponer `POST /embeddings/index/runs` con `budgets` (1 a 50), `document_type` y `chunk_type` (`^[a-z_]+$`), que registre un trabajo, amplíe la colección `budget` en segundo plano sin bloquear el event loop y responda `202` con `job_id`, `documents_total` y `status`. SHALL responder `422` ante un lote inválido o mayor de 50, `503` sin base de datos y `500` con mensaje genérico si no hay embedder disponible. SHALL usar el modelo de embeddings del corpus existente.

#### Scenario: Lote aceptado
- **WHEN** se envía un lote válido
- **THEN** la respuesta es `202` con un `job_id` y la ingesta continúa en segundo plano.

#### Scenario: Lote inválido
- **WHEN** el lote está vacío o supera 50 presupuestos
- **THEN** la respuesta es `422`.

#### Scenario: Sin embedder
- **WHEN** no hay embedder disponible
- **THEN** la respuesta es `500` con mensaje genérico sin detalle interno.

### Requirement: Omisión de duplicados y progreso
Un presupuesto cuyo `source_path` de expansión o cuyo `budget_id` ya exista SHALL omitirse sin tumbar el lote, y reenviar el mismo lote SHALL NOT duplicar documentos ni chunks. El progreso (`documents_processed`) SHALL actualizarse tras cada documento y contar solo los indexados. Un fallo SHALL marcar el trabajo como `failed` con un mensaje genérico, conservando los documentos ya confirmados.

#### Scenario: Duplicado
- **WHEN** se reenvía un lote ya indexado
- **THEN** el trabajo termina `completed` con 0 documentos indexados y sin filas nuevas.

#### Scenario: Fallo parcial
- **WHEN** falla un documento a mitad del lote
- **THEN** el trabajo queda `failed` con mensaje genérico y los documentos anteriores se conservan.

### Requirement: GET /embeddings/index/jobs/{job_id}
El servicio SHALL exponer el estado del trabajo (`job_id`, `status`, `documents_processed`, `error_message`, `started_at`, `finished_at`) y responder `404` si no existe y `503` si el seguimiento no está configurado.

#### Scenario: Trabajo existente
- **WHEN** se consulta el `job_id` devuelto por `runs`
- **THEN** la respuesta incluye su estado y progreso.

#### Scenario: Trabajo inexistente
- **WHEN** se consulta un `job_id` desconocido
- **THEN** la respuesta es `404`.

### Requirement: GET /embeddings/index/stats
El servicio SHALL exponer, por colección (`budget`, `transcript`, `technical_doc`), el número de documentos, el de chunks y si su tabla tiene un índice HNSW, además del total de chunks.

#### Scenario: Estadísticas por colección
- **WHEN** se consultan las estadísticas tras aplicar las migraciones
- **THEN** las tres colecciones informan `hnsw_index=true` y el total coincide con la suma de chunks.
