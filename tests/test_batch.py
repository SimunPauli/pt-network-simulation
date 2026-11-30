"""Batch runs: order, isolation of failing trips, and the per-trip trace id."""
import pandas as pd
import pytest

from otp_builders import DEPART, direct_walk_response, two_route_response
from pt_network_simulation.choice_set import batch
from pt_network_simulation.choice_set.batch import generate_choice_sets
from pt_network_simulation.choice_set.generate_alternatives import CHOICE_SET_COLUMNS
from pt_network_simulation.otp import client

ORIGIN = {"coordinate": {"latitude": 55.68, "longitude": 12.57}}
DESTINATION = {"coordinate": {"latitude": 55.69, "longitude": 12.58}}
DEPART_TS = pd.Timestamp(DEPART)


def trips(*trip_ids):
	return [dict(trip_id=trip_id, origin=ORIGIN, destination=DESTINATION, depart_dt=DEPART_TS,
		access_mode="WALK", egress_mode="WALK") for trip_id in trip_ids]


@pytest.fixture
def two_route_otp(fake_otp):
	_, install = fake_otp

	def handler(variables):
		if variables["modes"].get("directOnly"):
			return direct_walk_response(km=2000)
		return two_route_response()

	install(handler)
	return fake_otp


def test_trips_come_back_in_input_order(two_route_otp, config):
	choice_sets = generate_choice_sets(trips("a", "b", "c"), config, max_workers=3)
	assert choice_sets["trip_id"].drop_duplicates().tolist() == ["a", "b", "c"]


def test_every_trip_gets_its_alternatives(two_route_otp, config):
	choice_sets = generate_choice_sets(trips("a", "b"), config, max_workers=2)
	assert choice_sets.groupby("trip_id")["alt_id"].nunique().tolist() == [2, 2]


def test_a_failing_trip_is_skipped_and_the_others_are_kept(two_route_otp, config, capsys):
	broken = dict(trip_id="broken", origin={"nonsense": True}, destination=DESTINATION,
		depart_dt=DEPART_TS, access_mode="WALK", egress_mode="WALK")
	choice_sets = generate_choice_sets([trips("ok")[0], broken, trips("late")[0]], config, max_workers=2)

	assert choice_sets["trip_id"].drop_duplicates().tolist() == ["ok", "late"]
	assert "Skipping trip_id broken" in capsys.readouterr().out


def test_no_trips_gives_an_empty_frame_with_the_columns(config):
	choice_sets = generate_choice_sets([], config)
	assert choice_sets.empty
	assert choice_sets.columns.tolist() == CHOICE_SET_COLUMNS


def test_the_trace_id_is_set_per_trip_and_cleared_afterwards(two_route_otp, config, monkeypatch):
	seen = []
	original = batch.trip_choice_set

	def record(*args, **kwargs):
		seen.append(getattr(client.trace, "id", None))
		return original(*args, **kwargs)

	monkeypatch.setattr(batch, "trip_choice_set", record)
	generate_choice_sets(trips("a", "b"), config, max_workers=1)

	assert seen == ["trip_id=a", "trip_id=b"]
	assert getattr(client.trace, "id", None) is None


def test_parallel_trips_do_not_interleave_their_output(two_route_otp, config, capsys):
	generate_choice_sets(trips("a", "b", "c"), config, max_workers=3)
	out = capsys.readouterr().out
	# Each trip's block is printed whole: the header appears once per trip, in order
	assert out.count("trip_id a: ") == 1
	assert out.index("trip_id: a") < out.index("trip_id: b") < out.index("trip_id: c")
