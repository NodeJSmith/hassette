from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, is_dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from logging import getLogger
from string import Formatter
from typing import Any, ClassVar, Generic, TypeVar, overload

from pydantic import BaseModel, PydanticSchemaGenerationError, TypeAdapter, ValidationError
from whenever import Date, Instant, OffsetDateTime, PlainDateTime, Time, ZonedDateTime

from hassette.exceptions import UnableToConvertValueError
from hassette.utils.date_utils import assume_tz, convert_datetime_str_to_tz

R = TypeVar("R")
T = TypeVar("T")

ALLOWED_FORMAT_FIELDS = {"value", "from_type", "to_type"}
"""Allowed fields for formatting error messages in type converters."""

TRUE_STRINGS = frozenset({"on", "true", "yes", "1"})
"""Lowercased strings ``from_string_to_bool`` parses as ``True``."""

FALSE_STRINGS = frozenset({"off", "false", "no", "0"})
"""Lowercased strings ``from_string_to_bool`` parses as ``False``."""

LOGGER = getLogger(__name__)

DEFAULT_ERROR_TYPES: tuple[type[BaseException], ...] = (ValueError,)
"""Exceptions a registered converter raises to signal an unconvertible value, unless it names its own."""

DATACLASS_ADAPTER_CACHE_SIZE = 128
"""Dataclass types whose validation adapters stay cached; far more than the dataclasses apps annotate."""


def get_format_fields(string_value: str) -> list[str]:
    """Get the format fields from a string.

    Args:
        string_value: The string to parse.

    Returns:
        A list of format fields (e.g. ["field1", "field2"]).

    Example:
        >>> get_format_fields("Hello, {name}!")
        ['name']
    """
    return [fn for _, fn, _, _ in Formatter().parse(string_value) if fn is not None]


def validate_error_message(error_message: str | None) -> None:
    """Check that a converter's error message only uses the allowed format fields.

    Args:
        error_message: The custom error message to check, or None for no custom message.

    Raises:
        ValueError: If the message references a format field outside ``ALLOWED_FORMAT_FIELDS``.
    """
    if error_message is None:
        return
    invalid_fields = set(get_format_fields(error_message)) - ALLOWED_FORMAT_FIELDS
    if invalid_fields:
        raise ValueError(f"Invalid format fields in error_message: {invalid_fields}")


@dataclass
class TypeConverterEntry(Generic[T, R]):
    """Represents a type conversion function and its associated metadata."""

    func: Callable[[T], R]
    from_type: type[T]
    to_type: type[R]
    error_types: tuple[type[BaseException], ...] = DEFAULT_ERROR_TYPES
    error_message: str | None = None


@overload
def register_type_converter_fn(fn: Callable[[T], R]) -> Callable[[T], R]: ...


@overload
def register_type_converter_fn(
    fn: None = None,
    *,
    error_message: str | None = None,
    error_types: tuple[type[BaseException], ...] = DEFAULT_ERROR_TYPES,
) -> Callable[[Callable[[T], R]], Callable[[T], R]]: ...


def register_type_converter_fn(
    fn: Callable[[T], R] | None = None,
    *,
    error_message: str | None = None,
    error_types: tuple[type[BaseException], ...] = DEFAULT_ERROR_TYPES,
) -> Callable[[T], R] | Callable[[Callable[[T], R]], Callable[[T], R]]:
    """Register a type conversion function with the TypeRegistry.

    Can be used as:

        @register_type_converter_fn
        def convert_x(value: T) -> R: ...

    or:

        @register_type_converter_fn(error_message="failed to convert X")
        def convert_x(value: T) -> R: ...

    The converter must take a parameter named `value` and annotate both it and its return type; the
    annotations determine the source and target types the converter is registered under.

    Args:
        fn: The converter function, when used as a bare decorator.
        error_message: Optional custom error message if conversion fails.
        error_types: Tuple of exception types to catch and wrap in UnableToConvertValueError.

    Returns:
        The converter function unchanged, or a decorator that registers it when called with keyword arguments.

    Raises:
        TypeError: If the converter has no annotated parameter named `value` or no return annotation.
    """
    validate_error_message(error_message)

    def decorator(func: Callable[[T], R]) -> Callable[[T], R]:
        if "value" not in func.__annotations__ or "return" not in func.__annotations__:
            raise TypeError(
                f"{func.__qualname__} must annotate a parameter named 'value' and its return type "
                "to be registered as a type converter"
            )
        from_type = func.__annotations__["value"]
        to_type = func.__annotations__["return"]
        TypeRegistry.register(
            TypeConverterEntry(
                func=func, from_type=from_type, to_type=to_type, error_message=error_message, error_types=error_types
            )
        )
        return func

    # Used as bare @register_type_converter_fn
    if fn is not None:
        return decorator(fn)

    # Used as @register_type_converter_fn(...)
    return decorator


