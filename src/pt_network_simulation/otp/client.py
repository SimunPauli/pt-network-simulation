import requests
from requests.exceptions import Timeout, RequestException
import json
import threading
import textwrap
import pandas as pd
import numpy as np
from typing import Optional, Any
from .parser import json_to_df

# Transit modes queried when the caller gives no modes_json
DEFAULT_TRANSIT_MODES = ("SUBWAY", "BUS", "TRAM", "RAIL", "S_TRAIN")

# Non-transit OTP leg modes (OTP's Mode enum)
STREET_MODES = {"WALK", "BICYCLE", "CAR", "CARPOOL"}

# Per-thread trace ID (e.g. "trip_id=123"), sent as X-Correlation-ID so OTP's log lines name their trip.
# Requires server.traceParameters in router-config.json.
trace = threading.local()

def get_response(url, query, variables, timeout=60):
	trace_id = getattr(trace, "id", None)
	try:
		response = requests.post(
			url,
			json={
				"query": query,
				"variables": variables
			},
			headers={"X-Correlation-ID": trace_id} if trace_id else None,
			timeout=timeout
		)
	except Timeout as exc:
		raise TimeoutError(f"OTP request timed out after {timeout} seconds.") from exc
	except RequestException as exc:
		raise ConnectionError(f"OTP request failed: {exc}") from exc
	if response.status_code != 200:
		raise Exception(response.text)
	# Parsed once here; callers get the dict
	response_data = response.json()
	if "errors" in response_data:
		raise Exception(response_data["errors"])
	return response_data


# If user want
def print_for_graphiql(query, variables):
	query_clean = textwrap.dedent(query).strip()
	variables_clean = json.dumps(variables, indent=2)

	print("GRAPHQL QUERY:")
	print("```graphql")
	print(query_clean)
	print("```")

	print("\nQUERY VARIABLES:")
	print("```json")
	print(variables_clean)
	print("```")


# OTP PlanLocationInput values for a query's origin/destination
def coordinate_location(lat: float, lon: float) -> dict:
	return {"coordinate": {"latitude": lat, "longitude": lon}}


def stop_location(stop_id: str) -> dict:
	return {"stopLocation": {"stopLocationId": stop_id}}


