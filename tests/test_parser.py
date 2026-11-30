"""Parsing OTP plan responses into the leg frame."""
from datetime import timedelta

import pandas as pd
import pytest

from otp_builders import (CPH, DEPART, GOOGLE_POLYLINE, bus_trip, otp_itinerary, otp_leg,
	otp_response, walk_and_bus)
from pt_network_simulation.otp.errors import OtpResponseError
from pt_network_simulation.otp.parser import (add_leg_times, crow_distance_km, decode_polyline,
	json_to_df, leg_times_millis, stops_json_to_df)


def test_one_row_per_leg_with_the_documented_columns():
	legs = json_to_df(otp_response([walk_and_bus()]))
	assert len(legs) == 2
	for column in ("iteration_id", "leg_id", "start_trip", "end_trip", "mode", "from", "to",
			"distance_km", "duration_min", "leg_geometry", "crow_distance_km"):
		assert column in legs.columns
	assert legs["mode"].tolist() == ["WALK", "BUS"]
	assert legs["leg_id"].tolist() == [0, 1]


def test_itineraries_are_numbered_in_response_order():
	legs = json_to_df(otp_response([bus_trip("5C"), bus_trip("6A", minutes=30)]))
	assert legs["iteration_id"].tolist() == [0, 1]
	assert legs["route_short_name"].tolist() == ["5C", "6A"]


def test_distance_is_km_and_duration_whole_minutes():
	legs = json_to_df(otp_response([otp_itinerary([
		otp_leg("BUS", DEPART, minutes=7, distance=2500, route="5C", trip="T5C")])]))
	row = legs.iloc[0]
	assert row["distance_km"] == 2.5
	assert row["duration_min"] == 7


def test_a_leg_without_geometry_or_cost_still_parses():
	response = otp_response([bus_trip()])
	leg = response["data"]["planConnection"]["edges"][0]["node"]["legs"][0]
	del leg["generalizedCost"]
	leg["legGeometry"] = None
	parsed = json_to_df(response)
	assert parsed["leg_geometry"].isna().all()
	assert parsed["generalized_cost"].isna().all()


def test_null_from_and_to_are_tolerated():
	response = otp_response([bus_trip()])
	leg = response["data"]["planConnection"]["edges"][0]["node"]["legs"][0]
	leg["from"] = None
	leg["to"] = None
	parsed = json_to_df(response)
	assert parsed["from"].isna().all()
	assert parsed["to_gtfs_id"].isna().all()


def test_null_system_notices_become_empty_lists():
	response = otp_response([bus_trip()])
	response["data"]["planConnection"]["edges"][0]["node"]["systemNotices"] = None
	parsed = json_to_df(response)
	assert parsed["system_notice_tag"].tolist() == [[]]


def test_notices_are_carried_on_every_leg():
	response = otp_response([walk_and_bus()], )
	itinerary = response["data"]["planConnection"]["edges"][0]["node"]
	itinerary["systemNotices"] = [{"tag": "no_through_service", "text": "Check the timetable"}]
	parsed = json_to_df(response)
	assert parsed["system_notice_tag"].tolist() == [["no_through_service"], ["no_through_service"]]
	assert parsed["system_notice_text"].tolist() == [["Check the timetable"]] * 2


def test_an_interlined_continuation_is_merged_into_one_leg():
	first = otp_leg("S_TRAIN", DEPART, 10, origin="A", destination="B", route="E", trip="E1",
		distance=5000, cost=100)
	second = otp_leg("S_TRAIN", DEPART + timedelta(minutes=10), 5, origin="B", destination="C",
		route="E", trip="E2", distance=2000, cost=40, interline=True)
	legs = json_to_df(otp_response([otp_itinerary([first, second])]))

	assert len(legs) == 1
	merged = legs.iloc[0]
	assert merged["to"] == "C"
	assert merged["duration_min"] == 15
	assert merged["distance_km"] == 7.0
	assert merged["generalized_cost"] == 140
	assert merged["interlined_route_short_names"] == ["E"]
	assert merged["interlined_trip_short_names"] == ["E2"]
	assert merged["interlined_trip_gtfs_ids"] == ["trip:E2"]
	# Both legs' geometry, in order: polylines are delta-coded and cannot be concatenated as text
	assert decode_polyline(merged["leg_geometry"]) == decode_polyline(GOOGLE_POLYLINE) * 2


