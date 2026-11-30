"""The polyline codec: round trip, and readable failures on bad input."""
import pytest

from pt_network_simulation.otp.parser import decode_polyline, encode_polyline


def test_decodes_googles_reference_example():
	assert decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@") == [
		(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]


@pytest.mark.parametrize("encoded", ["", None])
def test_nothing_encodes_to_no_points(encoded):
	assert decode_polyline(encoded) == []


def test_round_trip_keeps_every_point():
	points = [(55.6761, 12.5683), (55.6722, 12.5733), (55.6687, 12.5812)]
	assert decode_polyline(encode_polyline(points)) == points


def test_round_trip_of_one_point():
	assert decode_polyline(encode_polyline([(0.0, 0.0)])) == [(0.0, 0.0)]


def test_round_trip_across_the_equator_and_the_antimeridian():
	points = [(-33.8688, 151.2093), (-33.9, 151.22)]
	assert decode_polyline(encode_polyline(points)) == points


def test_southern_and_eastern_coordinates_survive_the_round_trip():
	points = [(-33.8688, 151.2093), (-34.0, 151.3)]
	assert decode_polyline(encode_polyline(points)) == points


def test_truncated_first_value_names_the_latitude():
	with pytest.raises(ValueError, match="latitude value at offset 1 has no terminating byte"):
		decode_polyline("~")


def test_truncated_second_value_names_the_longitude():
	# "A" is a complete latitude delta; "~" continues but the string ends
	with pytest.raises(ValueError, match="longitude value at offset 2"):
		decode_polyline("A~")


def test_a_character_outside_the_encoding_alphabet_is_named():
	with pytest.raises(ValueError, match=r"invalid polyline character ' ' at offset 3"):
		decode_polyline("abc def")


def test_decoding_never_raises_index_error():
	# A truncated string used to raise IndexError from inside the decoder
	for encoded in ("~", "A~", "AA~"):
		with pytest.raises(ValueError):
			decode_polyline(encoded)
