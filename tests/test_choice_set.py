"""Choice-set building: ranking, grouping, the round search, and the end-to-end trip."""
import random
from datetime import timedelta

import pandas as pd
import pytest

from otp_builders import (DEPART, bus_trip, direct_walk_response, otp_itinerary, otp_leg,
	otp_response, two_route_response, walk_and_bus)
from pt_network_simulation.choice_set.generate_alternatives import (ALTERNATIVE_KEYS,
	CHOICE_SET_COLUMNS, _fastest_routes, _line_group_route, build_choice_set, choice_set_summary,
	print_choice_set, search_rounds, trip_candidates, trip_choice_set)
from pt_network_simulation.otp import client
from pt_network_simulation.otp.parser import json_to_df

ORIGIN = {"coordinate": {"latitude": 55.68, "longitude": 12.57}}
DESTINATION = {"coordinate": {"latitude": 55.69, "longitude": 12.58}}
DEPART_TS = pd.Timestamp(DEPART)


@pytest.mark.parametrize("mode,name,expected", [
	("BUS", "5C", None),
	("SUBWAY", "M2", "M1"),
	("SUBWAY", "m4", "M3"),
	("SUBWAY", "M1", "M1"),
	("S_TRAIN", "E", "S_TRAIN"),
	("S_TRAIN", "F", "F"),
	("RAIL", "RE", "RE"),
	("WALK", None, None),
])
def test_line_group_routes(mode, name, expected):
	assert _line_group_route(mode, name) == expected


def test_the_candidate_closest_to_the_departure_is_ranked_first():
	legs = json_to_df(otp_response([
		bus_trip("6A", start=DEPART + timedelta(minutes=12)),
		bus_trip("5C", start=DEPART),
	]))
	choice_set = build_choice_set("t1", legs, ALTERNATIVE_KEYS["routes"], DEPART_TS)

	assert choice_set["alt_id"].drop_duplicates().tolist() == [1, 2]
	assert choice_set.loc[choice_set["alt_id"] == 1, "route_short_name"].iloc[0] == "5C"


def test_waiting_counts_towards_the_score():
	# Both leave at the same minute; the one that waits 10 minutes at the stop scores worse
	quick = otp_itinerary([otp_leg("BUS", DEPART, 20, route="5C", trip="T5C")])
	waiting = otp_itinerary([
		otp_leg("WALK", DEPART, 2, origin="O", destination="S", distance=200),
		otp_leg("BUS", DEPART + timedelta(minutes=12), 20, origin="S", destination="D",
			route="6A", trip="T6A"),
	])
	choice_set = build_choice_set("t1", json_to_df(otp_response([waiting, quick])),
		ALTERNATIVE_KEYS["routes"], DEPART_TS)
	assert choice_set.loc[choice_set["alt_id"] == 1, "route_short_name"].iloc[0] == "5C"


def test_two_departures_of_one_line_are_one_alternative_under_routes():
	legs = json_to_df(otp_response([
		bus_trip("5C", start=DEPART),
		bus_trip("5C", start=DEPART + timedelta(minutes=10)),
	]))
	choice_set = build_choice_set("t1", legs, ALTERNATIVE_KEYS["routes"], DEPART_TS)
	assert choice_set["alt_id"].nunique() == 1


def test_the_trip_key_keeps_every_departure():
	legs = json_to_df(otp_response([
		bus_trip("5C", start=DEPART),
		bus_trip("5C", start=DEPART + timedelta(minutes=10)),
	]))
	choice_set = build_choice_set("t1", legs, ALTERNATIVE_KEYS["trip"], DEPART_TS)
	assert choice_set["alt_id"].nunique() == 2


def test_the_chosen_itinerary_is_alt_zero_and_sets_coverage():
	chosen_legs = json_to_df(otp_response([bus_trip("5C")]))
	candidates = json_to_df(otp_response([bus_trip("5C"), bus_trip("6A", minutes=30)]))
	choice_set = build_choice_set("t1", candidates, ALTERNATIVE_KEYS["routes_stops"],
		DEPART_TS, chosen_legs)

	assert choice_set["alt_id"].min() == 0
	assert choice_set.loc[choice_set["alt_id"] == 0, "is_chosen"].iloc[0] == 1
	assert choice_set["coverage"].iloc[0] == 1
	# The candidates sharing the chosen key were dropped, the other route stayed
	assert choice_set.loc[choice_set["alt_id"] > 0, "route_short_name"].tolist() == ["6A"]


