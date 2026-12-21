# TASKS 04 — Odds Client, De-vigging, Matching & Closing Line Snapshots (`backend/odds/`)

| Campo | Valor |
|---|---|
| ID | `04-odds-client-tasks` |
| Spec asociada | `specs/04-odds-client.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/04-odds-client-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-21 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 04` y `APROBADAS TASKS 04`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-04.1 — Excepciones de dominio y contratos Pydantic v2 `STRICT`**
  - **Archivos:** `backend/odds/exceptions.py`, `backend/odds/contracts.py`.
  - **Acción:** Crear `backend/odds/exceptions.py` (sin `pass`, re-exportando excepciones compartidas de `backend.adapters.exceptions`) y `backend/odds/contracts.py` con constantes, enums (`OddsApiMarketKey`, `OddsWarningCode`, `ReferenceSource`), los 10 contratos `STRICT` (`OddsWarning`, `OddsResult[T]`, `BookmakerMarketQuote`, `BestSideOffer`, `MarketConsensus`, `NormalizedOddsEvent`, `MatchedGameOdds`, `MatchBatchResult`, `OddsSnapshotRecord`, `ClosingLineSnapshot`) con sus validadores y el protocolo `OddsClient`.
  - **Trazabilidad:** Spec 04 §2, §5, §7.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/odds/exceptions.py backend/odds/contracts.py` termina con código `0`.

- [x] **TASK-04.2 — Normalizador The Odds API v4, validación estricta y de-vigging (`normalizer.py`)**
  - **Archivos:** `backend/odds/normalizer.py`.
  - **Acción:** Implementar `normalize_league_odds_payload` y `normalize_event_odds_payload` soportando `spreads`, `totals`, `alternate_spreads` y `alternate_totals`, rechazando `sport_key` ajeno, timestamps faltantes, cuotas `<= 1.0`/`NaN`/americanas, lados incompletos, líneas no múltiplos de `0.25` y `overround < 1.0 - 1e-12` (D5); delegar de-vigging exclusivamente en `backend.core_math.devig`; construir `MarketConsensus` (*sharp* prioritario vs consenso con `SHARP_BOOKMAKER_UNAVAILABLE` + `best_side_a/b`) y sanitizar `raw_market_json` con `SecretRedactor`.
  - **Trazabilidad:** Constitución §2; Spec 04 §5.1, §5.2, §12 (Q2, Q3).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/odds/normalizer.py` termina con código `0`.

- [x] **TASK-04.3 — `TheOddsApiClient`, `MockOddsClient` y fábrica `build_odds_client`**
  - **Archivos:** `backend/odds/client.py`, `backend/odds/mock_client.py`.
  - **Acción:** Implementar `TheOddsApiClient` reutilizando `ResilientHttpClient` (`ExternalProvider.ODDS_API`, `DAILY_ODDS_API_LIMIT=50`, `regions="eu,us"`, endpoints `/odds` y `/events/{id}/odds`, `SecretRedactingFilter` sobre `"backend.odds"`), `MockOddsClient` determinista sobre `tests/fixtures/odds/` reutilizando `normalizer.py`, y `build_odds_client` (lanzando `SecretConfigurationError` si `mock_mode=False` y falta `ODDS_API_KEY`, cero fallback a mock).
  - **Trazabilidad:** Constitución §4; Spec 04 §4.1, §4.2, §12 (Q1, Q6, Q7).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/odds/client.py backend/odds/mock_client.py` termina con código `0`.

- [x] **TASK-04.4 — Emparejamiento determinista partido ↔ cuota sin fuzzy matching (`matcher.py`)**
  - **Archivos:** `backend/odds/matcher.py`.
  - **Acción:** Implementar `DEFAULT_TEAM_ALIASES` por `LeagueId`, `normalize_team_name` (Unicode `NFKD` sin diacríticos, minúsculas, puntuación y alias explícitos) y `match_odds_events_to_games` (cerrojo `LeagueIsolationError`, ventana `±2 h`, orden estricto Home/Away, descarte de ambigüedades `1→N` y `N→1` con `AMBIGUOUS_GAME_MATCH` y no emparejados con `UNMATCHED_ODDS_EVENT`).
  - **Trazabilidad:** Constitución §0, §2; Spec 04 §6.1, §12 (Q4).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/odds/matcher.py` termina con código `0`.

