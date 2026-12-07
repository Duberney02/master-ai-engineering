# estimator/generation-evaluation Specification

## Purpose
Evaluar la calidad de la generación RAG por capas (pruebas offline, gate cuantitativo determinista y RAGAS real) con línea base, evidencia reproducible, revisión explícita de los FAIL semánticos y compatibilidad de parámetros del modelo.

## Requirements

### Requirement: Golden set de generación
El repositorio SHALL versionar un golden set de generación con transcripciones, una respuesta de referencia (`ground_truth`) escrita a partir de los presupuestos históricos y los presupuestos que la respaldan. Las consultas SHALL ser el mismo input que recibe `POST /v1/estimate/from-transcript`.

#### Scenario: Estructura de cada caso
- **WHEN** se carga el golden set
- **THEN** cada consulta tiene `id`, `transcript`, `ground_truth` y `relevant_budget_ids`.

### Requirement: Recolección sobre el pipeline canónico
La recolección de muestras SHALL ejecutar cada consulta del golden set por el MISMO pipeline de estimación que atiende
a `POST /v1/estimate/from-transcript` (reformulación, recuperación, ensamblado y aumentación, generación, reintento de
citas, reparación de coherencia, gate de alucinaciones y ajuste de confianza), sin reimplementar la generación. La
muestra SHALL contener la estimación FINAL que entrega el pipeline, no una generación intermedia descartada, y como
contextos los chunks que realmente vio el modelo, con los efectos de la compresión y la reordenación, distintos de los
chunks recuperados inicialmente. El informe del gate SHALL reutilizarse de la propia ejecución, sin invocar de nuevo al
juez, y las citas colgantes SHALL calcularse sobre la estimación final. Cada muestra SHALL depender solo de su propia
ejecución, de modo que consultas concurrentes no mezclen contextos, estimaciones ni informes. La recolección con
`--collect-only` SHALL terminar sin invocar al juez de RAGAS, y RAGAS SHALL ejecutarse solo desde los scripts, nunca
desde `pytest`.

#### Scenario: Estimación final tras el reintento de citas
- **WHEN** la primera generación cita un id inexistente y el reintento lo corrige
- **THEN** la muestra contiene la estimación del reintento y no registra citas colgantes.

#### Scenario: Contextos realmente usados
- **WHEN** la aumentación está habilitada
- **THEN** los contextos de la muestra son los chunks comprimidos y reordenados que recibió el modelo, y se registran aparte los ids recuperados.

#### Scenario: Citas persistentes
- **WHEN** el reintento sigue citando un id inexistente
- **THEN** la muestra cuenta la cita colgante y la confianza queda en `low`.

#### Scenario: Reutilización del informe del gate
- **WHEN** el gate está habilitado y la recolección pide el juez
- **THEN** el juez se invoca una sola vez por estimación y la muestra usa ese informe.

#### Scenario: Contexto insuficiente
- **WHEN** la recuperación no supera el umbral
- **THEN** la muestra no tiene contextos, su respuesta indica contexto insuficiente y no se aplica el gate.

#### Scenario: Consultas concurrentes
- **WHEN** dos consultas se recolectan a la vez con el mismo orquestador
- **THEN** cada muestra solo contiene su propia estimación, sus contextos y su informe.

#### Scenario: Solo recolección
- **WHEN** se ejecuta la recolección con `--collect-only`
- **THEN** se escribe el archivo de muestras y no se puntúa.

### Requirement: Fallos y resultados incompletos
Una consulta que el pipeline no puede resolver SHALL NOT producir una muestra: SHALL registrarse con su identificador y el
tipo (saneado) del error, y la ejecución SHALL terminar con código distinto de cero sin puntuar ni versionar nada. Una
puntuación SHALL aceptarse solo si existe una fila por muestra y todas las métricas aplicables tienen valor; una métrica
sin valor (NaN) o un fallo de un trabajo de RAGAS SHALL impedir la línea base y hacer fallar el gate.

#### Scenario: Fallo del pipeline
- **WHEN** la generación de una consulta falla
- **THEN** esa consulta no genera muestra, se registra en `failures` y el proceso sale con código distinto de cero.

#### Scenario: Métrica sin valor
- **WHEN** el puntuador devuelve una métrica sin valor para una muestra
- **THEN** no se escribe la línea base y el gate falla indicando la muestra y la métrica.

