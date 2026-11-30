import numpy as np
import pandas as pd

from .errors import OtpResponseError

WGS84_A_KM = 6378.137
WGS84_F = 1 / 298.257223563

# Non-transit OTP leg modes (OTP's Mode enum)
STREET_MODES = {"WALK", "BICYCLE", "CAR", "CARPOOL"}

# Google's polyline encoding offsets every value by 63 and keeps it in printable ASCII
_POLYLINE_OFFSET = 63
_POLYLINE_MAX_BYTE = 0x3F


def _decode_delta(encoded, index, axis):
	"""The next delta-coded value of a polyline and the index after it."""
	result = 0
	shift = 0
	while True:
		if index >= len(encoded):
			raise ValueError(
				f"truncated polyline: the {axis} value at offset {index} has no terminating byte")
		byte = ord(encoded[index]) - _POLYLINE_OFFSET
		if not 0 <= byte <= _POLYLINE_MAX_BYTE:
			raise ValueError(
				f"invalid polyline character {encoded[index]!r} at offset {index} "
				f"(expected a printable ASCII character from 63 to 126)")
		index += 1
		result |= (byte & 0x1F) << shift
		shift += 5
		if byte < 0x20:
			break
	return (~(result >> 1) if result & 1 else result >> 1), index


def decode_polyline(encoded):
	"""
	Decode a Google encoded polyline string (OTP's legGeometry.points, as exported in
	leg_geometry) into a list of (latitude, longitude) tuples.

	A truncated or non-ASCII string raises ValueError naming the offset instead of an
	IndexError from the middle of the decoder.
	"""
	if not encoded:
		return []

	coordinates = []
	index = 0
	lat = 0
	lng = 0

	while index < len(encoded):
		delta_lat, index = _decode_delta(encoded, index, "latitude")
		lat += delta_lat

		delta_lng, index = _decode_delta(encoded, index, "longitude")
		lng += delta_lng

		coordinates.append((lat / 1e5, lng / 1e5))

	return coordinates

def encode_polyline(coordinates):
	"""Encode (latitude, longitude) tuples as a Google encoded polyline; inverse of decode_polyline."""
	chars = []
	prev_lat = prev_lng = 0
	for lat, lng in coordinates:
		lat, lng = round(lat * 1e5), round(lng * 1e5)
		for delta in (lat - prev_lat, lng - prev_lng):
			value = ~(delta << 1) if delta < 0 else delta << 1
			while value >= 0x20:
				chars.append(chr((0x20 | (value & 0x1F)) + 63))
				value >>= 5
			chars.append(chr(value + 63))
		prev_lat, prev_lng = lat, lng
	return "".join(chars)

def plan_connection(response_data):
	"""The data.planConnection object of a plan response; raises OtpResponseError if absent."""
	connection = ((response_data or {}).get("data") or {}).get("planConnection")
	if not isinstance(connection, dict):
		raise OtpResponseError(
			"OTP response has no data.planConnection, so it is not a plan response "
			"(check that otp_url points at OTP's GraphQL API)")
	return connection

def _as_number(value, default=0.0):
	"""value as a float, default for null or non-numeric."""
	try:
		number = float(value)
	except (TypeError, ValueError):
		return default
	return default if np.isnan(number) else number

