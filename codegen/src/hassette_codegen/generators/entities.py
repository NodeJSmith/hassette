"""Generate entity wrapper .py files from extracted domain data.

This is the second of two sync-facade codegen paths. The first — `codegen/src/hassette_codegen/sync_facade/` — wraps
`Api`/`Bus`/`Scheduler` methods via AST body-copy and emits `self.task_bucket.run_sync(...)`.
This path is template-driven (`templates/entity_wrapper.py.j2`) and emits per-domain
`{Domain}EntitySyncFacade` classes that delegate through `self.entity.api.sync.call_service(...)`.

The two paths share no abstraction, so a cross-cutting change to sync dispatch — a new timeout
parameter, telemetry on every sync call, a different error surface — must be applied in both.
Consolidating them is tracked in #938; until then, edit both when changing how sync facades
dispatch.
"""

import ast
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass

from hassette_codegen.domain_data import ExtractedDomain, domain_to_title
from hassette_codegen.extractors.features import ExtractedEnum
from hassette_codegen.extractors.services import SupportsResponseValue
from hassette_codegen.generators._env import get_jinja_env
from hassette_codegen.generators.states import rename_collisions
from hassette_codegen.rendering import escape_docstring_text, require_identifier
from hassette_codegen.type_mapping import map_selector_to_type

DOCSTRING_INDENT = " " * 8
LINE_LENGTH = 120
# Metadata enums describe attribute/field names or device categories, not runtime values a
# service param would accept — exclude them from param-to-StrEnum matching.
_ENUM_NAME_EXCLUDE_SUFFIXES = ("Attribute", "DeviceClass")


@dataclass
class ServiceParam:
    name: str
    python_type: str
    required: bool = False
    description: str | None = None


@dataclass
class ServiceForTemplate:
    name: str
    method_name: str
    params: list[ServiceParam]
    doc: str
    supports_response: SupportsResponseValue = "NONE"

    @property
    def has_response(self) -> bool:
        """Whether the service can return response data."""
        return self.supports_response in ("OPTIONAL", "ONLY")


