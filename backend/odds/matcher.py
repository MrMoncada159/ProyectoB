"""Deterministic league-isolated matching between odds events and stats games."""

from collections.abc import Mapping, Sequence
from datetime import timedelta
import re
from types import MappingProxyType
import unicodedata

from backend.adapters.exceptions import AdapterValidationError, LeagueIsolationError
from backend.adapters.stats_contracts import GameRecord
from backend.leagues import LeagueConfig, LeagueId
from backend.odds.contracts import (
    DEFAULT_MAX_TIPOFF_DIFF,
    MatchBatchResult,
    MatchedGameOdds,
    NormalizedOddsEvent,
    OddsWarning,
    OddsWarningCode,
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

DEFAULT_TEAM_ALIASES: Mapping[LeagueId, Mapping[str, str]] = MappingProxyType(
    {
        LeagueId.NBA: MappingProxyType(
            {
                "la clippers": "los angeles clippers",
                "la lakers": "los angeles lakers",
                "ny knicks": "new york knicks",
                "gs warriors": "golden state warriors",
                "no pelicans": "new orleans pelicans",
                "okc thunder": "oklahoma city thunder",
            }
        ),
        LeagueId.EUROLEAGUE: MappingProxyType(
            {
                "real madrid baloncesto": "real madrid",
                "fc barcelona basquet": "fc barcelona",
                "fenerbahce beko": "fenerbahce",
                "fenerbahce beko istanbul": "fenerbahce",
                "fenerbahce istanbul": "fenerbahce",
                "olympiacos piraeus": "olympiacos",
                "zalgiris kaunas": "zalgiris",
                "anadolu efes istanbul": "anadolu efes",
                "panathinaikos aktor athens": "panathinaikos",
            }
        ),
        LeagueId.NCAAB: MappingProxyType(
            {
                "uconn huskies": "connecticut huskies",
                "uconn": "connecticut huskies",
                "unc tar heels": "north carolina tar heels",
                "smu mustangs": "southern methodist mustangs",
            }
        ),
    }
)


def _fold_team_text(raw: str) -> str:
    decomposed = unicodedata.normalize("NFKD", raw)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = _NON_ALNUM_RE.sub(" ", ascii_only.lower())
    return " ".join(cleaned.split())


def _build_league_alias_table(
    league_id: LeagueId,
    extra_aliases: Mapping[str, str] | None,
) -> dict[str, str]:
    table: dict[str, str] = {}
    for src, dst in DEFAULT_TEAM_ALIASES[league_id].items():
        table[_fold_team_text(src)] = _fold_team_text(dst)
    if extra_aliases is not None:
        for src, dst in extra_aliases.items():
            table[_fold_team_text(src)] = _fold_team_text(dst)
    return table


def normalize_team_name(
    name: str,
    league_id: LeagueId,
    aliases: Mapping[str, str] | None = None,
) -> str:
    """Normalize a team name deterministically via NFKD folding and explicit league aliases."""
    folded = _fold_team_text(name)
    table = _build_league_alias_table(league_id, aliases)
    return table.get(folded, folded)


def match_odds_events_to_games(
    *,
    league_config: LeagueConfig,
    odds_events: Sequence[NormalizedOddsEvent],
    candidate_games: Sequence[GameRecord],
    team_aliases: Mapping[str, str] | None = None,
    max_tipoff_diff: timedelta = DEFAULT_MAX_TIPOFF_DIFF,
) -> MatchBatchResult:
    """Match odds events 1-to-1 to games strictly within one league and time window."""
    if max_tipoff_diff < timedelta(0):
        raise AdapterValidationError(
            f"max_tipoff_diff must be >= 0, got {max_tipoff_diff!r}"
        )

    league_id = league_config.league_id
    for event in odds_events:
        if (
            event.league_id is not league_id
            or event.sport_key != league_config.odds_api_sport_key
        ):
            raise LeagueIsolationError(
                f"Odds event {event.odds_event_id} belongs to "
                f"{event.league_id.value}/{event.sport_key}, expected "
                f"{league_id.value}/{league_config.odds_api_sport_key}"
            )
    for game in candidate_games:
        if game.league_id is not league_id:
            raise LeagueIsolationError(
                f"Game {game.game_id} belongs to {game.league_id.value}, "
                f"expected {league_id.value}"
            )

    alias_table = _build_league_alias_table(league_id, team_aliases)

    def _norm(raw: str) -> str:
        folded = _fold_team_text(raw)
        return alias_table.get(folded, folded)

    normalized_games = [
        (game, _norm(game.home_team_name), _norm(game.away_team_name))
        for game in candidate_games
    ]

    event_candidates: dict[int, list[GameRecord]] = {}
    game_to_events: dict[str, list[int]] = {}

    for idx, event in enumerate(odds_events):
        ev_home = _norm(event.home_team)
        ev_away = _norm(event.away_team)
        hits = [
            game
            for game, g_home, g_away in normalized_games
            if abs(event.commence_time_utc - game.tipoff_utc) <= max_tipoff_diff
            and ev_home == g_home
            and ev_away == g_away
        ]
        event_candidates[idx] = hits
        if len(hits) == 1:
            game_to_events.setdefault(hits[0].game_id, []).append(idx)

    ambiguous_indices: set[int] = set()
    for idxs in game_to_events.values():
        if len(idxs) > 1:
            ambiguous_indices.update(idxs)

    matched: list[MatchedGameOdds] = []
    unmatched: list[NormalizedOddsEvent] = []
    ambiguous: list[NormalizedOddsEvent] = []
    warnings: list[OddsWarning] = []

    for idx, event in enumerate(odds_events):
        hits = event_candidates[idx]
        if not hits:
            unmatched.append(event)
            warnings.append(
                OddsWarning(
                    code=OddsWarningCode.UNMATCHED_ODDS_EVENT,
                    message=(
                        f"No matching {league_id.value} game for odds event "
                        f"{event.odds_event_id} ({event.home_team} vs {event.away_team})"
                    )[:500],
                )
            )
        elif len(hits) > 1 or idx in ambiguous_indices:
            ambiguous.append(event)
            warnings.append(
                OddsWarning(
                    code=OddsWarningCode.AMBIGUOUS_GAME_MATCH,
                    message=(
                        f"Ambiguous match discarded for {league_id.value} odds event "
                        f"{event.odds_event_id} ({event.home_team} vs {event.away_team})"
                    )[:500],
                )
            )
        else:
            matched.append(
                MatchedGameOdds(
                    league_id=league_id,
                    game=hits[0],
                    odds_event=event,
                )
            )

    return MatchBatchResult(
        league_id=league_id,
        matched=tuple(matched),
        unmatched_events=tuple(unmatched),
        ambiguous_events=tuple(ambiguous),
        warnings=tuple(warnings),
    )


__all__ = [
    "DEFAULT_TEAM_ALIASES",
    "match_odds_events_to_games",
    "normalize_team_name",
]
