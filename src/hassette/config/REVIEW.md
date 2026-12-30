# REVIEW.md — config/

## Cross-Group Validators
Does every new config field that references another group's field have a
cross-group validator? `src/hassette/config/config.py` has
`validate_log_retention_days` ensuring `logging.log_retention_days <=
database.retention_days`, and `src/hassette/config/database_models.py` has
`validate_framework_retention_days`.
Is there a similar invariant missing for the new field?

## Dev-Mode Overrides
Does `src/hassette/config/defaults.py` include a dev-mode override for the new
field when it has different dev/prod semantics? `model_post_init` in
`src/hassette/config/config.py` applies dev defaults from `get_defaults_dict()`
only when the field is not in `model_fields_set` — a field with no dev default
silently uses the production value in development.

## Secret Masking
When a new `SecretStr` field is added to a config model (`models.py`, `web_models.py`,
`database_models.py`), is it
covered by `build_config_view()` in `src/hassette/web/config_view.py`'s
schema-driven masking (`format: password` / `writeOnly`)? `ExcludeExtrasMixin`
only strips undeclared extras — declared secrets are masked by the config view
builder, not by the mixin.

## Setting Presentation
Does every new setting carry `setting_ui(group, label)` and open its docstring with
one plain sentence saying what the code does? `tests/unit/web/test_config_metadata.py`
checks the shape, not the truth.

## File-Relative Paths
Is a new path-valued field in `config.py` or a config model module typed `Path` or `Path | None`? Relative paths
from a config file are anchored to that file's directory only for fields
`is_path_annotation()` in `src/hassette/config/classes.py` recognizes. A path
typed `str`, `list[Path]`, or another union silently resolves against the
working directory instead.