def json_to_df(response_data):
	edges = plan_connection(response_data).get("edges") or []
	rows = []
	columns = [
		"iteration_id",
		"leg_id",


		"start_trip",
		"end_trip",
		"start_leg",
		"end_leg",

		"mode",
		"interline_with_previous",
		"route_short_name",
		"route_gtfs_id",
		"distance_km",
		"duration_min",
		"from",
		"to",
		"from_gtfs_id",
		"to_gtfs_id",
		"from_lat",
		"from_lon",
		"to_lat",
		"to_lon",

		"trip_short_name",
		"bikes_allowed",
		"trip_gtfs_id",
		"generalized_cost",
		"leg_geometry",
		"system_notice_tag",
		"system_notice_text",
	]
	for j, edge in enumerate(edges):
		node = (edge or {}).get("node") or {}

		system_notice = [notice for notice in node.get("systemNotices") or [] if isinstance(notice, dict)]
		system_notice_tag = [notice.get("tag") for notice in system_notice]
		system_notice_text = [notice.get("text") for notice in system_notice]

		for k, leg in enumerate(node.get("legs") or []):
			route = leg.get("route") or {} #for WALK "shortName" is null
			trip = leg.get("trip") or {}
			from_location = leg.get("from") or {}
			to_location = leg.get("to") or {}
			from_stop = from_location.get("stop") or {}
			to_stop = to_location.get("stop") or {}
			rows.append({
				"iteration_id": j,
				"leg_id": k,

				"start_trip": node.get("start"),
				"end_trip": node.get("end"),
				"start_leg": leg.get("startTime"),
				"end_leg": leg.get("endTime"),

				"mode": leg.get("mode"),
				"interline_with_previous": bool(leg.get("interlineWithPreviousLeg")),
				"route_short_name": route.get("shortName"),
				"route_gtfs_id": route.get("gtfsId"),
				"distance_km": round(_as_number(leg.get("distance"))/1000,3),
				"duration_min": int(round(_as_number(leg.get("duration"))/60,0)),
				"from": from_location.get("name"),
				"to": to_location.get("name"),
				"from_gtfs_id": from_stop.get("gtfsId"),
				"to_gtfs_id": to_stop.get("gtfsId"),
				"from_lat": from_location.get("lat"),
				"from_lon": from_location.get("lon"),
				"to_lat": to_location.get("lat"),
				"to_lon": to_location.get("lon"),

				"trip_short_name": trip.get("tripShortName"),
				"bikes_allowed": trip.get("bikesAllowed"),
				"trip_gtfs_id": trip.get("gtfsId"),
				"generalized_cost": leg.get("generalizedCost"),
				# A leg OTP omits the geometry for (e.g. a stay-seated continuation) has none
				"leg_geometry": (leg.get("legGeometry") or {}).get("points"),
				"system_notice_tag": system_notice_tag,
				"system_notice_text": system_notice_text
			})
	df = _collapse_interlined_legs(pd.DataFrame(rows, columns=columns))
	df["crow_distance_km"] = crow_distance_km(
		pd.to_numeric(df["from_lat"], errors="coerce"), pd.to_numeric(df["from_lon"], errors="coerce"),
		pd.to_numeric(df["to_lat"], errors="coerce"), pd.to_numeric(df["to_lon"], errors="coerce")).round(3)
	return df


def crow_distance_km(lat1, lon1, lat2, lon2):
	"""Distance in km between two points on the WGS84 ellipsoid (Lambert's formula, within 1 m across Denmark)."""
	lat1, lon1, lat2, lon2 = (np.radians(np.asarray(x, dtype=float)) for x in (lat1, lon1, lat2, lon2))
	# Central angle between the reduced latitudes
	b1, b2 = np.arctan((1 - WGS84_F) * np.tan(lat1)), np.arctan((1 - WGS84_F) * np.tan(lat2))
	h = np.sin((b2 - b1) / 2) ** 2 + np.cos(b1) * np.cos(b2) * np.sin((lon2 - lon1) / 2) ** 2
	s = 2 * np.arcsin(np.sqrt(h))
	# Flattening correction; 0/0 for identical points
	p, q = (b1 + b2) / 2, (b2 - b1) / 2
	with np.errstate(divide="ignore", invalid="ignore"):
		x = (s - np.sin(s)) * np.sin(p) ** 2 * np.cos(q) ** 2 / np.cos(s / 2) ** 2
		y = (s + np.sin(s)) * np.cos(p) ** 2 * np.sin(q) ** 2 / np.sin(s / 2) ** 2
	return np.where(s == 0, 0.0, WGS84_A_KM * (s - WGS84_F / 2 * (x + y)))