def register_simple_type_converter(
    from_type: type[T],
    to_type: type[R],
    fn: Callable[[T], R] | None = None,
    error_message: str | None = None,
    error_types: tuple[type[BaseException], ...] = DEFAULT_ERROR_TYPES,
) -> None:
    """Register a simple type conversion function from a non-user defined function, such as a constructor.

    Args:
        from_type: The source type to convert from.
        to_type: The target type to convert to.
        fn: The function to use for conversion. If None, the target type constructor is used.
        error_message: Optional custom error message if conversion fails.
        error_types: Tuple of exception types to catch and wrap in UnableToConvertValueError.

    Example:
        register_simple_type_converter(int, float, error_message="Failed to convert int to float")
        register_simple_type_converter(ZonedDateTime, str, fn=ZonedDateTime.format_iso)
    """
    validate_error_message(error_message)

    fn = fn or (lambda x: to_type(x))  # pyright: ignore[reportCallIssue]

    TypeRegistry.register(
        TypeConverterEntry(
            func=fn,
            from_type=from_type,
            to_type=to_type,
            error_message=error_message,
            error_types=error_types,
        )
    )


class TypeRegistry:
    """Registry for converting between types, used by State models and the Dependency Injection system."""

    conversion_map: ClassVar[dict[tuple[type[Any], type[Any]], TypeConverterEntry[Any, Any]]] = {}

    @classmethod
    def register(cls, type_converter: TypeConverterEntry[Any, Any]) -> None:
        """Register a type converter in the registry."""
        from_type = type_converter.from_type
        to_type = type_converter.to_type
        key = (from_type, to_type)
        if key in cls.conversion_map:
            LOGGER.warning("Overwriting existing conversion from %s to %s", from_type.__name__, to_type.__name__)
        cls.conversion_map[key] = type_converter

    def convert(self, value: Any, to_type: type[Any] | tuple[type[Any], ...] | Any) -> Any:
        """Convert a raw value to a target Python type.

        Args:
            value: The raw value to convert.
            to_type: The target Python type, a tuple of types to try in order, or `typing.Any` to return the value
                unchanged.

        Returns:
            The converted value.
        """
        # handle tuple: plain strings (every raw HA value) are tried against each type in
        # declared order, first success winning; any other value already matching a member,
        # including str subclasses like StrEnum, is kept as-is so it is never lossily re-converted.
        if isinstance(to_type, tuple):
            if type(value) is not str and isinstance(value, to_type):
                return value

            for tt in to_type:
                with suppress(UnableToConvertValueError):
                    return self.convert(value, tt)
            raise UnableToConvertValueError(f"Unable to convert {value!r} to any of the types {to_type}")

        # handle single type

        if to_type is Any:
            return value

        from_type = type(value)

        if to_type is from_type:
            return value

        if value is None:
            return value

        if to_type is type(None):
            LOGGER.debug("Not attempting to convert %r to NoneType", value)
            raise UnableToConvertValueError(f"Cannot convert {value!r} to NoneType")

        key = (from_type, to_type)

        # Not in our map: validate into a model or dataclass target (e.g. a custom HA event's JSON data) rather
        # than calling it, since a dataclass constructor would take a lone raw value as its first field.
        if key not in self.conversion_map and isinstance(to_type, type):
            try:
                if issubclass(to_type, BaseModel):
                    return to_type.model_validate(value)
                if is_dataclass(to_type):
                    return dataclass_adapter(to_type).validate_python(value)
            except (ValidationError, PydanticSchemaGenerationError) as exc:
                # pydantic's text names each failing field (and its input), or the field type it has no schema
                # for, so it is the message.
                raise UnableToConvertValueError(str(exc)) from exc

        # Not in our map: attempt to just convert using the target as a constructor
        if key not in self.conversion_map:
            try:
                new_value = to_type(value)
            except Exception as exc:
                raise UnableToConvertValueError(f"Unable to convert {value!r} to {to_type}") from exc
            LOGGER.debug(
                "Converted %r (%s) to %r (%s) using constructor",
                value,
                type(value).__name__,
                new_value,
                to_type.__name__,
            )
            return new_value

        entry = self.conversion_map[key]

        try:
            new_value = entry.func(value)
            LOGGER.debug(
                "Converted %r (%s) to %r (%s) using registered converter %s",
                value,
                type(value).__name__,
                new_value,
                to_type.__name__,
                entry.func.__name__,
            )
            return new_value
        except entry.error_types as exc:
            # Only a user-supplied template is formatted: the default message embeds the raw value,
            # which may itself contain braces.
            if entry.error_message:
                err_msg = entry.error_message
                if get_format_fields(err_msg):
                    err_msg = err_msg.format(value=value, from_type=from_type, to_type=to_type)
            else:
                err_msg = f"Error converting {value!r} ({type(value).__name__}) to {to_type.__name__}"

            LOGGER.debug("Error converting %r (%s) to %s: %s", value, type(value).__name__, to_type.__name__, err_msg)

            raise UnableToConvertValueError(err_msg) from exc
        except Exception as exc:
            raise RuntimeError(f"Error converting {value!r} ({type(value).__name__}) to {to_type.__name__}") from exc

    def list_conversions(self) -> list[tuple[type, type, TypeConverterEntry[Any, Any]]]:
        """List all registered type conversions.

        Returns a sorted list of all registered type conversions with their metadata.
        Useful for debugging and inspection of available converters.

        Returns:
            List of (from_type, to_type, entry) tuples sorted by from_type name then to_type name.

        Example:
            ```python
            from hassette import TYPE_REGISTRY

            conversions = TYPE_REGISTRY.list_conversions()
            for from_type, to_type, entry in conversions:
                print(f"{from_type.__name__} → {to_type.__name__}: {entry.func.__name__}")
            ```
        """
        return sorted(
            ((from_type, to_type, entry) for (from_type, to_type), entry in self.conversion_map.items()),
            key=lambda x: (x[0].__name__, x[1].__name__),
        )


