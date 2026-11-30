"""OTP client: the query it builds, and the errors it raises."""
from datetime import timedelta

import pandas as pd
import pytest
import requests

from otp_builders import DEPART, bus_trip, otp_itinerary, otp_leg, otp_response
from pt_network_simulation.otp import client
from pt_network_simulation.otp.errors import (OtpConnectionError, OtpError, OtpResponseError,
	OtpTimeoutError)

ORIGIN = {"coordinate": {"latitude": 55.68, "longitude": 12.57}}
DESTINATION = {"coordinate": {"latitude": 55.69, "longitude": 12.58}}
DEPART_TS = pd.Timestamp(DEPART)


def plan(**kwargs):
	"""(variables, query) of one graphql_json_request call."""
	calls, install = kwargs.pop("fake_otp")
	install(lambda variables: otp_response([bus_trip()]))
	response = client.graphql_json_request(ORIGIN, DESTINATION, kwargs.pop("depart_dt", DEPART_TS), **kwargs)
	assert isinstance(response, dict)
	return calls[-1]["variables"], calls[-1]["query"]


def test_the_default_query_asks_for_every_fork_transit_mode(fake_otp):
	variables, _ = plan(fake_otp=fake_otp)
	transit = variables["modes"]["transit"]["transit"]
	assert [entry["mode"] for entry in transit] == list(client.DEFAULT_TRANSIT_MODES)
	assert all(entry["cost"]["reluctance"] == 1 for entry in transit)


def test_transit_reluctances_are_per_mode(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, transit_reluctances={"BUS": 3.5})
	transit = {entry["mode"]: entry["cost"]["reluctance"] for entry in variables["modes"]["transit"]["transit"]}
	assert transit["BUS"] == 3.5
	assert transit["RAIL"] == 1


def test_access_and_egress_modes_are_forwarded(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, access_mode="BICYCLE", egress_mode="WALK")
	assert variables["modes"]["transit"]["access"] == "BICYCLE"
	assert variables["modes"]["transit"]["egress"] == "WALK"


def test_departure_is_sent_with_a_utc_offset(fake_otp):
	variables, _ = plan(fake_otp=fake_otp)
	assert variables["dateTime"]["earliestDeparture"] == "2026-11-30T08:00:00+0100"


def test_the_query_declares_only_the_arguments_a_plain_search_uses():
	query = client.build_graphql_query()
	assert "$searchWindow" not in query
	assert "$itineraryFilter" not in query
	assert "$after" not in query
	assert "planConnection(" in query


def test_the_query_declares_pagination_and_via_when_used():
	query = client.build_graphql_query(include_pagination=True, include_search_window=True, include_via=True)
	for argument in ("$after: String", "$last: Int", "$searchWindow: Duration", "$via: [PlanViaLocationInput!]"):
		assert argument in query


def test_pagination_arguments_are_forwarded(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, after="cursor-1", first=5)
	assert variables["after"] == "cursor-1"
	assert variables["first"] == 5
	assert "before" not in variables


def test_a_search_window_is_sent(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, search_window="PT45M")
	assert variables["searchWindow"] == "PT45M"


def test_route_include_and_exclude_share_one_filter(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, route_short_name_json=["5C"], exclude_routeids=["route:M3"])
	assert variables["preferences"]["transit"]["filters"] == [
		{"include": {"routeShortNames": ["5C"]}, "exclude": {"routes": ["route:M3"]}}]


def test_excluded_stops_and_trips_use_the_forks_arguments(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, exclude_stopids=["stop:1"], exclude_tripids=["trip:T1"])
	preferences = variables["preferences"]["transit"]
	assert preferences["excludeStops"] == ["stop:1"]
	assert preferences["excludeTrips"] == ["trip:T1"]


def test_via_stops_become_one_visit_each(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, via_stopids=[["stop:1", "stop:2"], ["stop:3"]])
	assert variables["via"] == [
		{"visit": {"stopLocationIds": ["stop:1", "stop:2"]}},
		{"visit": {"stopLocationIds": ["stop:3"]}},
	]


