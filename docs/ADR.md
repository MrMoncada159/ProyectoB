# Registro de Decisiones de Arquitectura (ADR)

> Toda decisión significativa (librerías, convenciones matemáticas, esquemas, proveedores externos, stack) se registra aquí **antes** de implementarse.
> Una ADR `Aceptada` es inmutable: para cambiarla se crea una nueva ADR que la reemplace y se marca la anterior como `Reemplazada por ADR-XXXX`.
> Ninguna ADR puede contradecir `constitution.md`; si lo requiere, primero se enmienda la Constitución con aprobación explícita del usuario.

## Índice

| ID | Título | Estado | Fecha | Spec |
|---|---|---|---|---|
| ADR-0001 | Adopción de la Constitución y del flujo SDD | Aceptada | 2026-12-20 | — |
| ADR-0002 | Convenciones matemáticas de Core Math | Aceptada | 2026-12-20 | 01 |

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