# stdlib classes
register_simple_type_converter(Decimal, float)
register_simple_type_converter(Decimal, int)
register_simple_type_converter(float, Decimal, error_types=(ValueError, InvalidOperation))
register_simple_type_converter(float, int)
register_simple_type_converter(float, str)
register_simple_type_converter(int, float)
register_simple_type_converter(bool, str)
register_simple_type_converter(int, str)
register_simple_type_converter(str, Decimal, error_types=(ValueError, InvalidOperation))
register_simple_type_converter(str, float)
register_simple_type_converter(str, int)


# non-stdlib classes
register_simple_type_converter(str, Date, fn=Date.parse_iso)
register_simple_type_converter(str, Time, fn=Time.parse_iso)
register_simple_type_converter(str, OffsetDateTime, fn=OffsetDateTime.parse_iso)
register_simple_type_converter(str, PlainDateTime, fn=PlainDateTime.parse_iso)
register_simple_type_converter(Time, time, fn=Time.to_stdlib)
register_simple_type_converter(Time, str, fn=Time.format_iso)
register_simple_type_converter(ZonedDateTime, Instant, fn=ZonedDateTime.to_instant)
register_simple_type_converter(ZonedDateTime, PlainDateTime, fn=ZonedDateTime.to_plain)
register_simple_type_converter(ZonedDateTime, str, fn=ZonedDateTime.format_iso)

# more complex converters


@register_type_converter_fn(error_message="String must be a datetime-like value, got {from_type}")
def from_string_to_zoned_date_time(value: str) -> ZonedDateTime:
    """Parse a datetime, naive ISO datetime, or ISO date string into a ``ZonedDateTime``.

    Results use the configured timezone (or the system timezone if none is set); a bare date becomes midnight.

    Raises:
        ValueError: If the string matches none of the supported formats.
    """
    with suppress(ValueError):
        return convert_datetime_str_to_tz(value)
    with suppress(ValueError):
        return assume_tz(PlainDateTime.parse_iso(value))
    with suppress(ValueError):
        return assume_tz(Date.parse_iso(value).at(Time(0, 0, 0, nanosecond=0)))
    raise ValueError


@register_type_converter_fn(error_message="String must be a time-like value, got {from_type}")
def from_string_to_stdlib_time(value: str) -> time:
    """Parse an ISO time string into a stdlib ``time``.

    Raises:
        ValueError: If the string is not a valid ISO time.
    """
    return Time.parse_iso(value).to_stdlib()


@register_type_converter_fn(error_message="String must be a date-like value, got {from_type}")
def from_string_to_stdlib_date(value: str) -> date:
    """Parse an ISO date string into a stdlib ``date``.

    Raises:
        ValueError: If the string is not a valid ISO date.
    """
    return Date.parse_iso(value).to_stdlib()


@register_type_converter_fn(error_message="String must be a datetime-like value, got {from_type}")
def from_string_to_stdlib_datetime(value: str) -> datetime:
    """Parse a datetime-like string into a timezone-aware stdlib ``datetime``.

    Raises:
        ValueError: If the string matches none of the formats ``from_string_to_zoned_date_time`` accepts.
    """
    return from_string_to_zoned_date_time(value).to_stdlib()


@register_type_converter_fn(error_message="String must be a boolean-like value, got {from_type}")
def from_string_to_bool(value: str) -> bool:
    """Parse an ``on``/``off``, ``true``/``false``, ``yes``/``no``, or ``1``/``0`` string into a bool, ignoring case.

    Raises:
        ValueError: If the string is not one of the recognized values.
    """
    lower_val = value.lower()
    if lower_val in TRUE_STRINGS:
        return True
    if lower_val in FALSE_STRINGS:
        return False
    raise ValueError


TYPE_REGISTRY = TypeRegistry()


@lru_cache(maxsize=DATACLASS_ADAPTER_CACHE_SIZE)
def dataclass_adapter(tp: type) -> TypeAdapter[Any]:
    """Return the `TypeAdapter` for dataclass `tp`, cached because building its schema is costly.

    Bounded so the classes an app hot reload replaces are evicted instead of kept alive.
    """
    return TypeAdapter(tp)