def test_a_chosen_line_without_its_own_candidate_is_uncovered():
	chosen_legs = json_to_df(otp_response([bus_trip("9X", origin="Q", destination="R")]))
	candidates = json_to_df(otp_response([bus_trip("5C")]))
	choice_set = build_choice_set("t1", candidates, ALTERNATIVE_KEYS["routes_stops"],
		DEPART_TS, chosen_legs)
	assert choice_set["coverage"].iloc[0] == 0


def test_a_car_chosen_leg_gets_no_coverage_column():
	chosen_legs = pd.DataFrame([
		{"leg_id": 0, "mode": "CAR", "start_trip": DEPART.isoformat(), "distance_km": 4.2},
	])
	choice_set = build_choice_set("t1", json_to_df(otp_response([bus_trip()])),
		ALTERNATIVE_KEYS["routes"], DEPART_TS, chosen_legs)
	assert choice_set["alt_id"].min() == 0
	assert "coverage" not in choice_set.columns


def test_no_alternatives_gives_an_empty_frame_with_the_columns():
	choice_set = build_choice_set("t1", json_to_df(otp_response([])), ALTERNATIVE_KEYS["routes"], DEPART_TS)
	assert choice_set.empty
	assert choice_set.columns.tolist() == CHOICE_SET_COLUMNS


def test_fastest_itineraries_routes():
	legs = json_to_df(otp_response([
		bus_trip("slow", start=DEPART),
		bus_trip("fast", start=DEPART + timedelta(minutes=2), minutes=5),
	]))
	assert _fastest_routes(legs) == ["route:fast"]
	assert _fastest_routes(json_to_df(otp_response([]))) == []


def test_a_targeted_chain_peels_the_fastest_route_and_reuses_a_repeated_round():
	base = json_to_df(otp_response([bus_trip("5C"), bus_trip("M3", start=DEPART + timedelta(minutes=2), minutes=3)]))
	calls = []

	def query(**arguments):
		calls.append(arguments)
		return base.copy()

	candidates = search_rounds(query, base, None, [("targeted", "all", None), ("targeted", "all", None)])
	assert calls == [{"exclude_routeids": ["route:M3"]}]
	assert set(candidates["search_round"]) == {0, 1}


def test_an_exclude_stops_round_draws_one_stop_and_labels_it():
	base = json_to_df(otp_response([walk_and_bus("5C")]))
	calls = []

	def query(**arguments):
		calls.append(arguments)
		return base.copy()

	candidates = search_rounds(query, base, None, [("stops", 1, random.Random(0))])
	assert len(calls) == 1
	excluded = calls[0]["exclude_stopids"]
	assert len(excluded) == 1
	label = candidates.loc[candidates["search_round"] == 1, "search_variation"].iloc[0]
	assert label.startswith("stops: ")


def test_a_round_that_finds_nothing_leaves_the_candidates_alone():
	base = json_to_df(otp_response([bus_trip()]))

	def query(**arguments):
		return json_to_df(otp_response([]))

	candidates = search_rounds(query, base, None, [("routes", 1, random.Random(0))])
	assert set(candidates["search_round"]) == {0}


def test_the_end_to_end_trip_builds_both_alternatives(fake_otp, config):
	_, install = fake_otp

	def handler(variables):
		if variables["modes"].get("directOnly"):
			return direct_walk_response(km=2000)
		return two_route_response()

	install(handler)
	choice_set = trip_choice_set("t1", ORIGIN, DESTINATION, DEPART_TS, "WALK", "WALK", config)

	assert choice_set["alt_id"].drop_duplicates().tolist() == [1, 2]
	assert choice_set["direct_walk_km"].iloc[0] == 2.0
	assert set(choice_set["route_short_name"].dropna()) == {"5C", "M3"}
	assert choice_set["trip_id"].unique().tolist() == ["t1"]


