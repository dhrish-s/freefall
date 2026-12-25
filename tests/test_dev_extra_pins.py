"""The dev extra pins pytest's own requirements, so pip-audit sees them.

pyproject.toml says "Exact pins on purpose: this tool injects input into your
computer, so the dependency set is fixed and reviewed", and SECURITY.md says
"Pinned dependencies. Exact versions in pyproject.toml". The dev extra already
pins pytest's transitive closure by hand (iniconfig, packaging, pluggy,
pygments), so an unpinned one is an oversight, not a policy.

scripts/ci/gate.py pins only reads pyproject.toml, so anything missing here is
absent from the generated pins file too, and make ci-deps never audits it.
"""

from __future__ import annotations

import platform
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, requires
from pathlib import Path

from packaging.markers import Marker
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent

# requires-python is ">=3.11", and CI runs macOS, Linux and Windows.
ENVS = [
    {"python_version": v, "python_full_version": v + ".0", "sys_platform": p, "platform_system": s, "extra": ""}
    for v in ("3.11", "3.12", "3.13", "3.14")
    for p, s in (("darwin", "Darwin"), ("linux", "Linux"), ("win32", "Windows"))
]


def _declared() -> dict[str, Marker | None]:
    """Each dev pin by name, with the marker it is pinned under.

    Keeping the marker matters: a pin written for one platform does not cover
    a requirement needed on another, and dropping it at the semicolon made
    `colorama; sys_platform == "linux"` satisfy a Windows-only requirement
    (reported on the PR).
    """
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    out: dict[str, Marker | None] = {}
    for raw in data["project"]["optional-dependencies"]["dev"]:
        req = Requirement(raw)
        out[req.name.lower().replace("_", "-")] = req.marker
    return out


HERE = {
    "python_version": ".".join(platform.python_version_tuple()[:2]),
    "python_full_version": platform.python_version(),
    "sys_platform": sys.platform,
    "platform_system": platform.system(),
    "extra": "",
}


def _requirements(tool: str) -> list[str] | None:
    """What `tool` asks for, or None when it is not installed on this host.

    A pin can be for a platform this host is not. `colorama` is pinned for
    Windows and is absent from a clean Linux install, and `requires` raises
    PackageNotFoundError for it there, so the loop below crashed rather than
    reporting anything (reported on the PR). Reading metadata only for what is
    installed keeps the loop host-independent. It costs nothing in coverage,
    because the comparison itself is between two markers, and a marker is the
    same on every host: the only thing the host decides is which tools can be
    asked what they need.
    """
    try:
        return list(requires(tool) or ())
    except PackageNotFoundError:
        return None


def _where(marker: Marker | None) -> frozenset[int]:
    """Which of ENVS the marker is true in, by index."""
    if marker is None:
        return frozenset(range(len(ENVS)))
    return frozenset(i for i, env in enumerate(ENVS) if marker.evaluate(env))


def test_every_requirement_of_the_dev_tools_is_pinned_here() -> None:
    declared = _declared()
    missing = []
    checked = []
    for tool in sorted(declared):
        reqs = _requirements(tool)
        if reqs is None:
            continue  # pinned for another platform and not installed here
        checked.append(tool)
        for raw in reqs:
            req = Requirement(raw)
            if req.marker is not None and "extra" in str(req.marker):
                continue  # an optional extra of that tool, which we do not install
            needed = _where(req.marker)
            if not needed:
                continue  # ruled out by requires-python or by the CI platforms
            name = req.name.lower().replace("_", "-")
            if name not in declared:
                missing.append(f"{tool} needs {raw!r}, not pinned in the dev extra")
                continue
            # The pin has to apply everywhere the requirement does, not just
            # somewhere. A win32-only pin does not cover a Linux requirement.
            gap = needed - _where(declared[name])
            if gap:
                where = ", ".join(sorted({f"{ENVS[i]['sys_platform']} py{ENVS[i]['python_version']}" for i in gap}))
                missing.append(f"{tool} needs {raw!r}, but the dev pin for {name} does not apply on: {where}")
    assert not missing, "\n".join(missing)
    # The loop skips what is not installed, so say it looked at something: a
    # host where nothing resolved would otherwise pass in silence.
    assert "pytest" in checked, checked


def test_the_colorama_pin_applies_exactly_where_pytest_needs_it() -> None:
    # The case this PR was opened for, pinned both ways round: the pin must
    # cover every environment pytest asks for colorama in, and a pin that
    # moved to another platform must fail rather than pass on this host.
    #
    # This one runs everywhere, because it asks pytest what it needs rather
    # than asking colorama: pytest is installed on every host that runs this
    # suite, so the Windows pin is checked from Linux and macOS too.
    pytest_marker = next(
        Requirement(r).marker for r in (_requirements("pytest") or ()) if Requirement(r).name.lower() == "colorama"
    )
    needed = _where(pytest_marker)
    assert needed, "pytest no longer asks for colorama on any CI environment"
    assert needed <= _where(_declared()["colorama"])
    assert not (needed - _where(Marker("sys_platform == 'win32'")))
    assert needed - _where(Marker("sys_platform == 'linux'")) == needed


def test_the_pins_gate_would_emit_them() -> None:
    # Every dev pin must be an exact ==, or gate.py pins reports it instead of
    # writing the file pip-audit reads.
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for raw in data["project"]["optional-dependencies"]["dev"]:
        spec = Requirement(raw.split(";", 1)[0].strip()).specifier
        assert len(spec) == 1 and next(iter(spec)).operator == "==", raw


def test_no_dev_pin_is_installed_where_its_marker_excludes_this_host() -> None:
    """The other half of the review: an accidental install, not a missing pin.

    The dev extra pins pytest's transitive closure by hand, so every package
    in this environment should be one the markers say belongs here. A pin
    marked for one platform whose package is installed on another means
    something pulled it in outside the pinned set, which is the state the
    pinning policy exists to prevent: `pip-audit` reads the generated pins
    file, so a package that is present and not pinned is a package nothing
    audits.
    """
    unexpected = []
    for name, marker in sorted(_declared().items()):
        if marker is None or marker.evaluate(HERE):
            continue  # the marker says it belongs on this host
        if _requirements(name) is not None:
            unexpected.append(f"{name} is pinned under {marker!s} but is installed on {sys.platform}")
    assert not unexpected, "\n".join(unexpected)


def test_the_host_environment_is_one_of_the_matrix_rows() -> None:
    """The control for HERE: the dict above has to describe this host the way
    ENVS describes a CI one, or the check above compares against nothing. CI
    runs the three platforms on the supported Pythons, so this host should be
    a row of that matrix."""
    rows = [(e["sys_platform"], e["python_version"]) for e in ENVS]
    assert (HERE["sys_platform"], HERE["python_version"]) in rows, (HERE, rows)
