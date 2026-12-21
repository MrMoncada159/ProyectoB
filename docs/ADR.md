# Registro de Decisiones de Arquitectura (ADR)

> Toda decisión significativa (librerías, convenciones matemáticas, esquemas, proveedores externos, stack) se registra aquí **antes** de implementarse.
> Una ADR `Aceptada` es inmutable: para cambiarla se crea una nueva ADR que la reemplace y se marca la anterior como `Reemplazada por ADR-XXXX`.
> Ninguna ADR puede contradecir `constitution.md`; si lo requiere, primero se enmienda la Constitución con aprobación explícita del usuario.

## Índice

| ID | Título | Estado | Fecha | Spec |
|---|---|---|---|---|
| ADR-0001 | Adopción de la Constitución y del flujo SDD | Aceptada | 2026-12-20 | — |
| ADR-0002 | Convenciones matemáticas de Core Math | Aceptada | 2026-12-20 | 01 |
| ADR-0003 | Esquemas y aislamiento de configuración multi-liga | Aceptada | 2026-12-21 | 02 |

---

## Plantilla

### ADR-XXXX — <Título corto>

- **Estado:** Propuesta | Aceptada | Rechazada | Reemplazada por ADR-YYYY
- **Fecha:** AAAA-MM-DD
- **Spec relacionada:** `specs/0X-*.md`
- **Autor(es):**

#### Contexto
¿Qué problema o fuerza obliga a decidir? Datos, restricciones y artículos de la Constitución implicados.

#### Decisión
Qué se decide, en forma afirmativa y verificable.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| | | | |

#### Consecuencias
- **Positivas:**
- **Negativas / costes:**
- **Riesgos y mitigación:**

#### Impacto en la Constitución
- Artículos afectados:
- ¿Requiere enmienda? Sí / No

#### Verificación
Tests, métricas o comandos que demuestran que la decisión se cumple.

---

## ADR-0001 — Adopción de la Constitución y del flujo SDD

- **Estado:** Aceptada
- **Fecha:** 2026-12-20
- **Spec relacionada:** todas

#### Contexto
El proyecto es un motor cuantitativo de Spreads y Totales multi-liga donde un error matemático o una fuga temporal invalidan cualquier señal.

#### Decisión
Se trabaja exclusivamente con el flujo `Spec → Plan → Tasks → Implementación + Tests`, una sola spec activa, con aprobación explícita del usuario en cada puerta y el DoD de la Constitución §1. El avance se registra en `specs/ROADMAP.md`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Desarrollo iterativo sin specs | Rapidez inicial | Contratos implícitos, deuda matemática | Viola Constitución §1 |

#### Consecuencias
- **Positivas:** contratos auditables, tests derivados de la spec.
- **Negativas / costes:** mayor tiempo antes de la primera línea de código.

#### Impacto en la Constitución
- Artículos afectados: §1. ¿Requiere enmienda? No.

#### Verificación
Ningún archivo en `backend/` o `frontend/` existe sin spec, plan y tasks aprobados.

---

## ADR-0002 — Convenciones matemáticas de Core Math

- **Estado:** Aceptada (2026-12-20, junto con APROBADA SPEC 01)
- **Fecha:** 2026-12-20
- **Spec relacionada:** `specs/01-core-math.md`

#### Contexto
Las distribuciones continuas (Normal, Student-t) no asignan probabilidad a un push en líneas enteras; los cuartos de línea requieren liquidación parcial; Kelly clásico no contempla push ni medias liquidaciones.

#### Decisión
1. Marcadores discretizados con corrección de continuidad: `P(Z = n) = F(n + 0.5) − F(n − 0.5)`.
2. `sigma` es el parámetro de **escala** de la distribución (Normal: desviación típica; Student-t: escala, DE = σ·√(df/(df−2))).
3. Cuartos de línea = dos piernas de 0.5 stake (convención asiática).
4. Kelly exacto: maximización del crecimiento logarítmico esperado con los 5 resultados posibles.
5. Mercados con overround < 1.0 − 1e-12 se rechazan; si |overround − 1.0| ≤ 1e-12 se devuelve p = 1 / odds sin modificar (fair_odds = decimal_odds, margin_pct = 0.0).
6. Entradas inválidas → `pydantic.ValidationError`; fallos numéricos → `CoreMathError`; condiciones de negocio → stake 0 con cortacircuito.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Push = 0 en líneas enteras | Simple | EV sesgado en líneas enteras | Viola Constitución §2 (soporte exacto de push) |
| Kelly ignorando push | Simple | Sobre/infra-stake en cuartos | Inexacto |

#### Consecuencias
- **Positivas:** EV y stake exactos para todos los tipos de línea.
- **Negativas / costes:** Kelly de cuartos requiere búsqueda de raíz numérica.

#### Impacto en la Constitución
- Artículos afectados: §2. ¿Requiere enmienda? No.

#### Verificación
Casos T01–T12 y tests de invariantes de `specs/01-core-math.md`.

---

## ADR-0003 — Esquemas y aislamiento de configuración multi-liga

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 02)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/02-league-schemas.md`

#### Contexto
NBA (48 min), Euroliga (40 min) y NCAAB (40 min) requieren configuraciones independientes, estrictas y libres de estado compartido mutable, accesibles desde `adapters/` y `services/` sin invertir dependencias entre capas.

#### Decisión
1. Ubicar el paquete en `backend/leagues/` (`exceptions.py`, `schemas.py`, `loader.py`, `__init__.py`), evitando acoplamiento circular entre `adapters/` y `services/`.
2. Reutilizar directamente `STRICT`, `StakeLimits`, `DistributionFamily`, `DegreesOfFreedom` y `MarketType` de `backend.core_math`.
3. Separar `max_sigma_spread` y `max_sigma_total` por liga y exponer `max_sigma_for_market(market)`.
4. Declarar `StatsProvider` con `API_BASKETBALL = "api_basketball"` y `NBA_API = "nba_api"` para soportar ambos proveedores en Spec 03 sin reabrir Spec 02.
5. Loader YAML *fail-closed* basado exclusivamente en `yaml.SafeLoader`, con rechazo de anclas, alias, merge keys (`<<`), multi-documentos y claves no-string/duplicadas; cero caché global mutable; retorno de `MappingProxyType` y validación de unicidad cruzada entre ligas.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Ubicar `LeagueConfig` dentro de `adapters/` o `services/` | Menos carpetas | Inversión de dependencias entre capas | Acopla `services`↔`adapters` |
| Un único `max_sigma_league` | Un campo menos | Ignora la mayor varianza de Totales frente a Spreads | Calibración subóptima |
| Caché global mutable de configs | Micro-optimización | Riesgo de estado compartido y contaminación en tests | Viola Constitución §2 (aislamiento total) |

#### Consecuencias
- **Positivas:** aislamiento garantizado, límites constitucionales heredados de Spec 01 y soporte tipado para `api_basketball` y `nba_api`.
- **Negativas / costes:** lectura y validación desde disco en cada llamada al loader (coste despreciable para 3 archivos pequeños).

#### Impacto en la Constitución
- Artículos afectados: §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `T01–T08` y `E01–E26` de `specs/02-league-schemas.md`, más `mypy --strict backend/core_math backend/leagues`.