### Requirement: Configuración reproducible y evidencia protegida
Las muestras y la línea base SHALL registrar un manifiesto sin secretos con la fecha, el commit del código evaluado, las
versiones de las dependencias relevantes, la identidad y el hash del golden set y del corpus (fuente e indexado, con
dimensión de los embeddings), los modelos efectivos de cada etapa, la configuración de recuperación, los toggles del gate
y de la aumentación, la temperatura, la caché, los límites de RAGAS, las métricas y el número de muestras. El
manifiesto SHALL NOT incluir credenciales ni cadenas de conexión. Una ejecución SHALL NOT sobrescribir muestras ni una
línea base existentes salvo petición explícita, y SHALL negarse antes de consumir llamadas.

#### Scenario: Manifiesto sin secretos
- **WHEN** se construye el manifiesto con una clave y una URL de base de datos configuradas
- **THEN** no contiene ninguna de las dos y sí los modelos, toggles y límites efectivos.

#### Scenario: Evidencia existente
- **WHEN** el archivo de salida o la línea base ya existen
- **THEN** la ejecución termina con código 2 sin llamar al pipeline.

### Requirement: Límites operativos de RAGAS
La puntuación SHALL configurar explícitamente la concurrencia (2), los intentos por operación (2) y el tiempo de espera
por solicitud (120 s) de RAGAS, SHALL fijar en cero los reintentos propios del SDK del evaluador y SHALL abortar ante la
primera excepción de un trabajo. Estos límites acotan la amplificación por reintentos y la concurrencia; SHALL NOT
presentarse como un límite de gasto.

#### Scenario: Límites aplicados
- **WHEN** se puntúa una muestra
- **THEN** `evaluate` recibe `max_workers=2`, `max_retries=2`, `timeout=120` y `raise_exceptions=true`.

### Requirement: Evaluación por capas
La evaluación de la generación SHALL organizarse en tres capas con responsabilidades distintas: (1) regresión funcional reproducible, las pruebas offline; (2) un gate cuantitativo determinista sin juez LLM sobre las muestras reales del pipeline; (3) la evaluación semántica de RAGAS con juez real. El cálculo de la capa 2 SHALL ser determinista (las mismas muestras dan el mismo veredicto), mientras que la generación no lo es: dos recolecciones del mismo código pueden dar veredictos distintos y cada una se evalúa por separado. Los umbrales de la capa 2 SHALL documentarse como provisionales para el golden set actual y no como estándares de producción. El veredicto por capas SHALL ser `PASS` solo si toda recolección supera la capa 2 y todo `FAIL` de la capa 3 tiene una revisión explícita aceptada.

#### Scenario: Cálculo determinista
- **WHEN** se evalúa dos veces la misma recolección con la capa 2
- **THEN** el veredicto y el informe son idénticos.

#### Scenario: Generación no determinista
- **WHEN** dos recolecciones del mismo código dan resultados distintos
- **THEN** cada una recibe su propio veredicto y ninguna se promedia ni se descarta.

### Requirement: Gate cuantitativo determinista
El gate cuantitativo SHALL evaluar una recolección sin llamar a ningún proveedor y SHALL fallar (código de salida 1) si ocurre cualquiera de: algún fallo del pipeline, alguna cita colgante o ninguna muestra (D1); un error relativo medio de la estimación en jornadas frente a la referencia superior a 0,15, o menos de dos tercios de las consultas (4 de 6) dentro de ±10 %, contando una abstención como error 1,0 (D2); un recall por IDs inferior a 0,95 o una precisión por IDs inferior a 0,45, calculados sobre los chunks que el modelo recibió y sobre los presupuestos relevantes del golden set (D3). Los límites SHALL ser inclusivos (un valor exactamente igual al umbral es admisible, sin que el ruido de coma flotante cambie el resultado). El registro de cada consulta SHALL incluir el presupuesto de origen de cada chunk usado; la evidencia histórica sin ese campo SHALL resolverse por el orden de ingesta del corpus.

#### Scenario: Recolección conforme
- **WHEN** las estimaciones coinciden con la referencia y los contextos son los de los presupuestos relevantes
- **THEN** el veredicto es `PASS`.

#### Scenario: Frontera del error medio
- **WHEN** el error relativo medio es exactamente 0,15
- **THEN** el criterio D2 se cumple, y con 0,1533 no.

#### Scenario: Abstención
- **WHEN** una consulta termina en `insufficient`
- **THEN** cuenta como error 1,0 y se informa como abstención.

#### Scenario: Validación histórica
- **WHEN** se evalúan las cinco recolecciones del código corregido y las dos previas a la corrección de la compresión
- **THEN** las cinco pasan y las dos fallan.