def test_costs_are_forwarded_and_left_out_when_default(fake_otp):
	variables, _ = plan(fake_otp=fake_otp)
	assert "board" not in variables["preferences"]["transit"]
	with_costs, _ = plan(fake_otp=fake_otp, wait_reluctance=2.5, transfer_cost=90,
		walk_reluctance=4, car_reluctance=1.5)
	assert with_costs["preferences"]["transit"]["board"] == {"waitReluctance": 2.5}
	assert with_costs["preferences"]["transit"]["transfer"] == {"cost": 90}
	assert with_costs["preferences"]["street"]["walk"]["reluctance"] == 4
	assert with_costs["preferences"]["street"]["car"]["reluctance"] == 1.5


def test_direct_mode_and_transit_only_are_forwarded(fake_otp):
	variables, _ = plan(fake_otp=fake_otp, direct=["WALK"], direct_only=True, transit_only=False)
	assert variables["modes"]["direct"] == ["WALK"]
	assert variables["modes"]["directOnly"] is True
	assert variables["modes"]["transitOnly"] is False


def test_a_naive_departure_time_is_refused_by_name(fake_otp):
	_, install = fake_otp
	install(lambda variables: otp_response([]))
	with pytest.raises(ValueError, match="depart_dt must be timezone-aware"):
		client.graphql_json_request(ORIGIN, DESTINATION, pd.Timestamp("2026-11-30T08:00:00"))


@pytest.mark.parametrize("timeout", [0, -1, "60", None, True])
def test_a_bad_timeout_is_refused(fake_otp, timeout):
	_, install = fake_otp
	install(lambda variables: otp_response([]))
	with pytest.raises(ValueError, match="timeout must be a positive number"):
		client.graphql_json_request(ORIGIN, DESTINATION, DEPART_TS, timeout=timeout)


def test_an_unknown_debug_profile_is_refused(fake_otp):
	_, install = fake_otp
	install(lambda variables: otp_response([]))
	with pytest.raises(ValueError, match="debug_profile must be one of"):
		client.graphql_json_request(ORIGIN, DESTINATION, DEPART_TS, debug_profile="EVERYTHING")


def test_a_bad_mode_entry_is_refused(fake_otp):
	_, install = fake_otp
	install(lambda variables: otp_response([]))
	with pytest.raises(ValueError, match="modes_json entries must be"):
		client.graphql_json_request(ORIGIN, DESTINATION, DEPART_TS, modes_json=[{"mode": ""}])
	with pytest.raises(ValueError, match="modes_json entries must be"):
		client.graphql_json_request(ORIGIN, DESTINATION, DEPART_TS, modes_json=["BUS"])


def test_a_bad_search_window_is_refused(fake_otp):
	_, install = fake_otp
	install(lambda variables: otp_response([]))
	# pandas accepts "60 minutes" too, so only a genuinely unparsable value is refused
	with pytest.raises(ValueError, match="search_window must be an ISO 8601 duration"):
		client.graphql_json_request(ORIGIN, DESTINATION, DEPART_TS, search_window="soon")
	with pytest.raises(ValueError, match="search_window must be positive"):
		client.graphql_json_request(ORIGIN, DESTINATION, DEPART_TS, search_window="PT0M")


class FakeResponse:
	def __init__(self, status_code=200, text="", payload=None, json_error=None):
		self.status_code = status_code
		self.text = text
		self._payload = payload
		self._json_error = json_error

	def json(self):
		if self._json_error is not None:
			raise self._json_error
		return self._payload


def test_a_non_200_carries_the_status_the_url_and_a_short_body(monkeypatch):
	body = "<html>" + "x" * 5000 + "</html>"
	monkeypatch.setattr(client.requests, "post", lambda *a, **k: FakeResponse(502, body))
	with pytest.raises(OtpResponseError) as raised:
		client.get_response("http://otp/gtfs/v1", "query", {})
	error = raised.value
	assert error.status_code == 502
	assert error.url == "http://otp/gtfs/v1"
	assert "HTTP 502" in str(error)
	assert len(error.body) <= 304  # the body is an excerpt, not the whole page
	assert isinstance(error, OtpError)


