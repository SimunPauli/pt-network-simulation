"""Synthetic OTP GraphQL payloads, so the suite runs without an OTP server.

Times are epoch milliseconds and itinerary start/end are ISO 8601 strings, which is what
the fork sends: `add_leg_times` reads legs as milliseconds, `load_all_candidates` parses
itinerary start/end as timestamps.
"""
from datetime import datetime, timedelta, timezone

CPH = timezone(timedelta(hours=1))  # Copenhagen, winter
DEPART = datetime(2026, 11, 30, 8, 0, tzinfo=CPH)

# A real encoded polyline (Google's documented example, 3 points)
GOOGLE_POLYLINE = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"


def millis(moment):
	return int(moment.timestamp() * 1000)


def iso(epoch_millis):
	return datetime.fromtimestamp(epoch_millis / 1000, tz=CPH).isoformat()


def otp_leg(mode, start, minutes=10, *, origin="A", destination="B", route=None, trip=None,
		distance=1000, cost=100, geometry=GOOGLE_POLYLINE, interline=False):
	"""One OTP leg; street modes have no stop, as in a real response."""
	end = start + timedelta(minutes=minutes)
	has_stop = mode not in ("WALK", "BICYCLE", "CAR", "CARPOOL")

	def place(name):
		return {
			"name": name, "lat": 55.68, "lon": 12.57,
			"stop": {"gtfsId": f"stop:{name}", "id": name,
				"parentStation": {"gtfsId": f"parent:{name}", "id": name, "name": name}} if has_stop else None,
		}

	return {
		"mode": mode,
		"startTime": millis(start),
		"endTime": millis(end),
		"distance": distance,
		"duration": int((end - start).total_seconds()),
		"interlineWithPreviousLeg": interline,
		"from": place(origin),
		"to": place(destination),
		"route": {"shortName": route, "gtfsId": f"route:{route}"} if route else None,
		"trip": ({"gtfsId": f"trip:{trip}", "tripShortName": trip, "bikesAllowed": False,
			"semanticHash": f"hash-{trip}"} if trip else None),
		"generalizedCost": cost,
		"legGeometry": {"length": len(geometry or ""), "points": geometry},
	}


def otp_itinerary(legs, *, notices=None):
	"""One itinerary edge; start/end derive from its legs, so they always agree."""
	return {
		"cursor": "cursor",
		"node": {
			"start": iso(legs[0]["startTime"]),
			"end": iso(legs[-1]["endTime"]),
			"numberOfTransfers": max(0, sum(1 for leg in legs if leg["mode"] != "WALK") - 1),
			"emissionsPerPerson": {"co2": 1.0},
			"systemNotices": notices or [],
			"legs": legs,
		},
	}


def otp_response(edges, *, has_next=False, has_previous=False, window="PT30M", page_info=True):
	connection = {"edges": edges}
	if page_info:
		connection["pageInfo"] = {
			"startCursor": "start", "endCursor": "end",
			"hasPreviousPage": has_previous, "hasNextPage": has_next,
			"searchWindowUsed": window,
		}
	return {"data": {"planConnection": connection}}


def bus_trip(route="5C", start=DEPART, minutes=20, *, origin="A", destination="B", distance=6000):
	"""A one-leg bus itinerary."""
	return otp_itinerary([otp_leg("BUS", start, minutes, origin=origin, destination=destination,
		route=route, trip=f"T{route}", distance=distance)])


def walk_and_bus(route="5C", start=DEPART, *, walk_minutes=5, bus_minutes=20, distance=6000):
	"""Walk to a stop, then a bus: the shape of most candidates."""
	return otp_itinerary([
		otp_leg("WALK", start, walk_minutes, origin="O", destination="S", distance=300),
		otp_leg("BUS", start + timedelta(minutes=walk_minutes + 1), bus_minutes, origin="S",
			destination="D", route=route, trip=f"T{route}", distance=distance),
	])


def two_route_response():
	"""A walk+bus and a walk+metro, same departure, different routes."""
	return otp_response([
		walk_and_bus("5C", bus_minutes=20),
		otp_itinerary([
			otp_leg("WALK", DEPART, 4, origin="O", destination="M", distance=250),
			otp_leg("SUBWAY", DEPART + timedelta(minutes=5), 13, origin="M", destination="D",
				route="M3", trip="TM3", distance=7000),
		]),
	])


def direct_walk_response(km=2000, minutes=40):
	return otp_response([
		otp_itinerary([otp_leg("WALK", DEPART, minutes, origin="O", destination="D", distance=km)]),
	])
