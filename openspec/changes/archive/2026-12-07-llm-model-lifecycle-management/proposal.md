# Proposal

## Why

F10.1 identificó defaults y modelos seleccionables afectados por retiradas. Un modelo retirado puede seguir configurado y, en el Chunking Lab, la degradación a texto base puede ocultar que la estrategia de pago quedó sin ejecutar. Los sustitutos necesitan evidencia de acceso, compatibilidad con cada tarea y calidad comparable antes de adoptarse.

## What Changes

- Mantener en Python un registro versionado de los modelos de generación relevantes para F10, sus retiradas y las combinaciones de tarea y endpoint verificadas para cada sustituto.
- Aplicar la política de retirada al catálogo, a las nuevas selecciones y al uso de valores heredados. Reutilizar la resolución efectiva por solicitud, los adaptadores y los errores saneados existentes.
- Incorporar el aislamiento H3 como primera tarea de implementación y fijar el orden de evaluación y aprobación para sustituir los defaults y las selecciones afectadas. Conservar las tarifas, perfiles y evidencias históricas.
- Excluir F04, F07, la remediación de S13, la activación experimental, Ollama y las migraciones de embeddings.

## Capabilities

### New Capabilities

- `estimator/llm-model-lifecycle-management` cubre el registro acotado, la validación del modelo para su uso efectivo y las condiciones de una migración controlada.

### Modified Capabilities

- `estimator/runtime-model-config` filtra los modelos retirados del catálogo seleccionable y valida las nuevas elecciones sin cambiar el contrato de configuración.
- `estimator/development-tooling` aísla el entorno de los arneses offline que usará F10.

## Impact

- `estimador-cag` concentra el registro y la validación. Se reutilizan Redis para los overrides, los clientes SDK y las sondas de metadatos autorizadas donde ya exista un patrón aplicable.
- La verificación futura abarca Compose y los arneses Python utilizados por F10. Los contratos REST y SSE, la frontera React → Go → Python y la autorización administrativa de Go se preservan.
