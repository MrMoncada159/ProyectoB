"""Static immutable catalog of the 30 NBA arenas and causal travel metrics."""

from collections.abc import Sequence
from dataclasses import dataclass
import math
from types import MappingProxyType

from pydantic import BaseModel, Field

from backend.core_math import STRICT
from backend.leagues import LeagueId

EARTH_RADIUS_KM = 6371.0088
TRAVEL_KM_CAP = 5000.0
TZ_SHIFT_CAP = 3.0
ALTITUDE_HIGH_M = 1200.0
ALTITUDE_LOW_REF_M = 1000.0
ROAD_TRIP_CAP = 6


class ArenaInfo(BaseModel):
    """Immutable physical coordinates and standard timezone for one NBA arena."""

    model_config = STRICT

    api_basketball_team_id: str = Field(min_length=1, max_length=16)
    tricode: str = Field(pattern=r"^[A-Z]{3}$")
    arena_name: str = Field(min_length=1, max_length=80)
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    altitude_m: float = Field(ge=-100.0, le=5000.0)
    utc_offset_std: int = Field(ge=-12, le=14)


_NBA_ARENA_TUPLES: tuple[ArenaInfo, ...] = (
    ArenaInfo(api_basketball_team_id="132", tricode="ATL", arena_name="State Farm Arena", latitude=33.7573, longitude=-84.3963, altitude_m=320.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="133", tricode="BOS", arena_name="TD Garden", latitude=42.3662, longitude=-71.0621, altitude_m=10.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="134", tricode="BKN", arena_name="Barclays Center", latitude=40.6826, longitude=-73.9754, altitude_m=12.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="135", tricode="CHA", arena_name="Spectrum Center", latitude=35.2251, longitude=-80.8392, altitude_m=229.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="136", tricode="CHI", arena_name="United Center", latitude=41.8807, longitude=-87.6742, altitude_m=182.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="137", tricode="CLE", arena_name="Rocket Arena", latitude=41.4965, longitude=-81.6882, altitude_m=200.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="138", tricode="DAL", arena_name="American Airlines Center", latitude=32.7905, longitude=-96.8103, altitude_m=131.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="139", tricode="DEN", arena_name="Ball Arena", latitude=39.7487, longitude=-105.0077, altitude_m=1609.0, utc_offset_std=-7),
    ArenaInfo(api_basketball_team_id="140", tricode="DET", arena_name="Little Caesars Arena", latitude=42.3411, longitude=-83.0553, altitude_m=183.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="141", tricode="GSW", arena_name="Chase Center", latitude=37.7680, longitude=-122.3877, altitude_m=5.0, utc_offset_std=-8),
    ArenaInfo(api_basketball_team_id="142", tricode="HOU", arena_name="Toyota Center", latitude=29.7508, longitude=-95.3621, altitude_m=15.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="143", tricode="IND", arena_name="Gainbridge Fieldhouse", latitude=39.7640, longitude=-86.1555, altitude_m=218.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="144", tricode="LAC", arena_name="Intuit Dome", latitude=33.9442, longitude=-118.3425, altitude_m=37.0, utc_offset_std=-8),
    ArenaInfo(api_basketball_team_id="145", tricode="LAL", arena_name="Crypto.com Arena", latitude=34.0430, longitude=-118.2673, altitude_m=91.0, utc_offset_std=-8),
    ArenaInfo(api_basketball_team_id="146", tricode="MEM", arena_name="FedExForum", latitude=35.1382, longitude=-90.0506, altitude_m=102.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="147", tricode="MIA", arena_name="Kaseya Center", latitude=25.7814, longitude=-80.1870, altitude_m=3.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="148", tricode="MIL", arena_name="Fiserv Forum", latitude=43.0451, longitude=-87.9173, altitude_m=182.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="149", tricode="MIN", arena_name="Target Center", latitude=44.9795, longitude=-93.2761, altitude_m=253.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="150", tricode="NOP", arena_name="Smoothie King Center", latitude=29.9490, longitude=-90.0821, altitude_m=2.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="151", tricode="NYK", arena_name="Madison Square Garden", latitude=40.7505, longitude=-73.9934, altitude_m=11.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="152", tricode="OKC", arena_name="Paycom Center", latitude=35.4634, longitude=-97.5151, altitude_m=366.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="153", tricode="ORL", arena_name="Kia Center", latitude=28.5392, longitude=-81.3839, altitude_m=29.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="154", tricode="PHI", arena_name="Xfinity Mobile Arena", latitude=39.9012, longitude=-75.1720, altitude_m=12.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="155", tricode="PHX", arena_name="Footprint Center", latitude=33.4457, longitude=-112.0712, altitude_m=331.0, utc_offset_std=-7),
    ArenaInfo(api_basketball_team_id="156", tricode="POR", arena_name="Moda Center", latitude=45.5316, longitude=-122.6668, altitude_m=15.0, utc_offset_std=-8),
    ArenaInfo(api_basketball_team_id="157", tricode="SAC", arena_name="Golden 1 Center", latitude=38.5802, longitude=-121.4997, altitude_m=9.0, utc_offset_std=-8),
    ArenaInfo(api_basketball_team_id="158", tricode="SAS", arena_name="Frost Bank Center", latitude=29.4270, longitude=-98.4375, altitude_m=198.0, utc_offset_std=-6),
    ArenaInfo(api_basketball_team_id="159", tricode="TOR", arena_name="Scotiabank Arena", latitude=43.6435, longitude=-79.3791, altitude_m=76.0, utc_offset_std=-5),
    ArenaInfo(api_basketball_team_id="160", tricode="UTA", arena_name="Delta Center", latitude=40.7683, longitude=-111.9011, altitude_m=1288.0, utc_offset_std=-7),
    ArenaInfo(api_basketball_team_id="161", tricode="WAS", arena_name="Capital One Arena", latitude=38.8981, longitude=-77.0209, altitude_m=8.0, utc_offset_std=-5),
)