def test_interlined_legs_without_geometry_keep_none():
	first = otp_leg("S_TRAIN", DEPART, 10, route="E", trip="E1", geometry=None)
	second = otp_leg("S_TRAIN", DEPART + timedelta(minutes=10), 5, route="E", trip="E2",
		geometry=None, interline=True)
	legs = json_to_df(otp_response([otp_itinerary([first, second])]))
	assert legs["leg_geometry"].isna().all()


def test_crow_distance_matches_the_known_copenhagen_aarhus_distance():
	assert float(crow_distance_km(55.6761, 12.5683, 56.1629, 10.2039)) == pytest.approx(157.4, abs=0.5)


def test_crow_distance_of_identical_points_is_zero():
	assert float(crow_distance_km(55.6761, 12.5683, 55.6761, 12.5683)) == 0.0


def test_crow_distance_of_one_equator_degree():
	assert float(crow_distance_km(0, 0, 0, 1)) == pytest.approx(111.32, abs=0.05)


def test_empty_edges_give_an_empty_frame_with_the_columns():
	legs = json_to_df(otp_response([]))
	assert legs.empty
	assert "crow_distance_km" in legs.columns


def test_a_response_without_plan_connection_is_named():
	with pytest.raises(OtpResponseError, match="no data.planConnection"):
		json_to_df({"data": {}})


def test_add_leg_times_computes_waiting_and_local_departure():
	legs = json_to_df(otp_response([walk_and_bus(walk_minutes=5, bus_minutes=20)]))
	with_times = add_leg_times(legs)
	assert with_times["waitingtime"].tolist() == [0.0, 1.0]
	# 08:00 +01:00 is 09:00 only in summer; the builder's departure is winter time
	assert with_times["otp_leg_depart_time"].tolist() == ["08:00", "08:06"]


def test_add_leg_times_accepts_iso_times_too():
	legs = json_to_df(otp_response([walk_and_bus()]))
	legs["start_leg"] = pd.to_datetime(leg_times_millis(legs["start_leg"]), unit="ms", utc=True)
	legs["end_leg"] = pd.to_datetime(leg_times_millis(legs["end_leg"]), unit="ms", utc=True)
	with_times = add_leg_times(legs)
	# 08:00 +01:00 is 09:00 only in summer; the builder's departure is winter time
	assert with_times["otp_leg_depart_time"].tolist() == ["08:00", "08:06"]


def test_stops_by_bbox_lists_modes_sorted_and_routes_deduplicated():
	response = {"data": {"stopsByBbox": [{
		"gtfsId": "stop:1", "name": "Nørreport", "lat": 55.68, "lon": 12.57,
		"routes": [{"shortName": "5C", "mode": "BUS"}, {"shortName": "M3", "mode": "SUBWAY"},
			{"shortName": "5C", "mode": "BUS"}],
	}]}}
	stops = stops_json_to_df(response)
	row = stops.iloc[0]
	assert row["modes"] == "BUS, SUBWAY"
	assert row["routes"] == "5C, M3"


def test_stops_by_bbox_with_no_stops_is_an_empty_frame():
	stops = stops_json_to_df({"data": {"stopsByBbox": None}})
	assert stops.empty
	assert stops.columns.tolist() == ["stop_gtfsId", "name", "lat", "lon", "modes", "routes"]


def test_departure_time_uses_the_requested_timezone():
	legs = json_to_df(otp_response([walk_and_bus()]))
	utc = add_leg_times(legs, timezone="UTC")
	assert utc["otp_leg_depart_time"].iloc[0] == "07:00"
	assert add_leg_times(legs)["otp_leg_depart_time"].iloc[0] == "08:00"