def test_a_200_that_is_not_json_names_the_url(monkeypatch):
	monkeypatch.setattr(client.requests, "post",
		lambda *a, **k: FakeResponse(200, "<html>proxy error</html>", json_error=ValueError("bad")))
	with pytest.raises(OtpResponseError, match="not JSON"):
		client.get_response("http://otp/gtfs/v1", "query", {})


def test_a_json_null_body_is_reported(monkeypatch):
	monkeypatch.setattr(client.requests, "post", lambda *a, **k: FakeResponse(200, "null", payload=None))
	with pytest.raises(OtpResponseError, match="instead of an object"):
		client.get_response("http://otp/gtfs/v1", "query", {})


def test_graphql_errors_are_reported_with_their_message(monkeypatch):
	payload = {"errors": [{"message": "Unknown field 'excludeStops'"}]}
	monkeypatch.setattr(client.requests, "post", lambda *a, **k: FakeResponse(200, "", payload=payload))
	with pytest.raises(OtpResponseError, match="Unknown field 'excludeStops'"):
		client.get_response("http://otp/gtfs/v1", "query", {})


def test_a_timeout_is_a_timeout_error(monkeypatch):
	def raise_timeout(*args, **kwargs):
		raise requests.exceptions.Timeout("timed out")
	monkeypatch.setattr(client.requests, "post", raise_timeout)
	with pytest.raises(OtpTimeoutError) as raised:
		client.get_response("http://otp/gtfs/v1", "query", {})
	assert isinstance(raised.value, TimeoutError)
	assert "http://otp/gtfs/v1" in str(raised.value)


def test_a_connection_failure_is_a_connection_error(monkeypatch):
	def refuse(*args, **kwargs):
		raise requests.exceptions.ConnectionError("refused")
	monkeypatch.setattr(client.requests, "post", refuse)
	with pytest.raises(OtpConnectionError) as raised:
		client.get_response("http://otp/gtfs/v1", "query", {})
	assert isinstance(raised.value, ConnectionError)


def test_the_correlation_id_is_sent_as_a_header(monkeypatch):
	seen = {}

	def capture(url, json=None, headers=None, timeout=None):
		seen["headers"] = headers
		return FakeResponse(200, "", payload={"data": {}})

	monkeypatch.setattr(client.requests, "post", capture)
	client.trace.id = "trip_id=42"
	try:
		client.get_response("http://otp/gtfs/v1", "{ __typename }", {})
	finally:
		client.trace.id = None
	assert seen["headers"] == {"X-Correlation-ID": "trip_id=42"}


@pytest.mark.parametrize("lat,lon", [(91, 12), (-91, 0), (55.7, 181), (55.7, -181), ("55.7", 12), (True, 12)])
def test_coordinate_location_validates_its_arguments(lat, lon):
	with pytest.raises(ValueError, match="must be a number in"):
		client.coordinate_location(lat, lon)


def test_coordinate_and_stop_locations_build_otp_inputs():
	assert client.coordinate_location(55.68, 12.57) == {"coordinate": {"latitude": 55.68, "longitude": 12.57}}
	assert client.stop_location("stop:123") == {"stopLocation": {"stopLocationId": "stop:123"}}
	with pytest.raises(ValueError, match="non-empty GTFS id"):
		client.stop_location("  ")


def test_get_all_routes_for_mode_skips_routes_without_a_name(fake_otp):
	_, install = fake_otp
	install({"data": {"routes": [{"shortName": "5C"}, {"shortName": None}, {"shortName": "6A"}]}})
	assert client.get_all_routes_for_mode("BUS") == ["5C", "6A"]


def test_get_all_routes_for_mode_tolerates_a_null_route_list(fake_otp):
	_, install = fake_otp
	install({"data": {"routes": None}})
	assert client.get_all_routes_for_mode("BUS") == []


