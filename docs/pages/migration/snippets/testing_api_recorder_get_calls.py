call = harness.api_recorder.get_calls("turn_on")[0]
assert call.method == "turn_on"
assert call.kwargs["entity_id"] == "light.kitchen"