def graphql_json_request(
		origin: dict,
		destination: dict,
		depart_dt: Optional[pd.Timestamp] = None,
		arrive_dt: Optional[pd.Timestamp] = None,
		access_mode: Optional[Any] = None,
		egress_mode: Optional[Any] = None,
		transit_reluctances: Optional[dict] = None,
		walk_reluctance: float = 2,
		car_reluctance: float = 2,
		wait_reluctance: Optional[float] = None,
		transfer_cost: Optional[int] = None,
		direct_only: bool = False,
		transit_only: bool = False,
		search_window: str = "PT30M",
		url: str = "http://localhost:8080/otp/gtfs/v1",
		modes_json: Optional[list] = None,
		route_short_name_json: Optional[list] = None,
		via_stopids: Optional[list] = None,
		exclude_stopids: Optional[list] = None,
		exclude_tripids: Optional[list] = None,
		exclude_routeids: Optional[list] = None,
		before: Optional[str] = None,
		last: Optional[int] = None,
		after: Optional[str] = None,
		first: Optional[int] = None,
		print_query: bool = False,
		timeout: int = 60,
		direct: Optional[list] = None,
		debug_profile: str = "LIST_ALL",
) -> requests.Response:
	# OTP takes one: depart at or after depart_dt, or arrive at or before arrive_dt
	if (depart_dt is None) == (arrive_dt is None):
		raise ValueError("Give exactly one of depart_dt and arrive_dt")
	date_time = {"earliestDeparture": depart_dt} if depart_dt is not None else {"latestArrival": arrive_dt}

	# Determine which optional features are being used
	has_pagination = any(x is not None for x in [before, last, after, first])
	has_search_window = search_window is not None
	has_itinerary_filter = True  # You always include this, but could make it conditional
	has_via = via_stopids is not None

	# Build query dynamically
	query = build_graphql_query(
		include_pagination=has_pagination,
		include_search_window=has_search_window,
		include_itinerary_filter=has_itinerary_filter,
		include_via=has_via,
	)

	# Reluctance per OTP transit mode name; modes left out get 1, OTP's default
	transit_reluctances = transit_reluctances or {}
	transit_modes = modes_json if modes_json is not None else [{"mode": mode} for mode in DEFAULT_TRANSIT_MODES]

	# Build variables dict
	variables = {
		"origin": {"location": origin},
		"destination": {"location": destination},
		"dateTime": {key: dt.strftime("%Y-%m-%dT%H:%M:%S%z") for key, dt in date_time.items()},
		"modes": {
			"directOnly": direct_only,
			"transitOnly": transit_only,
			"transit": {
				"transit": [
					{**m, "cost": {"reluctance": transit_reluctances.get(m["mode"], 1)}}
					for m in transit_modes
				],
			},
		},
		"itineraryFilter": {"itineraryFilterDebugProfile": debug_profile},
		"preferences": {
			"transit": {
				"alight": {
					"slack": "PT0M",
				}
			},
			"street": {
				"walk": {
					"reluctance": walk_reluctance
				},
				"car": {
					"reluctance": car_reluctance
				}
			}
		}
	}


	# Add optional variables only if they're needed
	if access_mode is not None:
		variables["modes"]["transit"]["access"] = access_mode
	if egress_mode is not None:
		variables["modes"]["transit"]["egress"] = egress_mode

	if has_pagination:
		if before is not None:
			variables["before"] = before
		if last is not None:
			variables["last"] = last
		if after is not None:
			variables["after"] = after
		if first is not None:
			variables["first"] = first

	if has_search_window:
		variables["searchWindow"] = search_window

	# One filter, so the route include and exclude are ANDed
	transit_filter = {}
	# Fork-only: only include determined set of routes:
	if route_short_name_json is not None:
		transit_filter["include"] = {"routeShortNames": route_short_name_json}
	# These routes (`FeedId:RouteId`) are not used at all
	if exclude_routeids:
		transit_filter["exclude"] = {"routes": list(exclude_routeids)}
	if transit_filter:
		variables["preferences"]["transit"]["filters"] = [transit_filter]

	if via_stopids is not None:
		# One visit per station; any one of its stop_ids satisfies it
		variables["via"] = [{"visit": {"stopLocationIds": stop_ids}} for stop_ids in via_stopids]

	# Fork-only (see OpenTripPlanner/): no boarding/alighting at these stops, passing through allowed
	if exclude_stopids:
		variables["preferences"]["transit"]["excludeStops"] = list(exclude_stopids)
	# Fork-only: these trips are not used at all
	if exclude_tripids:
		variables["preferences"]["transit"]["excludeTrips"] = list(exclude_tripids)

	# Left out: OTP's defaults (waitReluctance 1, transfer cost 0)
	if wait_reluctance is not None:
		variables["preferences"]["transit"]["board"] = {"waitReluctance": wait_reluctance}
	if transfer_cost is not None:
		variables["preferences"]["transit"]["transfer"] = {"cost": transfer_cost}

	if print_query:
		print_for_graphiql(query, variables)

	if direct is not None:
		variables["modes"]["direct"] = direct

	return get_response(url, query, variables, timeout=timeout)