def generate_entity_wrapper(domain: ExtractedDomain) -> str | None:
    """Render an entity wrapper .py file for a domain.

    Returns None if the domain has no services (state-only domain like sensor).
    """
    if not domain.services:
        return None

    env = get_jinja_env()
    template = env.get_template("entity_wrapper.py.j2")

    extra_imports: list[str] = []
    if domain.override and "entity" in domain.override.extra_imports:
        extra_imports = domain.override.extra_imports["entity"]

    services_for_template: list[ServiceForTemplate] = []
    type_aliases: list[tuple[str, str]] = []
    literal_shape_to_alias: dict[str, str] = {}
    used_alias_names: set[str] = set()
    used_enums: set[str] = set()
    domain_title = domain_to_title(domain.name)
    # The state generator renames StrEnums that collide with the Pydantic class name (e.g.
    # SceneState → SceneStateValue). Apply the same rename so our import matches.
    pydantic_class_name = f"{domain_title}State"
    resolved_strenums, rename_map = rename_collisions(list(domain.strenums), pydantic_class_name)
    enum_name_lookup, enum_value_lookup = _build_enum_lookups(resolved_strenums)
    for original, renamed in rename_map.items():
        enum_name_lookup[original.lower()] = renamed

    for service in domain.services:
        # Service and field names come straight from the domain's services.yaml keys, which are
        # arbitrary text — unlike enum members and properties, which the extractors read out of
        # parsed Python and are identifiers by construction. Nothing downstream can escape an
        # identifier position, so reject here; the pipeline drops this domain's entity wrapper.
        require_identifier(service.method_name, kind=f"{domain.name} service method name")

        params: list[ServiceParam] = []
        for field in service.fields:
            param_name = field.name
            if domain.override and param_name in domain.override.service_param_renames:
                param_name = domain.override.service_param_renames[param_name]
            require_identifier(param_name, kind=f"{domain.name}.{service.name} parameter name")

            type_from_override = False
            if domain.override and field.name in domain.override.param_type_overrides:
                python_type = domain.override.param_type_overrides[field.name]
                type_from_override = True
            else:
                python_type = map_selector_to_type(field.selector_type, field.selector_data, domain.name)

            if not type_from_override:
                matched_enum = _match_param_to_enum(param_name, python_type, enum_name_lookup, enum_value_lookup)
                if matched_enum:
                    _, was_list = _unwrap_list_type(python_type)
                    python_type = f"list[{matched_enum}]" if was_list else matched_enum
                    used_enums.add(matched_enum)

            # Promote Literal[...] sets to named aliases for readability — whether the type is
            # a bare Literal[...] or a list[Literal[...]] (from a multiple: true select). Key the
            # cache by literal shape, not param name: two services can share a param name (e.g.
            # "mode") with different Literal sets, so alias names must stay distinct or the second
            # set would silently overwrite the first.
            literal_shape, list_wrapped = _unwrap_list_type(python_type)
            if literal_shape.startswith("Literal["):
                alias_name = literal_shape_to_alias.get(literal_shape)
                if alias_name is None:
                    base_name = _make_alias_name(param_name, domain_title)
                    alias_name = base_name
                    # Disambiguate collisions with a numeric suffix from 2: ClimateMode, ClimateMode2, ClimateMode3.
                    suffix = 2
                    while alias_name in used_alias_names:
                        alias_name = f"{base_name}{suffix}"
                        suffix += 1
                    literal_shape_to_alias[literal_shape] = alias_name
                    used_alias_names.add(alias_name)
                    type_aliases.append((alias_name, literal_shape))
                python_type = f"list[{alias_name}]" if list_wrapped else alias_name

            if not field.required:
                if "None" not in python_type:
                    python_type = f"{python_type} | None"

            params.append(
                ServiceParam(
                    name=param_name,
                    python_type=python_type,
                    required=field.required,
                    description=field.description,
                )
            )

        sorted_params = sorted(params, key=lambda p: (not p.required, p.name))
        # A whitespace-only description is as good as absent — it collapses to nothing during
        # wrapping, and an empty summary produces a docstring with no text to carry.
        summary = (service.description or "").strip() or f"Call the {domain.name}.{service.name} service."
        services_for_template.append(
            ServiceForTemplate(
                name=service.name,
                method_name=service.method_name,
                params=sorted_params,
                doc=build_method_docstring(summary, sorted_params),
                supports_response=service.supports_response,
            )
        )

    has_response_services = any(s.has_response for s in services_for_template)
    annotation_texts = [p.python_type for s in services_for_template for p in s.params]
    annotation_texts += [alias_type for _, alias_type in type_aliases]
    uses_any = any(_names_any(text) for text in annotation_texts)
    return template.render(
        domain=domain.name,
        domain_title=domain_title,
        state_value_type=domain.state_value_type,
        services=services_for_template,
        extra_imports=extra_imports,
        type_aliases=type_aliases,
        enum_imports=sorted(used_enums),
        has_response_services=has_response_services,
        uses_any=uses_any,
    )


def _names_any(annotation: str) -> bool:
    """Whether ``annotation`` refers to ``typing.Any``; a ``Literal["Any"]`` option doesn't count."""
    tree = ast.parse(annotation, mode="eval")
    return any(isinstance(node, ast.Name) and node.id == "Any" for node in ast.walk(tree))


def _make_alias_name(param_name: str, domain_title: str) -> str:
    """Convert a param name to a domain-prefixed PascalCase type alias name."""
    base = param_name.replace("_", " ").title().replace(" ", "")
    return f"{domain_title}{base}"