### Requirement: Revisión explícita del FAIL semántico
Todo `FAIL` del gate de RAGAS SHALL requerir una revisión explícita registrada en `evals/semantic_reviews_s11.json`, con `verdict_sha256` (el hash del `verdict.json` revisado), `decision` (`accepted` o `rejected`), `reviewer`, `date` y `rationale`. Una revisión SHALL aplicarse únicamente al archivo cuyo hash declara. Sin revisión, con una revisión incompleta o rechazada, o si el archivo cambió después, el veredicto por capas SHALL ser `FAIL`.

#### Scenario: FAIL sin revisión
- **WHEN** el gate de RAGAS falló y no existe una revisión atada a su `verdict.json`
- **THEN** el veredicto por capas es `FAIL`, con el motivo «FAIL sin revisión explícita».

#### Scenario: Revisión aceptada
- **WHEN** existe una revisión completa con `decision=accepted` atada al hash del `verdict.json`
- **THEN** ese `FAIL` no bloquea el veredicto por capas y queda registrado como revisado.

#### Scenario: Archivo modificado después de la revisión
- **WHEN** el `verdict.json` cambia tras la revisión
- **THEN** el hash ya no coincide y la revisión no se aplica.

### Requirement: Evidencia individual del gate y tokens observados
El modo `--gate` SHALL poder persistir, con `--evidence-dir`, las muestras con su manifiesto, las puntuaciones por consulta, las medias, los tokens que la API reportó al puntuar y el veredicto, también cuando el resultado es `FAIL`, sin sobrescribir un directorio con contenido y sin cambiar el veredicto, la tolerancia ni el pipeline. Sin la opción, el comportamiento SHALL ser el anterior. Los tokens SHALL presentarse como tokens reportados por la API y el costo como un cálculo con tarifas, nunca como facturación observada.

#### Scenario: Evidencia de un FAIL
- **WHEN** el gate falla y se ejecutó con `--evidence-dir`
- **THEN** el directorio contiene las muestras, las puntuaciones por consulta y un veredicto con `passed=false` y la tolerancia usada.

#### Scenario: Directorio existente
- **WHEN** `--evidence-dir` apunta a un directorio con contenido
- **THEN** el gate termina con código 2 antes de recolectar.

### Requirement: Selección reproducible de consultas
El evaluador SHALL poder ejecutar solo las consultas indicadas por identificador (`--ids G1,G3`), SHALL rechazar identificadores duplicados, inexistentes o una selección vacía antes de gastar, SHALL ser excluyente con `--limit`, SHALL NOT combinarse con `--write-baseline` y SHALL registrar la selección en `manifest.golden.selected_ids` junto con el hash del golden set original completo. Sin selección, el comportamiento SHALL ser el de la evaluación completa. El procedimiento de verificación versionado SHALL ofrecer los pasos `collect-ids` y `score-ids`.

#### Scenario: Selección válida
- **WHEN** se ejecuta con `--ids G1,G3`
- **THEN** solo se recolectan G1 y G3, el manifiesto registra `selected_ids=["G1","G3"]` y el hash del golden set no cambia.

#### Scenario: Selección inválida
- **WHEN** el identificador no existe, está repetido, o se combina con `--write-baseline` o `--limit`
- **THEN** la ejecución termina con código 2 antes de llamar al pipeline.

### Requirement: Compatibilidad de parámetros del modelo
Las solicitudes a OpenAI del estimador SHALL poder omitir `temperature` mediante `LLM_SEND_TEMPERATURE=false` y SHALL poder
enviar `reasoning_effort` mediante `LLM_REASONING_EFFORT`, ambos como configuración explícita (sin detección por nombre de
modelo), en solicitudes normales y de streaming y sin afectar a Anthropic. Con los valores por defecto (`true` y sin definir)
el cuerpo de la solicitud SHALL ser idéntico al anterior. La caché de completions SHALL usar un namespace versionado propio
(`estimation:completion:v2:`) y su clave SHALL incorporar, por cada destino que puede ejecutarse, las opciones efectivas que
recibe su SDK (muestreo, esfuerzo, `store` y límites de salida, distinguiendo el valor omitido del explícito), con
independencia del proveedor configurado; las configuraciones de generación distintas SHALL NOT compartir clave de caché y las
entradas del namespace anterior SHALL quedar inalcanzables sin borrarse de Redis. El juez de RAGAS SHALL poder omitir `temperature` aunque RAGAS la reasigne en
cada llamada (`RAGAS_SEND_TEMPERATURE=false`) y enviar `reasoning_effort` (`RAGAS_REASONING_EFFORT`); sin esas variables se
comporta como antes. El manifiesto SHALL registrar si la temperatura se envía u omite, el esfuerzo de razonamiento y los límites
de tokens, y SHALL NOT atribuir una temperatura que no se envía: con intentos observados, el resumen se deriva de los parámetros que el adaptador envió de verdad (override y fallback incluidos); sin ellos, se identifica expresamente como configuración del primario. Motivo: `gpt-6-luna` rechaza `temperature=0.3` con un 400
`unsupported_value` («Only the default (1) value is supported»).