def build_graphql_query(
		include_pagination: bool = False,
		include_search_window: bool = False,
		include_itinerary_filter: bool = False,
		include_via: bool = False,
) -> str:
	"""
	Dynamically build the GraphQL query string based on which features are needed.
	"""
	# Base query structure
	query = """
    query
    ($origin: PlanLabeledLocationInput!,
    $destination: PlanLabeledLocationInput!,
    $modes: PlanModesInput!,
    $preferences: PlanPreferencesInput,
    $dateTime: PlanDateTimeInput"""

	# Add optional variable declarations
	if include_pagination:
		query += """,
    $before: String,
    $last: Int,
    $after: String,
    $first: Int"""

	if include_search_window:
		query += """,
    $searchWindow: Duration"""

	if include_itinerary_filter:
		query += """,
    $itineraryFilter: PlanItineraryFilterInput"""

	if include_via:
		query += """,
    $via: [PlanViaLocationInput!]"""

	query += """)
    {
      planConnection(
        origin: $origin,
        destination: $destination,
        dateTime: $dateTime,
        modes: $modes,
        preferences: $preferences,
        """

	# Add optional arguments to the planConnection call
	if include_pagination:
		query += """,
        before: $before,
        last: $last,
        after: $after,
        first: $first"""

	if include_search_window:
		query += """,
        searchWindow: $searchWindow"""

	if include_itinerary_filter:
		query += """,
        itineraryFilter: $itineraryFilter"""

	if include_via:
		query += """,
        via: $via"""

	# semanticHash:
	# Hash code of the pattern. This value is stable and not dependent on the
	# pattern id, i.e. this value can be used to check whether two patterns are the
	# same, even if their ids have changed.

	#TripShort

	# Rest of the query (edges, nodes, etc.)
	query += """
      ) {
        edges {
          cursor
          node {
            start
            end
            numberOfTransfers
            emissionsPerPerson { co2 }
            systemNotices { tag text }
            legs {
              mode startTime endTime distance duration
              interlineWithPreviousLeg
              from { name lat lon stop { gtfsId id parentStation { gtfsId id name } } }
              to { name lat lon stop { gtfsId id parentStation { id name } } }
              route { shortName gtfsId}
              trip { gtfsId tripShortName bikesAllowed semanticHash }
              generalizedCost
              legGeometry { length points }
            }
          }
        }
        pageInfo {
          startCursor endCursor hasPreviousPage hasNextPage searchWindowUsed
        }
      }
    }
    """

	return query

# OTP crops a response to `first` itineraries but still reports the whole window as searched,
# so load_all_candidates asks for more than any search window holds
MAX_ITINERARIES = 1000

# OTP's arrive-by search spans departures from latestArrival - searchWindow - its lower bound on the travel time,
# so it misses itineraries arriving early in the window that are slower than that bound. Widened by this, it finds
# those up to this much slower.
ARRIVE_BY_EXTRA_WINDOW = pd.Timedelta(hours=2)

def load_all_candidates(origin: dict,
                        destination: dict,
                        depart_dt: pd.Timestamp | None = None,
                        arrive_dt: pd.Timestamp | None = None,
                        access_mode=None,
                        egress_mode=None,
                        modes_json: list | None = None,
                        route_short_name: list | None = None,
                        via_stopids: list | None = None,
                        exclude_stopids: list | None = None,
                        exclude_tripids: list | None = None,
                        exclude_routeids: list | None = None,
                        walk_reluctance: float = 2,
                        car_reluctance: float = 2,
                        transit_reluctances: dict | None = None,
                        wait_reluctance: float | None = None,
                        transfer_cost: int | None = None,
                        search_window: str = "PT30M",
                        otp_url: str = "http://localhost:8080/otp/gtfs/v1",
                        request_timeout: int = 60,
                        print_query: bool = False,
                        debug_profile: str = "LIST_ALL"):
	"""
	Fetch all OTP itineraries starting within ± search_window of depart_dt, or ending within ± search_window
	of arrive_dt (give one), in one request.

	Returns:
		DataFrame with columns: iteration_id, leg_id, start_trip, end_trip, mode,
		route_short_name, distance_km, duration_min, and other leg attributes.
	"""
	search_delta = pd.Timedelta(search_window)
	extra_window = pd.Timedelta(0) if arrive_dt is None else ARRIVE_BY_EXTRA_WINDOW

	response_data = graphql_json_request(
		origin=origin,
		destination=destination,
		depart_dt=None if depart_dt is None else depart_dt - search_delta,
		arrive_dt=None if arrive_dt is None else arrive_dt + search_delta,
		access_mode=access_mode,
		egress_mode=egress_mode,
		modes_json=modes_json,
		route_short_name_json=route_short_name,
		via_stopids=via_stopids,
		exclude_stopids=exclude_stopids,
		exclude_tripids=exclude_tripids,
		exclude_routeids=exclude_routeids,
		transit_reluctances=transit_reluctances,
		walk_reluctance=walk_reluctance,
		car_reluctance=car_reluctance,
		wait_reluctance=wait_reluctance,
		transfer_cost=transfer_cost,
		direct_only=False,
		transit_only=True,
		search_window=(2 * search_delta + extra_window).isoformat(),
		first=MAX_ITINERARIES,
		url=otp_url,
		print_query=print_query,
		timeout=request_timeout,
		debug_profile=debug_profile,
	)
	if len(response_data["data"]["planConnection"]["edges"]) >= MAX_ITINERARIES:
		raise RuntimeError(f"OTP returned {MAX_ITINERARIES} itineraries, so it may have cropped the search window")

	otp_candidates_df = json_to_df(response_data)

	# LIST_ALL also returns itineraries outside the window (depart-at ones tagged outside-search-window)
	if not otp_candidates_df.empty:
		column, center_dt = ("start_trip", depart_dt) if arrive_dt is None else ("end_trip", arrive_dt)
		time = pd.to_datetime(otp_candidates_df[column], utc=True)  # compared tz-aware, so any zone works
		otp_candidates_df = otp_candidates_df[time.between(center_dt - search_delta, center_dt + search_delta)].reset_index(drop=True)

	return otp_candidates_df