def _collapse_interlined_legs(df):
	"""Fold each stay-seated continuation into the leg it continues.

	OTP reports an interlined transfer (GTFS block_id) as two legs, but the traveller
	never left the vehicle and TU records it as one leg. Merging them here keeps the
	station checks in delturnr_otp_candidates.py comparing TU's boarding and alighting
	stops against the whole ride instead of half of it, and stops the second half from
	being scored as an unmatched extra leg.

	The merged leg keeps the boarding leg's route and trip; the continuation's are kept
	in interlined_route_short_names (so the route filter still recognises either line)
	and interlined_trip_short_names (the continuation's train number, for the export), and
	interlined_trip_gtfs_ids (its trip id).
	"""
	if "interline_with_previous" not in df.columns:
		return df

	if df.empty or not df["interline_with_previous"].any():
		for column in ("interlined_route_short_names", "interlined_trip_short_names", "interlined_trip_gtfs_ids"):
			df[column] = [[] for _ in range(len(df))]
		return df

	rows = []
	for row in df.sort_values(["iteration_id", "leg_id"]).to_dict("records"):
		merges_into_previous = (
			rows
			and row["interline_with_previous"]
			and rows[-1]["iteration_id"] == row["iteration_id"]
		)
		if merges_into_previous:
			previous = rows[-1]
			previous["end_leg"] = row["end_leg"]
			previous["to"] = row["to"]
			previous["to_gtfs_id"] = row["to_gtfs_id"]
			previous["to_lat"] = row["to_lat"]
			previous["to_lon"] = row["to_lon"]
			previous["duration_min"] += row["duration_min"]
			previous["distance_km"] = round(previous["distance_km"] + row["distance_km"], 3)
			if previous["generalized_cost"] is not None and row["generalized_cost"] is not None:
				previous["generalized_cost"] += row["generalized_cost"]
			# Encoded polylines are delta-coded, so they can't be joined as strings
			previous_points = decode_polyline(previous["leg_geometry"])
			continuation_points = decode_polyline(row["leg_geometry"])
			previous["leg_geometry"] = (
				encode_polyline(previous_points + continuation_points)
				if previous_points or continuation_points else None)
			previous["interlined_route_short_names"].append(row["route_short_name"])
			previous["interlined_trip_short_names"].append(row["trip_short_name"])
			previous["interlined_trip_gtfs_ids"].append(row["trip_gtfs_id"])

			#print(f"OTP iteration_id={row["iteration_id"]} original leg_id={row["leg_id"]} collapsed with leg={previous['leg_id']}")
			continue

		row["interlined_route_short_names"] = []
		row["interlined_trip_short_names"] = []
		row["interlined_trip_gtfs_ids"] = []
		rows.append(row)

	return pd.DataFrame(
		rows,
		columns=list(df.columns) + ["interlined_route_short_names", "interlined_trip_short_names", "interlined_trip_gtfs_ids"],
	)


# Leg columns that make two itineraries the same itinerary, on top of their start and end
_ITINERARY_KEY_COLUMNS = ("mode", "route_gtfs_id", "trip_gtfs_id", "from_gtfs_id", "to_gtfs_id")


def _itinerary_signatures(otp_candidates_df):
	"""{iteration_id: (start_trip, end_trip, ((key columns of each leg in order), ...))}."""
	ordered = otp_candidates_df.sort_values(["iteration_id", "leg_id"], kind="stable")
	keys = ordered.reindex(columns=list(_ITINERARY_KEY_COLUMNS)).astype(object).fillna("").astype(str)
	signatures = {}
	for iteration_id, legs in ordered.groupby("iteration_id"):
		signatures[iteration_id] = (
			legs["start_trip"].iloc[0],
			legs["end_trip"].iloc[0],
			tuple(map(tuple, keys.loc[legs.index].to_numpy())),
		)
	return signatures