@pytest.mark.parametrize("mode", ['BUS") { x: __typename } #', "bus", "", "BUS OR RAIL"])
def test_get_all_routes_for_mode_refuses_to_interpolate_a_bad_mode(fake_otp, mode):
	_, install = fake_otp
	install({"data": {"routes": []}})
	with pytest.raises(ValueError, match="mode must be an OTP transit mode name"):
		client.get_all_routes_for_mode(mode)


def test_a_bbox_query_rejects_a_pole_and_a_bad_latitude(fake_otp):
	_, install = fake_otp
	install({"data": {"stopsByBbox": []}})
	with pytest.raises(ValueError, match="undefined at latitude"):
		client.get_stops_by_bbox_query(90.0, 12.0, 500)
	with pytest.raises(ValueError, match="latitude must be a number"):
		client.get_stops_by_bbox_query(95.0, 12.0, 500)
	with pytest.raises(ValueError, match="bbox_buffer_m must be positive"):
		client.get_stops_by_bbox_query(55.68, 12.57, 0)


def test_load_all_candidates_validates_its_arguments(fake_otp):
	_, install = fake_otp
	install(lambda variables: otp_response([]))
	with pytest.raises(ValueError, match="search_window is required"):
		client.load_all_candidates(ORIGIN, DESTINATION, DEPART_TS, search_window=None)
	with pytest.raises(ValueError, match="max_itinerary_candidates must be a positive integer"):
		client.load_all_candidates(ORIGIN, DESTINATION, DEPART_TS, max_itinerary_candidates=0)
	with pytest.raises(ValueError, match="depart_dt must be timezone-aware"):
		client.load_all_candidates(ORIGIN, DESTINATION, pd.Timestamp("2026-11-30T08:00:00"))


def test_a_null_plan_connection_is_named(fake_otp):
	_, install = fake_otp
	install({"data": {"planConnection": None}})
	with pytest.raises(OtpResponseError, match="no data.planConnection"):
		client.load_all_candidates(ORIGIN, DESTINATION, DEPART_TS)


def test_a_response_without_page_info_is_named(fake_otp):
	_, install = fake_otp
	install(otp_response([bus_trip()], page_info=False))
	with pytest.raises(OtpResponseError, match="pageInfo"):
		client.load_all_candidates(ORIGIN, DESTINATION, DEPART_TS)


def test_pagination_walks_forward_then_backward(fake_otp):
	pages = []

	def handler(variables):
		pages.append(sorted(variables))
		if "after" in variables:
			return otp_response([bus_trip("late", start=DEPART + timedelta(minutes=30))], window="PT20M")
		if "before" in variables:
			return otp_response([bus_trip("early", start=DEPART - timedelta(minutes=15))], window="PT20M")
		return otp_response([bus_trip("base")], has_next=True, has_previous=True, window="PT20M")

	_, install = fake_otp
	install(handler)
	candidates = client.load_all_candidates(ORIGIN, DESTINATION, DEPART_TS,
		search_window="PT60M", max_itinerary_candidates=10)

	assert all("after" in page or "before" in page or "first" in page for page in pages)
	assert [page for page in pages if "after" in page]
	assert [page for page in pages if "before" in page]
	# Backward pages are numbered before the plain page, forward ones after it
	starts = candidates.groupby("iteration_id")["start_trip"].first()
	assert (candidates["iteration_id"] < 0).any()
	assert starts.nunique() == candidates["iteration_id"].nunique()


def test_itineraries_starting_outside_the_search_window_are_dropped(fake_otp):
	outside = otp_itinerary([otp_leg("BUS", DEPART + timedelta(hours=3), 20, route="5C", trip="T5C")])

	def handler(variables):
		if "after" in variables:
			return otp_response([outside], window="PT20M")
		return otp_response([bus_trip()], has_next=True, has_previous=False, window="PT20M")

	_, install = fake_otp
	install(handler)
	candidates = client.load_all_candidates(ORIGIN, DESTINATION, DEPART_TS,
		search_window="PT30M", max_itinerary_candidates=10)
	assert candidates["route_short_name"].tolist() == ["5C"]
	assert candidates["iteration_id"].nunique() == 1
