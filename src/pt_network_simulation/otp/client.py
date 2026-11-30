import json
import re
import threading
import textwrap
from typing import Any, Optional

import numpy as np
import pandas as pd
import requests
from requests.exceptions import RequestException, Timeout

from .errors import OtpConnectionError, OtpResponseError, OtpTimeoutError
from .parser import STREET_MODES, deduplicate_itineraries, json_to_df, plan_connection

# Transit modes queried when the caller gives no modes_json
DEFAULT_TRANSIT_MODES = ("SUBWAY", "BUS", "TRAM", "RAIL", "S_TRAIN")

# Itinerary filter debug profiles OTP accepts (itineraryFilter.itineraryFilterDebugProfile)
DEBUG_PROFILES = ("LIST_ALL", "OFF", "LIMIT_TO_SEARCH_WINDOW", "LIMIT_TO_NUMBER_OF_ITINERARIES")

# An OTP transit mode name; validated before it is interpolated into a query string
_IDENTIFIER = re.compile(r"^[A-Z][A-Z0-9_]*$")

# Per-thread trace ID (e.g. "trip_id=123"), sent as X-Correlation-ID so OTP's log lines name their trip.
# Requires server.traceParameters in router-config.json.
trace = threading.local()

def get_response(url, query, variables, timeout=60):
	"""POST a GraphQL query to OTP and return the parsed JSON body.

	Raises OtpTimeoutError, OtpConnectionError or OtpResponseError (all OtpError), each
	naming the URL that failed; a 200 carrying an HTML error page is reported as such
	instead of failing later inside a JSON parse.
	"""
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
		raise OtpTimeoutError(f"OTP request to {url} timed out after {timeout} seconds.") from exc
	except RequestException as exc:
		raise OtpConnectionError(f"OTP request to {url} failed: {exc}") from exc

	body = _excerpt(getattr(response, "text", ""))
	if response.status_code != 200:
		raise OtpResponseError(
			f"OTP returned HTTP {response.status_code} for {url}: {body}",
			url=url, status_code=response.status_code, body=body,
		)
	try:
		response_data = response.json()
	except ValueError as exc:
		raise OtpResponseError(
			f"OTP returned a body that is not JSON (HTTP 200) for {url}: {body}",
			url=url, status_code=response.status_code, body=body,
		) from exc
	if not isinstance(response_data, dict):
		raise OtpResponseError(
			f"OTP returned a JSON {type(response_data).__name__} instead of an object for {url}",
			url=url, status_code=response.status_code, body=body,
		)
	# Parsed once here; callers get the dict
	if response_data.get("errors"):
		raise OtpResponseError(
			f"OTP rejected the query for {url}: {_graphql_messages(response_data['errors'])}",
			url=url, status_code=response.status_code, body=body,
		)
	return response_data


def _excerpt(text, limit=300):
	"""A single-line, length-capped excerpt of a response body, for error messages."""
	flat = " ".join(str(text or "").split())
	return flat if len(flat) <= limit else flat[:limit] + "..."


def _graphql_messages(errors):
	"""The messages of a GraphQL errors list, joined for one-line reporting."""
	if isinstance(errors, dict):
		errors = [errors]
	return "; ".join(str(error.get("message", error)) if isinstance(error, dict) else str(error)
		for error in errors or [])


def _validate_depart_dt(depart_dt):
	"""depart_dt as a tz-aware pd.Timestamp.

	A naive timestamp is refused: it is sent without a UTC offset, so OTP reads it in
	the server's zone and every itinerary lands in the wrong part of the day.
	"""
	ts = pd.Timestamp(depart_dt)
	if pd.isna(ts):
		raise ValueError(f"depart_dt must be a timestamp, got {depart_dt!r}")
	if ts.tzinfo is None:
		raise ValueError(
			f"depart_dt must be timezone-aware, got naive {depart_dt!r}; "
			"e.g. pd.Timestamp('2026-05-05T08:00', tz='Europe/Copenhagen')")
	return ts


def _validate_timeout(timeout):
	if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
		raise ValueError(f"timeout must be a positive number of seconds, got {timeout!r}")
	return timeout


def _validate_search_window(search_window):
	"""search_window unchanged, or None; raises if it is not a positive ISO 8601 duration."""
	if search_window is None:
		return None
	try:
		delta = pd.Timedelta(search_window)
	except (ValueError, TypeError) as exc:
		raise ValueError(
			f"search_window must be an ISO 8601 duration such as 'PT60M', got {search_window!r}") from exc
	if delta <= pd.Timedelta(0):
		raise ValueError(f"search_window must be positive, got {search_window!r}")
	return search_window


def _page_info_of(response_data):
	"""pageInfo of a plan response; missing means the response cannot be paged."""
	page_info = plan_connection(response_data).get("pageInfo")
	if not isinstance(page_info, dict):
		raise OtpResponseError(
			"OTP response has no data.planConnection.pageInfo, so it cannot be paged",
			body=_excerpt(response_data))
	return page_info


