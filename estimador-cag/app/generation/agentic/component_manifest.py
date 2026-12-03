"""Component manifest: the scope of an estimation, fixed BEFORE any figure is calculated (Session 12).

The manifest is an independent inventory of the estimable components of the project, each with a stable identity. The
tools identify a component by its (unique) NAME, which the manifest owns; the assembler maps every name back to the
stable `id`. `calculate_estimate` is never the source of truth of the scope: the calculation is checked AGAINST the
manifest, and a planned component that is missing from the calculation is kept as unbudgeted (unknown hours), never
dropped and never turned into zero.

Where the manifest comes from: in a real run it must be produced from the transcript (by a structured extraction; a
later group may reuse the Complexity Router's extraction so that complexity features and the manifest come out of the
same call). Offline tests build explicit manifests. A manifest that merely repeats the expected components is not
evidence that the decomposition of a real transcript is complete: that semantic question stays open until real runs.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.generation.agentic.estimate_calculator import normalize_name

MAX_COMPONENTS = 30
MAX_NAME_CHARS = 120
MAX_DESCRIPTION_CHARS = 500
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class ManifestError(ValueError):
    """The manifest is not a valid scope (duplicate or malformed identities). Messages carry no transcript text."""


@dataclass(frozen=True)
class ManifestComponent:
    id: str
    name: str
    description: str


@dataclass(frozen=True)
class ComponentManifest:
    components: tuple[ManifestComponent, ...]
    _by_name: dict[str, ManifestComponent] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.components:
            raise ManifestError("the manifest must contain at least one component")
        if len(self.components) > MAX_COMPONENTS:
            raise ManifestError(f"the manifest allows at most {MAX_COMPONENTS} components")
        ids: set[str] = set()
        by_name: dict[str, ManifestComponent] = {}
        for component in self.components:
            if not _ID.match(component.id):
                raise ManifestError("component ids must be lowercase slugs (a-z, 0-9, '_' or '-'), 1 to 40 characters")
            name = " ".join(component.name.split())
            if not name or len(name) > MAX_NAME_CHARS or name != component.name:
                raise ManifestError(
                    f"component '{component.id}' needs a trimmed name of 1 to {MAX_NAME_CHARS} characters"
                )
            description = component.description.strip()
            if not description or len(description) > MAX_DESCRIPTION_CHARS or description != component.description:
                raise ManifestError(
                    f"component '{component.id}' needs a trimmed description of 1 to {MAX_DESCRIPTION_CHARS} characters"
                )
            if component.id in ids:
                raise ManifestError(f"duplicate component id '{component.id}'")
            key = normalize_name(name)
            if key in by_name:
                raise ManifestError(f"component '{component.id}' repeats the name of '{by_name[key].id}'")
            ids.add(component.id)
            by_name[key] = component
        object.__setattr__(self, "_by_name", by_name)

    @classmethod
    def from_components(cls, components: Iterable[ManifestComponent]) -> ComponentManifest:
        return cls(tuple(components))

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.components)

    def resolve(self, name: str) -> ManifestComponent | None:
        """The planned component a tool-side name refers to (case and spacing insensitive), or None."""
        return self._by_name.get(normalize_name(name))

    def to_prompt_block(self) -> str:
        lines = ["<components>"]
        for component in self.components:
            lines.append(f"- name: {component.name}\n  scope: {component.description}")
        lines.append("</components>")
        return "\n".join(lines)


@dataclass(frozen=True)
class ScopeReport:
    """Planned vs searched vs calculated, computed deterministically."""

    planned: tuple[str, ...]  # component ids, manifest order
    calculated: tuple[str, ...]  # planned ids present in the calculation
    omitted: tuple[str, ...]  # planned ids absent from the calculation
    unknown: tuple[str, ...]  # calculated names that are not in the manifest
    duplicated: tuple[str, ...]  # names calculated more than once
    renamed: tuple[tuple[str, str], ...]  # (name sent, manifest name) when only case or spacing differ
    unbudgeted: tuple[str, ...]  # planned ids calculated without references
    searched: tuple[str, ...]  # planned ids that had at least one successful search
    searched_not_calculated: tuple[str, ...]
    calculated_without_search: tuple[str, ...]
    # planned ids reported as unbudgeted although no search of theirs ever succeeded (an invalid filter or a skipped
    # call is not a search): the abstention would be unfounded.
    unbudgeted_without_search: tuple[str, ...] = ()

    @property
    def consistent(self) -> bool:
        """No unknown or duplicated components. Omissions are repaired by the assembler, not rejected."""
        return not self.unknown and not self.duplicated


def validate_scope(
    manifest: ComponentManifest, calculation: dict | None, searched_names: Iterable[str] = ()
) -> ScopeReport:
    components = list((calculation or {}).get("components", []))
    seen: dict[str, int] = {}
    unknown: list[str] = []
    renamed: list[tuple[str, str]] = []
    calculated: dict[str, ManifestComponent] = {}
    unbudgeted: list[str] = []
    for item in components:
        name = str(item.get("name", ""))
        key = normalize_name(name)
        seen[key] = seen.get(key, 0) + 1
        planned = manifest.resolve(name)
        if planned is None:
            unknown.append(name)
            continue
        if name != planned.name:
            renamed.append((name, planned.name))
        calculated.setdefault(planned.id, planned)
        if item.get("unbudgeted"):
            unbudgeted.append(planned.id)
    searched: dict[str, ManifestComponent] = {}
    for name in searched_names:
        planned = manifest.resolve(name)
        if planned is not None:
            searched.setdefault(planned.id, planned)
    planned_ids = tuple(c.id for c in manifest.components)
    calculated_ids = tuple(i for i in planned_ids if i in calculated)
    with_references = {i for i in calculated_ids if i not in unbudgeted}
    return ScopeReport(
        planned=planned_ids,
        calculated=calculated_ids,
        omitted=tuple(i for i in planned_ids if i not in calculated),
        unknown=tuple(unknown),
        duplicated=tuple(sorted(k for k, n in seen.items() if n > 1)),
        renamed=tuple(renamed),
        unbudgeted=tuple(i for i in planned_ids if i in unbudgeted),
        searched=tuple(i for i in planned_ids if i in searched),
        searched_not_calculated=tuple(i for i in planned_ids if i in searched and i not in calculated),
        calculated_without_search=tuple(i for i in planned_ids if i in with_references and i not in searched),
        unbudgeted_without_search=tuple(i for i in planned_ids if i in unbudgeted and i not in searched),
    )
