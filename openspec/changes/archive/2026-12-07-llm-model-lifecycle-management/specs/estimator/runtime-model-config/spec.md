# Spec Delta

## MODIFIED Requirements

### Requirement: Catálogo de modelos
El sistema SHALL ofrecer un catálogo configurable (`available_models`) y la API SHALL devolver como seleccionables solo los modelos cuyo proveedor tenga clave configurada y que el registro de ciclo de vida no identifique como retirados. El filtrado SHALL ser local. Los valores guardados y por defecto SHALL seguir visibles en la instantánea por knob aunque un ID retirado ya no figure entre las opciones seleccionables.

#### Scenario: Sin clave de Anthropic
- **WHEN** no hay `ANTHROPIC_API_KEY`
- **THEN** el catálogo devuelto no incluye modelos de Anthropic.

#### Scenario: Modelo retirado guardado
- **WHEN** existe un override con un modelo retirado o `Settings` sigue indicando uno por defecto
- **THEN** el valor se conserva en la instantánea y el ID se excluye de `available_models`, sin consultar al proveedor ni alterar Redis.

### Requirement: PUT /api/v1/config/models
El servicio SHALL exponer `PUT /api/v1/config/models` con `{models: {knob: modelo|null}}`: actualización parcial y todo-o-nada, donde `null` restablece el valor por defecto. SHALL responder `422` ante un knob desconocido, un modelo fuera del catálogo, un chunker con un modelo de otro proveedor, una selección explícita de un modelo retirado o una incompatibilidad conocida para un uso requerido por el knob. SHALL responder `400` si falta la clave del proveedor del modelo (nombrando la variable, nunca su valor) y `503` si el almacén no está disponible. Devuelve la instantánea actualizada. Cada knob modificado SHALL dejar un log de auditoría con el knob, el valor efectivo anterior, el nuevo y si fue un restablecimiento. Un restablecimiento SHALL seguir admitiéndose aunque el default esté retirado. Su uso posterior queda sujeto a la validación del modelo efectivo.

#### Scenario: Actualización parcial
- **WHEN** se cambia solo `primary_model`
- **THEN** los demás knobs conservan su estado.

#### Scenario: Todo o nada
- **WHEN** una de las entradas del cuerpo es inválida
- **THEN** ninguna se aplica.

#### Scenario: Restablecer
- **WHEN** se envía `null` para un knob con override
- **THEN** vuelve a `overridden` falso y a su valor por defecto.

#### Scenario: Auditoría
- **WHEN** un cambio se aplica
- **THEN** se registra `runtime_config_changed` con `key`, `old_effective`, `new_value` y `reset`.

#### Scenario: Almacén caído
- **WHEN** Redis no responde
- **THEN** la respuesta es 503 sin detalles internos.

#### Scenario: Elección retirada o incompatible
- **WHEN** una actualización parcial incluye un ID retirado o un modelo con incompatibilidad conocida para ese knob
- **THEN** devuelve 422 saneado sin persistir ninguna entrada ni consultar un proveedor.