def build_method_docstring(summary: str, params: list[ServiceParam]) -> str:
    """Build a Google-style docstring body for an entity service method.

    The returned string carries its own 8-space indentation and triple quotes, so the template
    inserts it verbatim. ``summary`` is Home Assistant's own service description; only params with
    a resolved field description appear in ``Args``. Text is rewrapped to the project line length
    and given a trailing period when it lacks terminal punctuation. No ``Returns`` section is
    emitted — the ``-> None`` / ``-> Coroutine`` annotation already states the return.

    Because the result lands in the template at raw statement position, upstream text is escaped
    before it is wrapped — escaping afterwards would let the added characters push past the line
    width, and not escaping at all lets a ``\"\"\"`` in a service description close the docstring
    and land in executable position.
    """
    # textwrap.fill drops initial_indent entirely when the text collapses to nothing, which would
    # leave the opening delimiter off and turn the closing one into a string that swallows the rest
    # of the class. Fall back to an empty docstring rather than a half-open one.
    lines = textwrap.fill(
        _with_period(escape_docstring_text(summary)),
        width=LINE_LENGTH,
        initial_indent=f'{DOCSTRING_INDENT}"""',
        subsequent_indent=DOCSTRING_INDENT,
        break_long_words=False,
        break_on_hyphens=False,
    ).splitlines() or [f'{DOCSTRING_INDENT}"""']

    documented = [p for p in params if (p.description or "").strip()]
    if documented:
        lines.append("")
        lines.append(f"{DOCSTRING_INDENT}Args:")
        for param in documented:
            # Google hanging indent: the ``name:`` label sits at +4, continuation lines at +8.
            lines.append(
                textwrap.fill(
                    _with_period(escape_docstring_text(param.description or "")),
                    width=LINE_LENGTH,
                    initial_indent=f"{DOCSTRING_INDENT}    {param.name}: ",
                    subsequent_indent=f"{DOCSTRING_INDENT}        ",
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            )

    lines.append(f'{DOCSTRING_INDENT}"""')
    return "\n".join(lines)


def _with_period(text: str) -> str:
    """Collapse whitespace and append a period when the text lacks terminal punctuation."""
    text = " ".join(text.split())
    if text and not text.endswith((".", "!", "?")):
        text += "."
    return text


def _build_enum_lookups(
    strenums: Sequence[ExtractedEnum],
) -> tuple[dict[str, str], dict[frozenset[str], str]]:
    """Build name-based and value-based lookups for param-to-StrEnum matching.

    Returns (name_lookup, value_lookup) where:
    - name_lookup maps lowercased enum names to their original names
    - value_lookup maps frozensets of member values to enum names
    """
    name_lookup: dict[str, str] = {}
    value_lookup: dict[frozenset[str], str] = {}
    for enum in strenums:
        if any(enum.name.endswith(suffix) for suffix in _ENUM_NAME_EXCLUDE_SUFFIXES):
            continue
        name_lookup[enum.name.lower()] = enum.name
        values = frozenset(str(v) for _, v in enum.members)
        if values:
            value_lookup[values] = enum.name
    return name_lookup, value_lookup


def _unwrap_list_type(python_type: str) -> tuple[str, bool]:
    """Strip a ``list[...]`` wrapper, returning (inner_type, was_list)."""
    if python_type.startswith("list[") and python_type.endswith("]"):
        return python_type[len("list[") : -1], True
    return python_type, False


def _match_param_to_enum(
    param_name: str,
    python_type: str,
    name_lookup: dict[str, str],
    value_lookup: dict[frozenset[str], str],
) -> str | None:
    """Match a service param to a domain StrEnum by name or by Literal values."""
    if python_type == "str":
        normalized = param_name.replace("_", "").lower()
        if normalized in name_lookup:
            return name_lookup[normalized]

    inner, _ = _unwrap_list_type(python_type)
    if inner.startswith("Literal["):
        literal_values = _extract_literal_values(inner)
        if literal_values and literal_values in value_lookup:
            return value_lookup[literal_values]

    return None


def _extract_literal_values(literal_type: str) -> frozenset[str] | None:
    """Extract the set of string values from a Literal[...] type annotation."""
    if not literal_type.startswith("Literal[") or not literal_type.endswith("]"):
        return None
    inner = literal_type[len("Literal[") : -1]
    values: set[str] = set()
    for part in inner.split(","):
        part = part.strip().strip('"').strip("'")
        if part:
            values.add(part)
    return frozenset(values) if values else None
