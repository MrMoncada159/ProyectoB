"""Static immutable cross-provider catalog for the 30 official NBA franchises."""

from types import MappingProxyType

from backend.pipeline.contracts import CanonicalTeamEntry
from backend.pipeline.exceptions import CanonicalTeamNotFoundError

NBA_CANONICAL_TEAMS: tuple[CanonicalTeamEntry, ...] = (
    CanonicalTeamEntry(api_basketball_team_id="132", stats_nba_team_id="1610612737", tricode="ATL", espn_tricode="ATL", espn_team_id="1", canonical_name="Atlanta Hawks"),
    CanonicalTeamEntry(api_basketball_team_id="133", stats_nba_team_id="1610612738", tricode="BOS", espn_tricode="BOS", espn_team_id="2", canonical_name="Boston Celtics"),
    CanonicalTeamEntry(api_basketball_team_id="134", stats_nba_team_id="1610612751", tricode="BKN", espn_tricode="BKN", espn_team_id="17", canonical_name="Brooklyn Nets"),
    CanonicalTeamEntry(api_basketball_team_id="135", stats_nba_team_id="1610612766", tricode="CHA", espn_tricode="CHA", espn_team_id="30", canonical_name="Charlotte Hornets"),
    CanonicalTeamEntry(api_basketball_team_id="136", stats_nba_team_id="1610612741", tricode="CHI", espn_tricode="CHI", espn_team_id="4", canonical_name="Chicago Bulls"),
    CanonicalTeamEntry(api_basketball_team_id="137", stats_nba_team_id="1610612739", tricode="CLE", espn_tricode="CLE", espn_team_id="5", canonical_name="Cleveland Cavaliers"),
    CanonicalTeamEntry(api_basketball_team_id="138", stats_nba_team_id="1610612742", tricode="DAL", espn_tricode="DAL", espn_team_id="6", canonical_name="Dallas Mavericks"),
    CanonicalTeamEntry(api_basketball_team_id="139", stats_nba_team_id="1610612743", tricode="DEN", espn_tricode="DEN", espn_team_id="7", canonical_name="Denver Nuggets"),
    CanonicalTeamEntry(api_basketball_team_id="140", stats_nba_team_id="1610612765", tricode="DET", espn_tricode="DET", espn_team_id="8", canonical_name="Detroit Pistons"),
    CanonicalTeamEntry(api_basketball_team_id="141", stats_nba_team_id="1610612744", tricode="GSW", espn_tricode="GS", espn_team_id="9", canonical_name="Golden State Warriors"),
    CanonicalTeamEntry(api_basketball_team_id="142", stats_nba_team_id="1610612745", tricode="HOU", espn_tricode="HOU", espn_team_id="10", canonical_name="Houston Rockets"),
    CanonicalTeamEntry(api_basketball_team_id="143", stats_nba_team_id="1610612754", tricode="IND", espn_tricode="IND", espn_team_id="11", canonical_name="Indiana Pacers"),
    CanonicalTeamEntry(api_basketball_team_id="144", stats_nba_team_id="1610612746", tricode="LAC", espn_tricode="LAC", espn_team_id="12", canonical_name="Los Angeles Clippers"),
    CanonicalTeamEntry(api_basketball_team_id="145", stats_nba_team_id="1610612747", tricode="LAL", espn_tricode="LAL", espn_team_id="13", canonical_name="Los Angeles Lakers"),
    CanonicalTeamEntry(api_basketball_team_id="146", stats_nba_team_id="1610612763", tricode="MEM", espn_tricode="MEM", espn_team_id="29", canonical_name="Memphis Grizzlies"),
    CanonicalTeamEntry(api_basketball_team_id="147", stats_nba_team_id="1610612748", tricode="MIA", espn_tricode="MIA", espn_team_id="14", canonical_name="Miami Heat"),
    CanonicalTeamEntry(api_basketball_team_id="148", stats_nba_team_id="1610612749", tricode="MIL", espn_tricode="MIL", espn_team_id="15", canonical_name="Milwaukee Bucks"),
    CanonicalTeamEntry(api_basketball_team_id="149", stats_nba_team_id="1610612750", tricode="MIN", espn_tricode="MIN", espn_team_id="16", canonical_name="Minnesota Timberwolves"),
    CanonicalTeamEntry(api_basketball_team_id="150", stats_nba_team_id="1610612740", tricode="NOP", espn_tricode="NO", espn_team_id="3", canonical_name="New Orleans Pelicans"),
    CanonicalTeamEntry(api_basketball_team_id="151", stats_nba_team_id="1610612752", tricode="NYK", espn_tricode="NY", espn_team_id="18", canonical_name="New York Knicks"),
    CanonicalTeamEntry(api_basketball_team_id="152", stats_nba_team_id="1610612760", tricode="OKC", espn_tricode="OKC", espn_team_id="25", canonical_name="Oklahoma City Thunder"),
    CanonicalTeamEntry(api_basketball_team_id="153", stats_nba_team_id="1610612753", tricode="ORL", espn_tricode="ORL", espn_team_id="19", canonical_name="Orlando Magic"),
    CanonicalTeamEntry(api_basketball_team_id="154", stats_nba_team_id="1610612755", tricode="PHI", espn_tricode="PHI", espn_team_id="20", canonical_name="Philadelphia 76ers"),
    CanonicalTeamEntry(api_basketball_team_id="155", stats_nba_team_id="1610612756", tricode="PHX", espn_tricode="PHX", espn_team_id="21", canonical_name="Phoenix Suns"),
    CanonicalTeamEntry(api_basketball_team_id="156", stats_nba_team_id="1610612757", tricode="POR", espn_tricode="POR", espn_team_id="22", canonical_name="Portland Trail Blazers"),
    CanonicalTeamEntry(api_basketball_team_id="157", stats_nba_team_id="1610612758", tricode="SAC", espn_tricode="SAC", espn_team_id="23", canonical_name="Sacramento Kings"),
    CanonicalTeamEntry(api_basketball_team_id="158", stats_nba_team_id="1610612759", tricode="SAS", espn_tricode="SA", espn_team_id="24", canonical_name="San Antonio Spurs"),
    CanonicalTeamEntry(api_basketball_team_id="159", stats_nba_team_id="1610612761", tricode="TOR", espn_tricode="TOR", espn_team_id="28", canonical_name="Toronto Raptors"),
    CanonicalTeamEntry(api_basketball_team_id="160", stats_nba_team_id="1610612762", tricode="UTA", espn_tricode="UTAH", espn_team_id="26", canonical_name="Utah Jazz"),
    CanonicalTeamEntry(api_basketball_team_id="161", stats_nba_team_id="1610612764", tricode="WAS", espn_tricode="WSH", espn_team_id="27", canonical_name="Washington Wizards"),
)

