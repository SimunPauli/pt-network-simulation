"""Deduplication after pagination: real duplicates collapse, real alternatives do not."""
import pandas as pd

from otp_builders import DEPART, bus_trip, otp_itinerary, otp_leg, otp_response
from pt_network_simulation.otp.parser import deduplicate_itineraries, json_to_df


def legs_of(*itineraries):
	return json_to_df(otp_response(list(itineraries)))


def test_the_same_itinerary_from_two_pages_collapses():
	itinerary = bus_trip()
	legs = legs_of(itinerary, itinerary)
	assert legs["iteration_id"].nunique() == 2

	deduped = deduplicate_itineraries(legs)
	assert deduped["iteration_id"].nunique() == 1


def test_the_copy_closest_to_the_plain_query_wins():
	itinerary = bus_trip()
	legs = legs_of(bus_trip("6A", minutes=30), itinerary, itinerary)
	# Move the duplicate copy to a backward-page id
	legs["iteration_id"] = legs["iteration_id"].map({0: 7, 1: 0, 2: -3})

	deduped = deduplicate_itineraries(legs)
	assert set(deduped["iteration_id"]) == {7, 0}
	assert "5C" in deduped["route_short_name"].tolist()


def test_a_non_negative_id_wins_a_tie():
	itinerary = bus_trip()
	legs = legs_of(itinerary, itinerary)
	legs["iteration_id"] = legs["iteration_id"].map({0: -4, 1: 4})

	assert set(deduplicate_itineraries(legs)["iteration_id"]) == {4}


def test_two_routes_leaving_and_arriving_in_the_same_minute_are_both_kept():
	"""Regression: the key used to be (start, end), which dropped one of two parallel lines."""
	bus = otp_itinerary([otp_leg("BUS", DEPART, 20, origin="O", destination="D",
		route="5C", trip="T5C")])
	metro = otp_itinerary([otp_leg("SUBWAY", DEPART, 20, origin="O", destination="D",
		route="M3", trip="TM3")])
	legs = legs_of(bus, metro)
	assert legs["iteration_id"].nunique() == 2

	deduped = deduplicate_itineraries(legs)
	assert deduped["iteration_id"].nunique() == 2
	assert sorted(deduped["route_short_name"]) == ["5C", "M3"]


def test_different_boarding_stops_on_one_route_are_different_itineraries():
	first = otp_itinerary([otp_leg("BUS", DEPART, 20, origin="A", destination="D",
		route="5C", trip="T5C")])
	second = otp_itinerary([otp_leg("BUS", DEPART, 20, origin="B", destination="D",
		route="5C", trip="T5C")])
	assert deduplicate_itineraries(legs_of(first, second))["iteration_id"].nunique() == 2


def test_different_arrivals_are_different_itineraries():
	fast = otp_itinerary([otp_leg("BUS", DEPART, 18, route="5C", trip="T5C")])
	slow = otp_itinerary([otp_leg("BUS", DEPART, 22, route="5C", trip="T5C")])
	assert deduplicate_itineraries(legs_of(fast, slow))["iteration_id"].nunique() == 2


def test_unique_itineraries_are_left_alone():
	legs = legs_of(bus_trip("5C"), bus_trip("6A", minutes=30))
	deduped = deduplicate_itineraries(legs)
	assert len(deduped) == len(legs)
	assert deduped["route_short_name"].tolist() == ["5C", "6A"]


def test_an_empty_frame_comes_back_empty():
	empty = json_to_df(otp_response([]))
	assert deduplicate_itineraries(empty).empty
	assert isinstance(deduplicate_itineraries(pd.DataFrame()), pd.DataFrame)
