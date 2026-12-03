## ADDED Requirements

### Requirement: Configuración del conductor, el clasificador y el agente
El sistema SHALL aceptar, como atributos en minúsculas de `Settings` validados al arrancar: `ADAPTIVE_ESTIMATION_ENABLED` (por defecto falso; no selecciona estrategia), `COMPLEXITY_CLASSIFIER_MODEL` (valor propuesto `gpt-5-mini`) y `AGENT_MODEL` (ambos sin valor por defecto, independientes entre sí y obligatorios cuando `ADAPTIVE_ESTIMATION_ENABLED` es verdadero; ninguno se sustituye en silencio por el modelo primario), `AGENT_REASONING_EFFORT` (`minimal`, `low`, `medium` o `high`; por defecto `medium`), `AGENT_MAX_ITERATIONS` y `AGENT_MAX_TOOL_CALLS` (1 a 30; por defecto 15), `AGENT_MAX_OUTPUT_TOKENS_PER_CALL` (por defecto 16000), `AGENT_MAX_TOTAL_TOKENS` (por defecto 200000), `AGENT_CALL_TIMEOUT_SECONDS` (por defecto 120), `AGENT_MAX_SECONDS` (por defecto 480, máximo 540, por debajo de las operaciones largas de Go de 600 s), `AGENT_MAX_COST_USD` (por defecto 1,00), `AGENT_SEARCH_TOP_K`, `AGENT_SEARCH_DISTANCE_THRESHOLD`, `PROJECTION_HOURLY_RATE_EUR`, `PROJECTION_FTE` y `PROJECTION_HOURS_PER_WEEK_PER_FTE` (sin valor por defecto: obligatorios, mayores que 0 y finitos cuando `ADAPTIVE_ESTIMATION_ENABLED` es verdadero; valores académicos aprobados 60 EUR/h, 1 FTE y 40 h/semana: parámetros explícitos del entorno académico, no tarifas comerciales verificadas; `HOURS_PER_DAY=8` se conserva). Ninguno SHALL permitir seleccionar la estrategia de estimación. El plazo por llamada SHALL ser inferior al plazo total.

#### Scenario: Valores por defecto
- **WHEN** no se define ninguna variable del agente
- **THEN** el conductor está apagado y, activado, el agente usa `medium`, 15 iteraciones, 15 tool calls, 200000 tokens, 480 s y 1,00 USD.

#### Scenario: Límite inválido
- **WHEN** `AGENT_MAX_ITERATIONS` vale 0 o 31
- **THEN** la validación de la configuración falla.

#### Scenario: Plazo incompatible
- **WHEN** `AGENT_MAX_SECONDS` supera 540 o `AGENT_CALL_TIMEOUT_SECONDS` iguala o supera `AGENT_MAX_SECONDS`
- **THEN** la validación de la configuración falla.

#### Scenario: Conductor activado con configuración incompleta
- **WHEN** `ADAPTIVE_ESTIMATION_ENABLED` es verdadero y falta `AGENT_MODEL`, `COMPLEXITY_CLASSIFIER_MODEL` o algún parámetro de proyección
- **THEN** la validación de la configuración falla y no se usa ningún modelo sustituto.

#### Scenario: Conductor apagado
- **WHEN** `ADAPTIVE_ESTIMATION_ENABLED` es falso
- **THEN** los parámetros de proyección y los modelos pueden faltar y la configuración histórica es válida sin cambios.

#### Scenario: Sin selector
- **WHEN** se inspecciona `Settings`
- **THEN** ningún atributo permite fijar `rag` o `agent`.

### Requirement: Tarifas con entrada en caché
`MODEL_PRICES` SHALL admitir un campo opcional `cached_input` por modelo (USD por millón de tokens), sin romper las entradas existentes. Si falta, la entrada en caché SHALL facturarse al precio de entrada. `.env.example` SHALL incluir `gpt-5` (entrada 1,25; caché 0,125; salida 10,00) y `gpt-5-mini` (entrada 0,25; caché 0,025; salida 2,00), verificadas contra la documentación oficial el 2026-11-29, con la nota de que ambos figuran como *Deprecated*.

#### Scenario: Compatibilidad hacia atrás
- **WHEN** una entrada de precio solo define `input` y `output`
- **THEN** se carga sin error y el coste se calcula como antes.

#### Scenario: Coste con caché
- **WHEN** una respuesta de `gpt-5` informa 10 000 tokens de entrada (2 000 en caché) y 1 000 de salida
- **THEN** el coste es `(8000·1,25 + 2000·0,125 + 1000·10,00) / 10⁶ = 0,02025` USD.