NBA_ARENAS: MappingProxyType[str, ArenaInfo] = MappingProxyType(
    {arena.api_basketball_team_id: arena for arena in _NBA_ARENA_TUPLES}
)


@dataclass(frozen=True, slots=True)
class TeamTravelMetrics:
    """Causal travel distance, timezone delta, and consecutive away road-trip length."""

    travel_km: float
    abs_tz_shift: float
    road_trip_length: int


@dataclass(frozen=True, slots=True)
class MatchupTravelContext:
    """Causal geographic fatigue and altitude flags for one matchup."""

    home: TeamTravelMetrics
    away: TeamTravelMetrics
    away_at_altitude: bool
    altitude_game: bool


def get_nba_arena(team_id: str) -> ArenaInfo | None:
    """Return immutable ArenaInfo for a canonical NBA team id, or None if unknown."""
    return NBA_ARENAS.get(team_id.strip())


def haversine_km(origin: ArenaInfo, destination: ArenaInfo) -> float:
    """Compute great-circle Haversine distance in kilometers between two arenas."""
    if origin.latitude == destination.latitude and origin.longitude == destination.longitude:
        return 0.0
    lat1 = math.radians(origin.latitude)
    lat2 = math.radians(destination.latitude)
    d_lat = math.radians(destination.latitude - origin.latitude)
    d_lon = math.radians(destination.longitude - origin.longitude)
    sin_dlat = math.sin(0.5 * d_lat)
    sin_dlon = math.sin(0.5 * d_lon)
    h = sin_dlat * sin_dlat + math.cos(lat1) * math.cos(lat2) * sin_dlon * sin_dlon
    h_clamped = min(1.0, max(0.0, h))
    return 2.0 * EARTH_RADIUS_KM * math.asin(math.sqrt(h_clamped))


