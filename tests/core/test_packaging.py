import shutil
import subprocess
import sys
import tarfile
import zipfile
from importlib.resources import files
from pathlib import Path

import pytest

import django_absurd

# Distribution-build tests — version-agnostic and need the build backend
# (hatchling/hatch-vcs). Marked so the tox matrix can skip them and run them
# only in the `dev` env (see tox.ini).
pytestmark = pytest.mark.packaging

# Top-level entries allowed in the sdist. The hatchling backend uses an explicit
# allowlist ([tool.hatch.build.targets.sdist] include), so only the package plus the
# always-included packaging files ship. Anything else (tests/, docs/, .claude/,
# CLAUDE.md, dev configs) would be a leak. (.gitignore is force-added by hatchling.)
EXPECTED_SDIST_TOP = {
    ".gitignore",
    "CHANGELOG.md",
    "LICENSE",
    "PKG-INFO",
    "README.md",
    "django_absurd",
    "pyproject.toml",
}


def test_dist_ships_only_django_absurd(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parent.parent.parent
    shutil.rmtree(root / "build", ignore_errors=True)
    # --no-isolation builds with the dev venv (which has build + hatchling +
    # hatch-vcs), so the test reports packaging problems rather than a slow isolated
    # install.
    subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(tmp_path)],
        check=True,
        cwd=root,
    )

    # Wheel: the package's every source file, plus its .dist-info and nothing else.
    wheel_path = next(tmp_path.glob("*.whl"))
    wheel_names = zipfile.ZipFile(wheel_path).namelist()
    package_root = Path(django_absurd.__file__).parent
    assert sorted(n for n in wheel_names if n.startswith("django_absurd/")) == sorted(
        f"django_absurd/{path.relative_to(package_root).as_posix()}"
        for path in package_root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    )
    name, version = wheel_path.name.split("-")[:2]
    assert {n.split("/")[0] for n in wheel_names} == {
        "django_absurd",
        f"{name}-{version}.dist-info",
    }

    # Sdist: walk every member, collapse to top-level entries, assert the allowlist.
    with tarfile.open(next(tmp_path.glob("*.tar.gz"))) as tf:
        members = [m.name for m in tf.getmembers()]
    pkg_root = members[0].split("/")[0]
    sdist_top = {
        m[len(pkg_root) + 1 :].split("/")[0]
        for m in members
        if m != pkg_root and "/" in m
    }
    assert sdist_top == EXPECTED_SDIST_TOP


def test_agents_guide_discoverable_via_help() -> None:
    # help(django_absurd) renders the module docstring; it must point an agent at
    # AGENTS.md...
    assert django_absurd.__doc__ == (
        "Django integration for Absurd, the Postgres-native workflow engine.\n"
        "\n"
        "Coding agents: this package ships an integration guide, ``AGENTS.md``, "
        "alongside this\n"
        "module. Read it with::\n"
        "\n"
        "    from importlib.resources import files\n"
        '    print(files("django_absurd").joinpath("AGENTS.md").read_text())\n'
        "\n"
        "It covers requirements, the ``TASKS`` setting, migrations, the "
        "``absurd_sync_queues`` /\n"
        "``absurd_worker`` management commands, system checks, enqueue "
        "params/decorators (the\n"
        "exported ``absurd_params``), and durable steps & sleep "
        "(``get_absurd_context`` /\n"
        "``aget_absurd_context``).\n"
    )
    # ...and the guide the docstring promises must be readable from the package.
    guide = files("django_absurd").joinpath("AGENTS.md").read_text()
    assert guide.splitlines()[0] == "# django-absurd — integration guide"
