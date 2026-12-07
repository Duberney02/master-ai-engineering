# estimator/llm-model-lifecycle-management Specification

## Purpose
Gestionar la retirada y sustitución de los modelos de generación relevantes para el estimador con evidencia de acceso, compatibilidad y calidad por tarea.

## Requirements

### Requirement: Registro acotado de modelos
El registro SHALL identificar cada modelo incluido por proveedor e ID exacto, distinguir los alias de los snapshots afectados, indicar la fuente y la fecha de verificación, y registrar la fecha efectiva de retirada cuando esté anunciada. Cada candidato a sustitución SHALL declarar las combinaciones verificadas de tarea, endpoint y opciones de generación que se usarán. La ausencia de un ID en el registro SHALL conservar la validación vigente para configuraciones existentes. SHALL NOT interpretarse como evidencia para aprobar una migración.

#### Scenario: Fecha de retirada
- **WHEN** se alcanza la fecha de retirada de un alias y de un snapshot expresamente afectados por el anuncio
- **THEN** ambos se consideran retirados y un ID distinto con el mismo prefijo conserva su propio estado.

#### Scenario: Modelo anunciado para retirada futura
- **WHEN** se selecciona un modelo registrado antes de su fecha de retirada y pasa las validaciones vigentes
- **THEN** se conserva la selección y el diagnóstico de configuración registra un aviso saneado con la fecha.

### Requirement: Validación antes de usar el modelo efectivo
En las rutas afectadas, el sistema SHALL validar el modelo efectivo para la tarea y las opciones que recibe su endpoint, usando la resolución vigente. Si el registro indica retirada o una incompatibilidad conocida con ese uso, la ruta SHALL usar su vía de error saneado antes de consultar una caché de generación o llamar al proveedor para ese destino. La retirada o incompatibilidad SHALL NOT activar el fallback ni sustituir un ID explícito por otro. Si se alcanza un fallback por un fallo transitorio admisible, SHALL validarse antes de invocarlo. Una respuesta cacheada de otro destino efectivo SHALL quedar excluida si ese destino figura como retirado o incompatible.

#### Scenario: Override heredado de un modelo retirado
- **WHEN** una solicitud resuelve un override persistido de un modelo retirado y existe una respuesta antigua en caché
- **THEN** falla por la vía saneada de la ruta sin servir la respuesta antigua, llamar al proveedor ni alterar el override.

#### Scenario: Respuesta cacheada de un fallback retirado
- **WHEN** el primario sigue siendo válido y una entrada existente identifica como origen un fallback ahora retirado
- **THEN** se descarta ese acierto para la solicitud y se conserva el camino de ejecución del primario.

#### Scenario: Modelo incompatible en chunking
- **WHEN** se pide una estrategia de pago cuyo modelo efectivo está retirado o es incompatible con su endpoint
- **THEN** la comparación informa que la estrategia no está disponible antes de procesar los datos, sin producir una comparación degradada que parezca satisfactoria.

#### Scenario: Compatibilidad por endpoint y modalidad
- **WHEN** un candidato admite generación de texto pero el registro indica que es incompatible con la salida estructurada nativa requerida por otra tarea
- **THEN** la tarea de texto conserva su camino y la otra se rechaza antes de invocar esa modalidad.

### Requirement: Evidencia de acceso, compatibilidad y aceptación
La migración SHALL registrar por tarea tres resultados independientes: evidencia fechada del acceso al ID bajo el contexto autorizado, compatibilidad con el payload efectivo y cumplimiento de los criterios de calidad vigentes o aprobados para esa tarea. Una comprobación de metadatos SHALL NOT acreditar compatibilidad ni calidad. Toda comprobación con proveedor real SHALL requerir autorización explícita y un entorno aislado. Para inferencia, SHALL aplicar los límites, controles de coste y reglas de almacenamiento vigentes.

#### Scenario: Acceso confirmado con evidencia incompleta
- **WHEN** la consulta de metadatos devuelve el ID pero falta la prueba del payload o la evaluación exigida
- **THEN** queda registrada la comprobación de acceso y la fase de activación del sustituto sigue bloqueada.

#### Scenario: Evidencia histórica sin acceso actual al modelo anterior
- **WHEN** el modelo anterior ya no es accesible
- **THEN** se conserva su evidencia archivada con su procedencia, y el candidato debe cumplir los gates vigentes sin presentar esa comparación como una reejecución pareada.

### Requirement: Cambio autorizado y reversible por configuración
Antes de activar un sustituto, el operador SHALL aprobar por tarea la evidencia, los valores de configuración a cambiar y un procedimiento de reversión que use una configuración compatible y accesible, o retire el uso opcional afectado. En rutas con control económico, el candidato SHALL tener tarifa verificada para el ID solicitado y una regla explícita de resolución para los snapshots esperados. El expediente SHALL registrar los IDs solicitado, efectivo y reportado cuando estén disponibles, las opciones relevantes y las referencias de evidencia sin secretos. La migración SHALL conservar los perfiles, tarifas y resultados históricos y SHALL NOT reescribir automáticamente overrides.

#### Scenario: Precio de snapshot desconocido
- **WHEN** falta una tarifa verificada para un snapshot esperado en una ruta con control económico
- **THEN** el candidato queda pendiente y la activación no se realiza. Si aparece un snapshot imprevisto durante la ejecución, se aplica la política vigente de coste desconocido.

#### Scenario: Sustitución con reversión prevista
- **WHEN** el operador aprueba el cambio con sus gates cumplidos
- **THEN** se cambian únicamente los valores aprobados y queda registrada la configuración compatible de reversión o la retirada controlada del uso opcional.