def request_direct_leg(
		origin: dict,
		destination: dict,
		direct_mode: str,
		depart_dt: pd.Timestamp,
		otp_url: str = "http://localhost:8080/otp/gtfs/v1",
		request_timeout: int = 60,
		print_query: bool = False,
) -> pd.DataFrame:
	"""
	Query OTP once for street-only (WALK/CAR) itineraries, without transit. Returns every
	direct itinerary OTP finds (e.g. both riding and walking a bike).
	"""
	response_data = graphql_json_request(
		origin=origin,
		destination=destination,
		depart_dt=depart_dt,
		direct_only=True,
		transit_only=False,
		direct=[direct_mode],
		search_window=None,
		url=otp_url,
		print_query=print_query,
		timeout=request_timeout,
	)

	return json_to_df(response_data)


##Get all route names for a specific mode
#This is because RAIL, TRAM and SUBWAY do not have route names in TU
def get_all_routes_for_mode(mode: str, url: str = "http://localhost:8080/otp/gtfs/v1") -> list:
	"""Fetch all available route shortNames for a specific mode from OTP."""
	query = """
    query {
      routes(transportModes: [%s]) {
        shortName
      }
    }
    """ % mode
	data = get_response(url, query, {})
	return [
		r["shortName"] for r in data.get("data", {}).get("routes", [])
		if r.get("shortName")
	]


def get_stops_by_bbox_query(lat: float,
                            lon: float,
                            bbox_buffer_m: int,
                            otp_url = "http://localhost:8080/otp/gtfs/v1"):
	if bbox_buffer_m <= 0:
		raise ValueError(f"bbox_buffer_m must be positive, got {bbox_buffer_m}")

	maxLat = lat + bbox_buffer_m / 111320
	minLat = lat - bbox_buffer_m / 111320
	maxLon = lon + bbox_buffer_m / (111320 * np.abs(np.cos(np.radians(lat))))
	minLon = lon - bbox_buffer_m / (111320 * np.abs(np.cos(np.radians(lat))))
	query = """
    query GetStopsByBbox($maxLat: Float!, $minLat: Float!, $maxLon: Float!, $minLon: Float!) {
    stopsByBbox(
        maxLat: $maxLat,
        minLat: $minLat,
        maxLon: $maxLon,
        minLon: $minLon
      ) {
        id
        gtfsId
        name
        lat
        lon
        routes {
          shortName
          mode
        }
      }
    }
    """

	#Variables of query
	variables = {
		"maxLat": maxLat,
		"minLat": minLat,
		"maxLon": maxLon,
		"minLon": minLon
	}

	return get_response(otp_url, query, variables)