def test_an_itinerary_walking_as_far_as_the_direct_walk_is_dropped(fake_otp, config):
	_, install = fake_otp
	# The only transit itinerary walks 2 km, exactly the direct walk's distance
	walking = otp_itinerary([
		otp_leg("WALK", DEPART, 30, origin="O", destination="S", distance=2000),
		otp_leg("BUS", DEPART + timedelta(minutes=31), 10, origin="S", destination="D",
			route="5C", trip="T5C", distance=6000),
	])

	def handler(variables):
		if variables["modes"].get("directOnly"):
			return direct_walk_response(km=2000)
		return otp_response([walking])

	install(handler)
	choice_set = trip_choice_set("t1", ORIGIN, DESTINATION, DEPART_TS, "WALK", "WALK", config)
	assert choice_set.empty
	assert "direct_walk_km" in choice_set.columns


def test_the_end_to_end_trip_with_a_chosen_itinerary(fake_otp, config):
	_, install = fake_otp

	def handler(variables):
		if variables["modes"].get("directOnly"):
			return direct_walk_response(km=3000)
		return two_route_response()

	install(handler)
	chosen_legs = json_to_df(otp_response([walk_and_bus("5C")]))
	choice_set = trip_choice_set("t1", ORIGIN, DESTINATION, DEPART_TS, "WALK", "WALK", config,
		chosen_legs=chosen_legs)

	assert choice_set["alt_id"].min() == 0
	assert "coverage" in choice_set.columns
	assert choice_set.loc[choice_set["alt_id"] == 1, "route_short_name"].dropna().tolist() == ["M3"]


def test_the_config_debug_profile_defaults_for_older_configs(fake_otp, config):
	_, install = fake_otp
	install(lambda variables: direct_walk_response() if variables["modes"].get("directOnly") else two_route_response())
	older = {**config, "choice_set": {k: v for k, v in config["choice_set"].items() if k != "debug_profile"}}
	candidates, _ = trip_candidates("t1", ORIGIN, DESTINATION, DEPART_TS, "WALK", "WALK", older)
	assert not candidates.empty


def test_print_choice_set_handles_a_choice_set_without_rounds(capsys):
	legs = json_to_df(otp_response([bus_trip()]))
	choice_set = build_choice_set("t1", legs, ALTERNATIVE_KEYS["routes"], DEPART_TS)
	print_choice_set(choice_set)
	printed = capsys.readouterr().out
	assert "alt_id 1" in printed
	assert "round not recorded" in printed


def test_choice_set_summary_counts_trips_and_alternatives():
	choice_sets = pd.concat([
		build_choice_set("a", json_to_df(otp_response([bus_trip("5C"), bus_trip("6A", minutes=30)])),
			ALTERNATIVE_KEYS["routes"], DEPART_TS),
		build_choice_set("b", json_to_df(otp_response([bus_trip("5C")])),
			ALTERNATIVE_KEYS["routes"], DEPART_TS),
	], ignore_index=True)
	summary = choice_set_summary(choice_sets)
	row = summary.iloc[0]
	assert row["group"] == "all"
	assert row["trips"] == 2
	assert row["n_alternatives_mean"] == 1.5
	assert row["n_alternatives_p100"] == 2
	assert row["no_otp_itinerary"] == 0


def test_choice_set_summary_splits_by_group():
	choice_sets = pd.concat([
		build_choice_set("a", json_to_df(otp_response([bus_trip("5C"), bus_trip("6A", minutes=30)])),
			ALTERNATIVE_KEYS["routes"], DEPART_TS),
		build_choice_set("b", json_to_df(otp_response([bus_trip("5C")])),
			ALTERNATIVE_KEYS["routes"], DEPART_TS),
	], ignore_index=True)
	groups = pd.Series({"a": "commute", "b": "other"})
	summary = choice_set_summary(choice_sets, groups)
	assert summary["group"].tolist() == ["all", "commute", "other"]
	assert summary.loc[summary["group"] == "commute", "trips"].iloc[0] == 1


def test_two_lines_leaving_in_the_same_minute_both_reach_the_choice_set(fake_otp, config):
	"""Regression for the dedupe key: same departure and arrival, different route."""
	_, install = fake_otp

	def handler(variables):
		if variables["modes"].get("directOnly"):
			return direct_walk_response(km=2000)
		return otp_response([
			bus_trip("5C", start=DEPART),
			bus_trip("M3", start=DEPART, minutes=20),
		])

	install(handler)
	choice_set = trip_choice_set("t1", ORIGIN, DESTINATION, DEPART_TS, "WALK", "WALK", config)
	assert sorted(choice_set["route_short_name"].dropna()) == ["5C", "M3"]