def _search_window_used(page_info):
	"""pageInfo.searchWindowUsed as a Timedelta; OTP leaves it out when it did not page."""
	used = page_info.get("searchWindowUsed")
	if not used:
		return pd.Timedelta(0)
	try:
		return pd.Timedelta(used)
	except (ValueError, TypeError) as exc:
		raise OtpResponseError(
			f"OTP returned an unreadable pageInfo.searchWindowUsed: {used!r}") from exc


def _validate_coordinate(lat, lon):
	for name, value, low, high in (("latitude", lat, -90, 90), ("longitude", lon, -180, 180)):
		if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
			raise ValueError(f"{name} must be a number in [{low}, {high}], got {value!r}")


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
	"""An OTP PlanLocationInput for a coordinate; a swapped or out-of-range value raises."""
	_validate_coordinate(lat, lon)
	return {"coordinate": {"latitude": lat, "longitude": lon}}


def stop_location(stop_id: str) -> dict:
	"""An OTP PlanLocationInput for a stop's GTFS id."""
	if not isinstance(stop_id, str) or not stop_id.strip():
		raise ValueError(f"stop_id must be a non-empty GTFS id string, got {stop_id!r}")
	return {"stopLocation": {"stopLocationId": stop_id}}


def graphql_json_request(
		origin: dict,
		destination: dict,
		depart_dt: pd.Timestamp,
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
) -> dict:
	"""One planConnection query; returns OTP's parsed JSON body."""
	depart_dt = _validate_depart_dt(depart_dt)
	timeout = _validate_timeout(timeout)
	search_window = _validate_search_window(search_window)
	if debug_profile not in DEBUG_PROFILES:
		raise ValueError(
			f"debug_profile must be one of {', '.join(DEBUG_PROFILES)}, got {debug_profile!r}")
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
	for entry in transit_modes:
		if not isinstance(entry, dict) or not isinstance(entry.get("mode"), str) or not _IDENTIFIER.match(entry["mode"]):
			raise ValueError(f"modes_json entries must be {{'mode': '<OTP mode>'}} dicts, got {entry!r}")

	# Build variables dict
	variables = {
		"origin": {"location": origin},
		"destination": {"location": destination},
		"dateTime": {
			"earliestDeparture": depart_dt.strftime("%Y-%m-%dT%H:%M:%S%z")
		},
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

def load_all_candidates(origin: dict,
                        destination: dict,
                        depart_dt: pd.Timestamp,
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
						max_itinerary_candidates = 50,
                        otp_url: str = "http://localhost:8080/otp/gtfs/v1",
                        request_timeout: int = 60,
                        print_query: bool = False,
                        debug_profile: str = "LIST_ALL"):
	"""
	Fetch all OTP itinerary candidates within the search_window using bidirectional pagination.

	Performs initial query, then iteratively fetches forward and backward itineraries until
	reaching max_itinerary_candidates or search window boundaries (± search_window around
	depart_dt). Deduplicates results before returning.

	Returns:
		DataFrame with columns: iteration_id, leg_id, start_trip, end_trip, mode,
		route_short_name, distance_km, duration_min, and other leg attributes.
	"""
	depart_dt = _validate_depart_dt(depart_dt)
	search_window = _validate_search_window(search_window)
	if search_window is None:
		raise ValueError(
			"search_window is required when paging over a window; pass an ISO 8601 duration such as 'PT60M'")
	if isinstance(max_itinerary_candidates, bool) or not isinstance(max_itinerary_candidates, int) \
			or max_itinerary_candidates < 1:
		raise ValueError(
			f"max_itinerary_candidates must be a positive integer, got {max_itinerary_candidates!r}")
	# Same query for every page
	request_kwargs = dict(
		origin=origin,
		destination=destination,
		depart_dt=depart_dt,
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
		search_window=search_window,
		url=otp_url,
		print_query=print_query,
		timeout=request_timeout,
		debug_profile=debug_profile,
	)

	response_data = graphql_json_request(**request_kwargs, first=max_itinerary_candidates)

	otp_candidates_df = json_to_df(response_data)

	search_delta = pd.Timedelta(search_window)
	window_start = depart_dt - search_delta
	window_end = depart_dt + search_delta

	# Backward pages continue from the first page, not the last forward one
	first_response_data = response_data
	# Searched so far: from depart_dt, each page's searchWindowUsed further. Paging stops once it
	# covers the window (itinerary starts rarely fall exactly on its edge)
	covered_end = depart_dt + pd.Timedelta(_search_window_used(_page_info_of(response_data)))

	n_forward = len(plan_connection(response_data).get("edges") or [])
	hasNextPage = _page_info_of(response_data).get("hasNextPage", False)
	while n_forward < max_itinerary_candidates and hasNextPage and covered_end < window_end:
		if otp_candidates_df.empty:
			break

		endCursor = _page_info_of(response_data).get("endCursor")
		if not endCursor:
			break
		# Send forward request to OTP
		page_data = graphql_json_request(**request_kwargs, after=endCursor, first=max_itinerary_candidates - n_forward)

		otp_candidates_forward_df = json_to_df(page_data)
		if otp_candidates_forward_df.empty:
			break

		# Add iteration_id to the forward dataframe
		offset = otp_candidates_df["iteration_id"].max() + 1
		otp_candidates_forward_df["iteration_id"] = otp_candidates_forward_df["iteration_id"] + offset
		otp_candidates_df = pd.concat([otp_candidates_df, otp_candidates_forward_df]).reset_index(drop=True)

		response_data = page_data
		hasNextPage = _page_info_of(response_data).get("hasNextPage", False)
		n_forward += len(plan_connection(response_data).get("edges") or [])
		covered_end += pd.Timedelta(_search_window_used(_page_info_of(response_data)))

	response_data = first_response_data
	covered_start = depart_dt
	n_backward = 0
	hasPreviousPage = _page_info_of(response_data).get("hasPreviousPage", False)

	while n_backward < max_itinerary_candidates and hasPreviousPage and covered_start > window_start:
		if otp_candidates_df.empty:
			break

		startCursor = _page_info_of(response_data).get("startCursor")
		if not startCursor:
			break

		# Send backward request to OTP
		page_data = graphql_json_request(**request_kwargs, before=startCursor, last=max_itinerary_candidates - n_backward)

		otp_candidates_backward_df = json_to_df(page_data)
		if otp_candidates_backward_df.empty:
			break
		# Add iteration_id to the backward dataframe
		offset = otp_candidates_df["iteration_id"].min() - otp_candidates_backward_df["iteration_id"].max() - 1
		otp_candidates_backward_df["iteration_id"] = otp_candidates_backward_df["iteration_id"] + offset
		otp_candidates_df = pd.concat([otp_candidates_backward_df, otp_candidates_df]).reset_index(drop=True)

		response_data = page_data
		hasPreviousPage = _page_info_of(response_data).get("hasPreviousPage", False)
		n_backward += len(plan_connection(response_data).get("edges") or [])
		covered_start -= pd.Timedelta(_search_window_used(_page_info_of(response_data)))

	otp_candidates_df = deduplicate_itineraries(otp_candidates_df)

	# OTP widens a sparse page's window (pagingSearchWindowAdjustments, up to +4h per page),
	# so pages can reach hours from depart_dt. Keep only itineraries starting inside it.
	if not otp_candidates_df.empty:
		start = pd.to_datetime(otp_candidates_df["start_trip"], utc=True)  # compared tz-aware, so any depart_dt zone works
		in_window = start.between(window_start, window_end)
		if not in_window.all():
			n_dropped = otp_candidates_df.loc[~in_window, "iteration_id"].nunique()
			#print(f"Dropped {n_dropped} itinerary(ies) starting outside the search window [{window_start:%H:%M}, {window_end:%H:%M}]")
			otp_candidates_df = otp_candidates_df[in_window].reset_index(drop=True)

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
	if not isinstance(direct_mode, str) or not _IDENTIFIER.match(direct_mode):
		raise ValueError(f"direct_mode must be an OTP street mode such as 'WALK' or 'CAR', got {direct_mode!r}")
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
	if not isinstance(mode, str) or not _IDENTIFIER.match(mode):
		raise ValueError(f"mode must be an OTP transit mode name such as 'BUS', got {mode!r}")
	query = """
    query {
      routes(transportModes: [%s]) {
        shortName
      }
    }
    """ % mode
	data = get_response(url, query, {})
	# routes is null when nothing serves the mode
	routes = (data.get("data") or {}).get("routes") or []
	return [
		r["shortName"] for r in routes
		if r.get("shortName")
	]


def get_stops_by_bbox_query(lat: float,
                            lon: float,
                            bbox_buffer_m: int,
                            otp_url = "http://localhost:8080/otp/gtfs/v1"):
	"""Stops within bbox_buffer_m of (lat, lon)."""
	_validate_coordinate(lat, lon)
	if bbox_buffer_m <= 0:
		raise ValueError(f"bbox_buffer_m must be positive, got {bbox_buffer_m}")

	cos_lat = abs(np.cos(np.radians(lat)))
	if cos_lat < 1e-6:
		raise ValueError(f"a longitude buffer is undefined at latitude {lat}; query nearer the equator")
	maxLat = lat + bbox_buffer_m / 111320
	minLat = lat - bbox_buffer_m / 111320
	maxLon = lon + bbox_buffer_m / (111320 * cos_lat)
	minLon = lon - bbox_buffer_m / (111320 * cos_lat)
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
