# Spec Delta

## MODIFIED Requirements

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
