# Spec Delta

## ADDED Requirements

### Requirement: Aislamiento de configuración en la verificación offline
Los servicios Python offline de pruebas, evaluación y estrés de Compose que use la verificación de modelos SHALL usar configuración de prueba explícita, sin incorporar el `.env` del proyecto al interpolar Compose, el `.env` de Python ni valores operativos exportados en la shell. Los arneses offline de F10 SHALL usar fakes, recursos propios y destinos de prueba sin acceso a endpoints externos de proveedores. El aislamiento SHALL acreditarse antes de ejecutar suites de aplicación o evaluaciones de F10.

#### Scenario: Configuración operativa simulada presente
- **WHEN** los dos dotenv y el entorno del proceso contienen centinelas ficticios para claves, URLs, almacenes o toggles
- **THEN** una comprobación acotada constata que los servicios offline pertinentes solo usan la configuración de prueba, sin mostrar los valores ni contactar con proveedores.

#### Scenario: Arnés sin fake operativo
- **WHEN** un arnés offline necesita un proveedor simulado y su destino de prueba no está disponible
- **THEN** falla localmente sin conectarse al proveedor real.
