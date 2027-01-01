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
                "loyola chi ramblers": "loyola chicago ramblers",
                "gw revolutionaries": "george washington revolutionaries",
                "arkansas little rock trojans": "little rock trojans",
                "tenn martin skyhawks": "ut martin skyhawks",
                "appalachian state mountaineers": "app state mountaineers",
                "sam houston state bearkats": "sam houston bearkats",
                "florida international golden panthers": "florida international panthers",
                "long beach state 49ers": "long beach state beach",
                "cal baptist lancers": "california baptist lancers",
                "liu sharks": "long island university sharks",
                "liu": "long island university sharks",
                "texas a m cc islanders": "texas a m corpus christi islanders",
                "texas a m cc": "texas a m corpus christi islanders",
            }
        ),
    }
)

_NCAAB_DIRECT_EXPANSIONS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "csu": ("cal", "state"),
        "se": ("southeast",),
        "sw": ("southwest",),
        "ne": ("northeast",),
        "nw": ("northwest",),
        "mt": ("mount",),
        "intl": ("international",),
        "miss": ("mississippi",),
        "pennsylvania": ("penn",),
    }
)

_NCAAB_LEADING_DIRECTIONALS: Mapping[str, str] = MappingProxyType(
    {
        "n": "northern",
        "s": "southern",
        "e": "eastern",
        "w": "western",
    }
)

_NCAAB_SAINT_PREFIXES: frozenset[str] = frozenset({"mt", "mount", "saint"})


def _fold_team_text(raw: str) -> str:
    decomposed = unicodedata.normalize("NFKD", raw)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = _NON_ALNUM_RE.sub(" ", ascii_only.lower())
    return " ".join(cleaned.split())


def _normalize_ncaab_tokens(folded: str) -> str:
    tokens = folded.split()
    if not tokens:
        return folded

    merged: list[str] = []
    idx = 0
    while idx < len(tokens):
        if idx + 1 < len(tokens) and tokens[idx] == "int" and tokens[idx + 1] == "l":
            merged.append("international")
            idx += 2
        else:
            merged.append(tokens[idx])
            idx += 1

    expanded: list[str] = []
    n_merged = len(merged)
    for pos, tok in enumerate(merged):
        prev_tok = merged[pos - 1] if pos > 0 else ""
        if pos == 0 and n_merged >= 3 and tok in _NCAAB_LEADING_DIRECTIONALS:
            expanded.append(_NCAAB_LEADING_DIRECTIONALS[tok])
        elif tok in _NCAAB_DIRECT_EXPANSIONS:
            expanded.extend(_NCAAB_DIRECT_EXPANSIONS[tok])
        elif tok == "st" and pos > 0 and prev_tok not in _NCAAB_SAINT_PREFIXES:
            expanded.append("state")
        else:
            expanded.append(tok)
    return " ".join(expanded)


def _build_league_alias_table(
    league_id: LeagueId,
    extra_aliases: Mapping[str, str] | None,
) -> dict[str, str]:
    table: dict[str, str] = {}
    is_ncaab = league_id is LeagueId.NCAAB
    sources: list[Mapping[str, str]] = [DEFAULT_TEAM_ALIASES[league_id]]
    if extra_aliases is not None:
        sources.append(extra_aliases)
    for mapping in sources:
        for src, dst in mapping.items():
            folded_src = _fold_team_text(src)
            folded_dst = _fold_team_text(dst)
            if is_ncaab:
                norm_dst = _normalize_ncaab_tokens(folded_dst)
                table[folded_src] = norm_dst
                table[_normalize_ncaab_tokens(folded_src)] = norm_dst
            else:
                table[folded_src] = folded_dst
    return table


def _normalize_with_table(
    raw: str,
    league_id: LeagueId,
    table: Mapping[str, str],
) -> str:
    folded = _fold_team_text(raw)
    if league_id is not LeagueId.NCAAB:
        return table.get(folded, folded)
    if folded in table:
        return table[folded]
    token_norm = _normalize_ncaab_tokens(folded)
    return table.get(token_norm, token_norm)


def normalize_team_name(
    name: str,
    league_id: LeagueId,
    aliases: Mapping[str, str] | None = None,
) -> str:
    """Normalize a team name deterministically via NFKD folding and explicit league aliases."""
    table = _build_league_alias_table(league_id, aliases)
    return _normalize_with_table(name, league_id, table)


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
        return _normalize_with_table(raw, league_id, alias_table)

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