def _road_trip_length(prev_games: Sequence[tuple[str, bool, bool]]) -> int:
    streak = 0
    for _, team_was_home, _ in reversed(prev_games):
        if team_was_home:
            break
        streak += 1
        if streak >= ROAD_TRIP_CAP:
            return ROAD_TRIP_CAP
    return streak


def _prev_arena(prev_games: Sequence[tuple[str, bool, bool]]) -> ArenaInfo | None:
    if not prev_games:
        return None
    last_home_team_id, _, last_is_neutral = prev_games[-1]
    if last_is_neutral:
        return None
    return get_nba_arena(last_home_team_id)


def _pair_distance_and_tz(
    arena_prev: ArenaInfo | None,
    arena_target: ArenaInfo | None,
) -> tuple[float, float]:
    if arena_prev is None or arena_target is None:
        return 0.0, 0.0
    dist = min(TRAVEL_KM_CAP, haversine_km(arena_prev, arena_target))
    tz_shift = min(
        TZ_SHIFT_CAP,
        float(abs(arena_target.utc_offset_std - arena_prev.utc_offset_std)),
    )
    return dist, tz_shift


def compute_travel_context(
    *,
    league_id: LeagueId,
    home_team_id: str,
    away_team_id: str,
    is_neutral_site: bool,
    home_prev_games: Sequence[tuple[str, bool, bool]],
    away_prev_games: Sequence[tuple[str, bool, bool]],
) -> MatchupTravelContext:
    """Compute causal travel, timezone, altitude, and road-trip features.

    Each entry in ``*_prev_games`` is ``(prev_home_team_id, team_was_home, prev_is_neutral_site)``
    sorted chronologically ascending so the last element is the most recent completed game.
    """
    home_road = _road_trip_length(home_prev_games)
    away_road = _road_trip_length(away_prev_games)

    if league_id is not LeagueId.NBA or is_neutral_site:
        return MatchupTravelContext(
            home=TeamTravelMetrics(
                travel_km=0.0, abs_tz_shift=0.0, road_trip_length=home_road
            ),
            away=TeamTravelMetrics(
                travel_km=0.0, abs_tz_shift=0.0, road_trip_length=away_road
            ),
            away_at_altitude=False,
            altitude_game=False,
        )

    arena_target = get_nba_arena(home_team_id)
    home_prev_arena = _prev_arena(home_prev_games)
    away_prev_arena = _prev_arena(away_prev_games)

    home_km, home_tz = _pair_distance_and_tz(home_prev_arena, arena_target)
    away_km, away_tz = _pair_distance_and_tz(away_prev_arena, arena_target)

    altitude_game = arena_target is not None and arena_target.altitude_m >= ALTITUDE_HIGH_M
    away_ref_arena = (
        away_prev_arena if away_prev_arena is not None else get_nba_arena(away_team_id)
    )
    away_at_altitude = (
        altitude_game
        and away_ref_arena is not None
        and away_ref_arena.altitude_m < ALTITUDE_LOW_REF_M
    )

    return MatchupTravelContext(
        home=TeamTravelMetrics(
            travel_km=home_km, abs_tz_shift=home_tz, road_trip_length=home_road
        ),
        away=TeamTravelMetrics(
            travel_km=away_km, abs_tz_shift=away_tz, road_trip_length=away_road
        ),
        away_at_altitude=away_at_altitude,
        altitude_game=altitude_game,
    )


__all__ = [
    "ALTITUDE_HIGH_M",
    "ALTITUDE_LOW_REF_M",
    "ArenaInfo",
    "EARTH_RADIUS_KM",
    "MatchupTravelContext",
    "NBA_ARENAS",
    "ROAD_TRIP_CAP",
    "TRAVEL_KM_CAP",
    "TZ_SHIFT_CAP",
    "TeamTravelMetrics",
    "compute_travel_context",
    "get_nba_arena",
    "haversine_km",
]
