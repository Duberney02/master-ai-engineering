## ADDED Requirements

### Requirement: Compresión extractiva del contexto
Con la aumentación habilitada (`augmentation_enabled`, apagada por defecto) y `augmentation_compress` activo (por defecto), el ensamblado SHALL reducir cada chunk a sus líneas que contengan cifras o identificadores en mayúsculas con guion o subrayado, sin cambiar su `id` ni sus metadatos. Si ninguna línea de un chunk califica, el chunk SHALL conservarse intacto. La compresión SHALL ejecutarse tras el truncado por tokens y no usar un LLM.

#### Scenario: Líneas informativas
- **WHEN** un chunk mezcla líneas con cifras y líneas de relleno
- **THEN** el chunk conserva solo las primeras y mantiene su `id`.

#### Scenario: Chunk sin líneas informativas
- **WHEN** ninguna línea tiene cifras ni identificadores
- **THEN** el chunk se deja intacto.

### Requirement: Reordenación de bordes
Con la aumentación habilitada y `augmentation_reorder` activo (por defecto), el ensamblado SHALL reordenar los chunks, dados de más a menos relevantes, para que los más fuertes queden en los extremos y los más débiles en el centro (los de posición par delante y los impares detrás, en orden inverso). La reordenación SHALL preservar el conjunto de ids.

#### Scenario: Extremos fuertes
- **WHEN** se reordenan cinco chunks por relevancia 1–5
- **THEN** el orden resultante es 1, 3, 5, 4, 2.

#### Scenario: Ids preservados
- **WHEN** se aplican compresión y reordenación
- **THEN** el conjunto de ids de salida es igual al de entrada.

### Requirement: Conmutación independiente en runtime
Los interruptores `augmentation_enabled`, `augmentation_compress` y `augmentation_reorder` SHALL poder consultarse y modificarse en runtime mediante `GET`/`PUT /api/v1/config/retrieval`. Con `augmentation_enabled` falso, el ensamblado SHALL NOT comprimir ni reordenar aunque los otros dos estén activos.

#### Scenario: Aumentación apagada
- **WHEN** `augmentation_enabled` es falso y `augmentation_compress` es verdadero
- **THEN** el contexto ensamblado no se comprime.

#### Scenario: Cambio en caliente
- **WHEN** se activa `augmentation_enabled` por la API de configuración
- **THEN** la siguiente estimación aplica la aumentación sin reiniciar.
