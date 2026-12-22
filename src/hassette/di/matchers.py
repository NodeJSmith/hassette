"""Built-in `ParameterMatcher` implementations.

`TypeMatcher` matches bare type annotations (including subclasses). `AnnotatedMatcher`
matches `Annotated[T, metadata]` annotations.
"""

import inspect
import os
from dataclasses import dataclass
from typing import get_args
from warnings import warn

from hassette.utils.stack_frames import HASSETTE_PACKAGE_DIR
from hassette.utils.type_utils import (
    get_type_and_details,
    is_annotated_type,
    is_subclass_of,
    is_union,
    normalize_annotation,
    unwrap_type_alias,
)

from .types import AnnotationDetails, InjectionParam, identity

# The trailing separator keeps a sibling directory such as ``hassette_extras`` from matching.
_HASSETTE_FILE_PREFIXES = (f"{HASSETTE_PACKAGE_DIR}{os.sep}",)


@dataclass(frozen=True, slots=True)
class TypeMatcher:
    """Matches parameters whose (unwrapped) annotation is `match_type` or a subclass of it.

    Parameterized generics (e.g. `Event[EventPayload[Any]]`) are unwrapped to their origin before the
    subclass check. Union members are unwrapped the same way, so `AnyEvent | None` matches `Event`. A PEP 695
    type alias is unwrapped to its value first, so `type MyEvent = Event` matches too.
    """

    match_type: type

    def match(self, param: inspect.Parameter) -> InjectionParam | None:
        """Match `param` when its annotation, or any union member, is `match_type` or a subclass.

        Args:
            param: The parameter to inspect.

        Returns:
            An `InjectionParam` that passes the source object through unchanged, or `None` when the
            parameter is unannotated or its annotation does not match.
        """
        annotation = param.annotation
        if annotation is inspect.Parameter.empty:
            return None

        annotation = unwrap_type_alias(annotation)

        matched = is_subclass_of(annotation, self.match_type)
        if not matched and is_union(annotation):
            matched = any(is_subclass_of(arg, self.match_type) for arg in get_args(annotation))

        if not matched:
            return None

        return InjectionParam(
            name=param.name,
            source_type=self.match_type,
            target_type=annotation,
            extractor=identity,
        )


@dataclass(frozen=True, slots=True)
class AnnotatedMatcher:
    """Matches `Annotated[T, metadata]` parameters.

    `metadata` may be an `AnnotationDetails` instance or a bare callable extractor - bare
    callables are auto-wrapped into `AnnotationDetails(extractor=metadata)`. Any other
    metadata shape emits a warning and is treated as a non-match.
    """

    source_type: type

    def match(self, param: inspect.Parameter) -> InjectionParam | None:
        """Match `param` when it is annotated `Annotated[T, metadata]` with usable metadata.

        Args:
            param: The parameter to inspect.

        Returns:
            An `InjectionParam` that reads from `source_type` using the metadata's extractor and
            converter, or `None` when the parameter is unannotated, not `Annotated`, or carries
            metadata that is neither `AnnotationDetails` nor callable (the last case also warns).
        """
        annotation = param.annotation
        if annotation is inspect.Parameter.empty:
            return None

        if not is_annotated_type(annotation):
            return None

        type_details = get_type_and_details(annotation)
        if type_details is None:
            return None

        inner_type, metadata = type_details

        if isinstance(metadata, AnnotationDetails):
            details = metadata
        elif callable(metadata):
            details = AnnotationDetails(extractor=metadata)
        else:
            warn(
                f"Invalid Annotated metadata on parameter {param.name!r}: {metadata!r} is not AnnotationDetails"
                " or a callable extractor",
                skip_file_prefixes=_HASSETTE_FILE_PREFIXES,
            )
            return None

        target_type = normalize_annotation(inner_type)

        return InjectionParam(
            name=param.name,
            source_type=details.source_type or self.source_type,
            target_type=target_type,
            extractor=details.extractor,
            converter=details.converter,
        )


__all__ = ["AnnotatedMatcher", "TypeMatcher"]