_BY_STATS_ID: MappingProxyType[str, CanonicalTeamEntry] = MappingProxyType(
    {entry.stats_nba_team_id: entry for entry in NBA_CANONICAL_TEAMS}
)
_BY_API_BASKETBALL_ID: MappingProxyType[str, CanonicalTeamEntry] = MappingProxyType(
    {entry.api_basketball_team_id: entry for entry in NBA_CANONICAL_TEAMS}
)
_BY_TRICODE: MappingProxyType[str, CanonicalTeamEntry] = MappingProxyType(
    {entry.tricode: entry for entry in NBA_CANONICAL_TEAMS}
)
_BY_ESPN_TRICODE: MappingProxyType[str, CanonicalTeamEntry] = MappingProxyType(
    {entry.espn_tricode: entry for entry in NBA_CANONICAL_TEAMS}
)
_BY_ESPN_TEAM_ID: MappingProxyType[str, CanonicalTeamEntry] = MappingProxyType(
    {entry.espn_team_id: entry for entry in NBA_CANONICAL_TEAMS}
)


def resolve_nba_by_stats_id(team_id: str) -> CanonicalTeamEntry:
    """Resolve an official NBA franchise by stats.nba.com TEAM_ID."""
    key = team_id.strip()
    entry = _BY_STATS_ID.get(key)
    if entry is None:
        raise CanonicalTeamNotFoundError(f"Unknown stats.nba.com TEAM_ID: {team_id!r}")
    return entry


def resolve_nba_by_api_basketball_id(team_id: str) -> CanonicalTeamEntry:
    """Resolve an official NBA franchise by API-Basketball team.id."""
    key = team_id.strip()
    entry = _BY_API_BASKETBALL_ID.get(key)
    if entry is None:
        raise CanonicalTeamNotFoundError(f"Unknown API-Basketball NBA team.id: {team_id!r}")
    return entry


def resolve_nba_by_tricode(tricode: str) -> CanonicalTeamEntry:
    """Resolve an official NBA franchise by 3-letter uppercase tricode."""
    key = tricode.strip().upper()
    entry = _BY_TRICODE.get(key)
    if entry is None:
        raise CanonicalTeamNotFoundError(f"Unknown NBA tricode: {tricode!r}")
    return entry


def resolve_nba_by_espn_tricode(tricode: str) -> CanonicalTeamEntry:
    """Resolve an official NBA franchise by ESPN scoreboard/team abbreviation."""
    key = tricode.strip().upper()
    entry = _BY_ESPN_TRICODE.get(key)
    if entry is None:
        raise CanonicalTeamNotFoundError(f"Unknown ESPN NBA abbreviation: {tricode!r}")
    return entry


def resolve_nba_by_espn_team_id(espn_team_id: str) -> CanonicalTeamEntry:
    """Resolve an official NBA franchise by ESPN numeric team id ('1'..'30')."""
    key = espn_team_id.strip()
    entry = _BY_ESPN_TEAM_ID.get(key)
    if entry is None:
        raise CanonicalTeamNotFoundError(f"Unknown ESPN NBA team id: {espn_team_id!r}")
    return entry


__all__ = [
    "NBA_CANONICAL_TEAMS",
    "resolve_nba_by_api_basketball_id",
    "resolve_nba_by_espn_team_id",
    "resolve_nba_by_espn_tricode",
    "resolve_nba_by_stats_id",
    "resolve_nba_by_tricode",
]