- [x] **TASK-04.5 — `OddsSnapshotRepository`, línea de cierre CLV y API pública (`repository.py`, `__init__.py`)**
  - **Archivos:** `backend/odds/repository.py`, `backend/odds/__init__.py`.
  - **Acción:** Implementar tabla SQLite `odds_snapshots` sobre `connect_sqlite` (WAL, `format_utc_iso` de 27 chars), `snapshots_from_matched_game`, `save_snapshots` (`LeagueIsolationError`, append-only `INSERT OR IGNORE`), lecturas con doble cerrojo `as_of_utc` (`list_snapshots`, `get_latest_market_snapshots`, `get_snapshot_by_id` lanzando `DataLeakageError`), `capture_closing_line` y `get_closing_line` (`as_of_utc >= tipoff_utc`, ventana `30 min`, congelación idempotente `is_closing = 1`), y exportar API pública en `backend/odds/__init__.py` con `__all__`.
  - **Trazabilidad:** Constitución §2, §4; Spec 04 §6.2, §6.3, §7, §12 (Q5).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/odds` termina con código `0`.

- [x] **TASK-04.6 — Fixtures deterministas multi-liga (`tests/fixtures/odds/`)**
  - **Archivos:** `tests/fixtures/odds/{nba,euroleague,ncaab}/{odds.json,alternate_odds.json}`.
  - **Acción:** Crear los 6 archivos JSON en formato real The Odds API v4 (Pinnacle + casas blandas, líneas medias, enteras, cuartos y alternativas, diacríticos Euroliga y alias NBA/NCAAB alineados con `tests/fixtures/stats/`).
  - **Trazabilidad:** Constitución §4; Spec 04 §2, §9 (`T01`, `T07`).
  - **Verificación:** Script inline en `.venv` carga y normaliza los 6 fixtures con `MockOddsClient` en las 3 ligas terminando con código `0`.

- [x] **TASK-04.7 — Suite completa de tests (`tests/test_odds_client.py`)**
  - **Archivos:** `tests/test_odds_client.py`.
  - **Acción:** Implementar fixture `autouse` bloqueando `socket.socket`, escenarios `T01–T08` (incluyendo llamada nº 51 bloqueada, CLV inmutable, `429`/`503`, diacríticos/alias y escáner estático AST/texto `T08`), los 24 casos borde `E01–E24` y pruebas de ramas defensivas para superar ≥ 85 % en líneas y ramas.
  - **Trazabilidad:** Spec 04 §8, §9, §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_odds_client.py -v` 100 % verde y sin warnings.

- [x] **TASK-04.8 — Puerta DoD, cierre en `ROADMAP.md` y commit de Spec 04**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/04-odds-client-tasks.md` (solo si los 7 comandos pasan con código `0`).
  - **Acción:**
    1. `.\.venv\Scripts\pytest.exe -v`
    2. `.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85`
    3. `.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90`
    4. `.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85`
    5. `.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90`
    6. `.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95`
    7. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds`
    8. Actualizar `specs/ROADMAP.md` marcando `04-odds-client.md` como `[x] Completada`, hacer commit de Spec 04 y reportar salidas reales + `git log -6 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 04 §11; `specs/ROADMAP.md` §04.
  - **Verificación:** Los 7 comandos terminan con código `0`, sin warnings y cumpliendo todos los umbrales de cobertura y tipado.

---

## Kill Switch de ejecución
Si cualquier test falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Spec 01, Spec 02, Spec 03, Spec 03b o Spec 04, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