def deduplicate_itineraries(otp_candidates_df: pd.DataFrame) -> pd.DataFrame:
	"""
	Remove duplicate itineraries caused by pagination overlap.

	Two itineraries are the same only if they share their start, their end and the legs
	between them (mode, route, trip and boarding/alighting stops). Two different lines
	that happen to leave and arrive in the same minute are different alternatives and
	both are kept.

	When duplicates exist, keeps the iteration_id with:
	1. Lowest absolute value
	2. In case of tie, the non-negative one (e.g., keep 0 over -0, keep 1 over -1)
	"""
	if otp_candidates_df.empty:
		return otp_candidates_df

	signatures = _itinerary_signatures(otp_candidates_df)
	ids_by_signature = {}
	for iteration_id, signature in signatures.items():
		ids_by_signature.setdefault(signature, []).append(iteration_id)

	keep_ids = [
		min(iteration_ids, key=lambda x: (abs(x), x < 0))
		for iteration_ids in ids_by_signature.values()
	]

	return otp_candidates_df[otp_candidates_df["iteration_id"].isin(keep_ids)].reset_index(drop=True)


def leg_times_millis(values) -> pd.Series:
	"""Leg start/end times as epoch milliseconds: OTP's numbers, or ISO 8601 strings."""
	if isinstance(values, pd.Series) and pd.api.types.is_datetime64_any_dtype(values):
		# The dtype's unit is not fixed (ns for parsed strings, ms for some frames), so go through ns
		naive = values.dt.tz_convert("UTC").dt.tz_localize(None) if isinstance(values.dtype, pd.DatetimeTZDtype) else values
		nanoseconds = naive.astype("datetime64[ns]").astype("int64")
		return pd.Series(nanoseconds / 1e6, index=values.index)
	if pd.api.types.is_numeric_dtype(values) and not pd.api.types.is_bool_dtype(values):
		return pd.Series(values, dtype="float64")
	# Object columns: numbers in strings are still milliseconds, anything else is parsed as a timestamp.
	# The decision is made on the dtype, not on NaN: a groupby().shift() leaves NaN in a numeric column.
	numeric = pd.Series(pd.to_numeric(values, errors="coerce"))
	if numeric.notna().any():
		return numeric.astype("float64")
	parsed = pd.Series(pd.to_datetime(values, utc=True, errors="coerce"))
	return parsed.astype("int64") / 1e6


def add_leg_times(legs, itinerary_column="iteration_id", timezone="Europe/Copenhagen"):
	"""
	Adds waitingtime (min since the itinerary's previous leg, 0 for the first) and
	otp_leg_depart_time (local HH:MM). legs must be sorted by leg order within each itinerary.
	"""
	legs = legs.copy()
	start_ms = leg_times_millis(legs["start_leg"])
	previous_end_ms = leg_times_millis(legs.groupby(itinerary_column)["end_leg"].shift())
	legs["waitingtime"] = round((start_ms - previous_end_ms) / 60 / 1000,1)
	legs["waitingtime"] = legs["waitingtime"].fillna(0)
	legs["otp_leg_depart_time"] = (
		pd.to_datetime(start_ms, unit="ms", utc=True)
		.dt.tz_convert(timezone)
		.dt.strftime("%H:%M")
	)
	return legs


def stops_json_to_df(response_data):
	"""One row per stop in a stopsByBbox response; modes/routes as comma-joined strings."""
	stops = (response_data.get("data") or {}).get("stopsByBbox") or []

	rows = []
	for stop in stops:
		routes = stop.get("routes") or []
		# sorted/deduplicated so the same stop always prints the same string
		route_modes = sorted({r.get("mode") for r in routes if r.get("mode")})
		route_names = list(dict.fromkeys(r.get("shortName") for r in routes if r.get("shortName")))

		rows.append({
			"stop_gtfsId": stop.get("gtfsId"),
			"name": stop.get("name"),
			"lat": stop.get("lat"),
			"lon": stop.get("lon"),
			"modes": ", ".join(route_modes),
			"routes": ", ".join(route_names)
		})

	return pd.DataFrame(rows, columns=["stop_gtfsId", "name", "lat", "lon", "modes", "routes"])
