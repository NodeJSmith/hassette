from hassette import App
from hassette.testing import AppTestHarness

AppTestHarness(
    app_cls=App,  # Replace with your App subclass
    # instance_name is required; other keys match your AppConfig fields
    config={"instance_name": "my_app"},
    tmp_path=None,  # Optional: Path | None
    store=None,  # Optional: values written to the app's store before it starts
    restored_entities=None,  # Optional: what declared entities start with
    start_time=None,  # Optional: virtual clock start (Instant | ZonedDateTime)
    timezone=None,  # Optional: IANA zone name the app runs in
    start_app=True,  # Optional: False waits for harness.start_app()
)