#### Scenario: Comportamiento por defecto
- **WHEN** no se definen `LLM_SEND_TEMPERATURE` ni `LLM_REASONING_EFFORT`
- **THEN** la solicitud OpenAI lleva `temperature=0.3` y no lleva `reasoning_effort`, y su clave de completions está en el namespace versionado `estimation:completion:v2:`.

#### Scenario: Temperatura omitida
- **WHEN** `LLM_SEND_TEMPERATURE=false`
- **THEN** ni la solicitud normal ni la de streaming incluyen `temperature`, y la clave de caché difiere de la de por defecto.

#### Scenario: Esfuerzo de razonamiento configurado
- **WHEN** `LLM_REASONING_EFFORT=none`
- **THEN** la solicitud OpenAI incluye `reasoning_effort="none"` y los límites de tokens de salida no cambian.

#### Scenario: Opciones efectivas del destino en la clave
- **WHEN** dos llamadas OpenAI solo difieren en `store` (omitido, `false` o `true`) o en el límite de salida explícito
- **THEN** sus claves de completions son distintas, y un límite omitido de Anthropic equivale a su valor por defecto efectivo.

#### Scenario: Resumen del manifiesto con override o fallback
- **WHEN** un override de Redis sustituye al primario o responde un fallback
- **THEN** `llm.temperature_sent` refleja los intentos observados y no el primario de base.

#### Scenario: Juez de RAGAS sin temperatura
- **WHEN** `RAGAS_SEND_TEMPERATURE=false` y RAGAS reasigna `temperature` en una llamada síncrona, asíncrona o con `n` mayor que uno
- **THEN** el cuerpo final enviado no incluye `temperature`.

### Requirement: Línea base con las cuatro métricas
La línea base SHALL calcular `faithfulness`, `answer_relevancy`, `context_precision` y `context_recall` como media por métrica ignorando las muestras sin valor, y registrar el modelo del juez, el número de consultas, los resultados por consulta y las comprobaciones propias. SHALL versionarse como JSON más un informe Markdown con `--write-baseline`.

#### Scenario: Línea base escrita
- **WHEN** se ejecuta con `--write-baseline`
- **THEN** se escriben el JSON y el informe con las cuatro medias y las comprobaciones.

### Requirement: Gate de regresión
El modo `--gate` SHALL puntuar el golden set y salir con código distinto de cero si alguna métrica cae más de 0,05 por debajo de la línea base, si una métrica no pudo calcularse o si aparece alguna cita colgante, e imprimir `PASS` o `FAIL` con el motivo. Una caída exactamente igual a 0,05 SHALL ser admisible y una mejora nunca SHALL ser regresión. Sin línea base SHALL salir con código 2 y un aviso en stderr. El gate SHALL recolectar y puntuar por su cuenta, sin reutilizar las muestras de la línea base. **Enmienda 2026-11-29:** el gate de RAGAS SHALL seguir siendo la evaluación semántica obligatoria, con su tolerancia de 0,05 y su código de salida sin cambios; un resultado `FAIL` SHALL NOT convertirse automáticamente en `PASS` ni ignorarse y SHALL requerir la revisión explícita definida en «Revisión explícita del FAIL semántico».

#### Scenario: Caída superior a la tolerancia
- **WHEN** una métrica cae 0,06 respecto a la línea base
- **THEN** el gate sale con 1 e imprime `FAIL`.

#### Scenario: Caída igual a la tolerancia
- **WHEN** una métrica cae exactamente 0,05
- **THEN** el gate no la considera regresión.

#### Scenario: Cita colgante
- **WHEN** aparece una cita colgante
- **THEN** el gate falla aunque las métricas no caigan.

#### Scenario: Sin línea base
- **WHEN** no existe la línea base
- **THEN** el gate sale con código 2.

#### Scenario: Ejecución independiente
- **WHEN** se ejecuta el gate tras escribir la línea base
- **THEN** el pipeline y el puntuador se ejecutan de nuevo sobre todo el golden set.

### Requirement: Modo monitor sin referencia
El modo `--monitor` SHALL calcular solo `faithfulness` y `answer_relevancy` sobre una muestra reproducible de consultas, sin `ground_truth`, imprimir las medias y salir siempre con 0.

#### Scenario: Monitor no bloquea
- **WHEN** las métricas son bajas
- **THEN** el monitor imprime las medias y sale con 0.
