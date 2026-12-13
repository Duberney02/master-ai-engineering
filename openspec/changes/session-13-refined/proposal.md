# Proposal

## Why

La sesión en vivo 13 de LIDR permite estudiar traspasos, paralelismo y revisión humana sobre una estimación persistente. El grafo secuencial de S13 y el estimador concurrente de horas ofrecen una base para comparar ambos modos de ejecución y conservar la evidencia previa.

## What Changes

- Incorporar un segundo grafo académico, apagado por defecto, con clasificación, estructura, dos interrupts, fan-out por tarea, recuperación conjunta, análisis y propuesta opcional sobre la revisión validada.
- Exponer siete operaciones internas FastAPI para iniciar, reanudar, consultar estado y progreso y obtener la propuesta. El modo asíncrono ejecuta `astream` y permite polling HTTP.
- Reutilizar la configuración efectiva y la síntesis de horas por tarea. El join entrega el resultado ya calculado a recuperación. Solo las tareas sin análogo pueden cambiar.
- Compartir presupuesto persistente por workflow, reclamar cada interrupt en PostgreSQL y reconciliar ejecuciones interrumpidas. Conservar privacidad, compatibilidad F10 y el límite de dos conexiones del pool.
- Verificar el flujo con fakes, checkpoints PostgreSQL efímeros y un benchmark de tres modalidades. Documentar por separado ejecución funcional y calidad semántica.

## Capabilities

### New Capabilities

- `estimator/refined-estimation-workflow` cubre el flujo, las decisiones humanas, la API privada, los límites compartidos, la continuidad, la propuesta y la evidencia académica.

### Modified Capabilities

- `estimator/selective-task-recovery` admite la recuperación interna desde el fan-in de Refined con almacenamiento remoto deshabilitado. La entrada histórica conserva su pasada inicial, autorización y comportamiento.

## Impact

El cambio futuro afecta a `estimador-cag/`, su documentación y sus pruebas en Docker. Reutiliza el PostgreSQL de IA, los SDK asíncronos y el lock del destino. Se preservan el montaje REST y SSE existente, el grafo S13, F10, Audit Remediation y las limitaciones registradas. Quedan fuera Go, React, Rails, personas, F01, proveedores nuevos, exposición pública y una cola distribuida.

B00.1 formaliza la planificación sobre `689f083c`, con referencia académica `c20b1717`. La implementación B01–B08 y la ejecución con proveedores reales requieren sus autorizaciones correspondientes.
