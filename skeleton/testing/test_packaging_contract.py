from __future__ import annotations

from pathlib import Path
try:
    import tomllib
except ImportError:
    import tomli as tomllib


ROOT = Path(__file__).resolve().parents[2]


def test_legacy_setup_entrypoint_matches_canonical_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    canonical = pyproject["project"]["scripts"]["skeleton-dev"]
    setup_cfg = (ROOT / "setup.cfg").read_text(encoding="utf-8")

    assert canonical == "skeleton.developer.cli:main"
    assert f"skeleton-dev = {canonical}" in setup_cfg


def test_game_builder_ships_browser_replay_probe_next_to_qualification() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    package = "skeleton.ai.game_builder"
    probe = "studio_browser_probe.js"
    assert probe in project["tool"]["setuptools"]["package-data"][package]
    module = ROOT.joinpath(*package.split("."), "studio_runtime_qualification.py")
    assert module.is_file()
    assert module.with_name(probe).read_bytes()


def test_native_assembly_sources_and_header_are_package_data() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    package_data = pyproject["tool"]["setuptools"]["package-data"]["skeleton.native"]
    setup_cfg = (ROOT / "setup.cfg").read_text(encoding="utf-8")

    assert "asm/*.S" in package_data
    assert "asm/*.h" in package_data
    assert "asm/*.md" in package_data
    assert "skeleton.native =" in setup_cfg
    assert "asm/*.S" in setup_cfg
    assert "asm/*.h" in setup_cfg


def test_release_workflow_verifies_native_assembly_wheel_payload() -> None:
    workflow = (
        ROOT / ".github" / "workflows" / "reproducible-release.yml"
    ).read_text(encoding="utf-8")

    assert "Verify native Assembly payload in wheel" in workflow
    assert "exactly one wheel" in workflow
    assert "native Assembly wheel payload missing" in workflow
    assert "native Assembly wheel payload empty" in workflow
    for source in (
        "skeleton_asm.h", "aarch64.S", "x86_64.S", "README.md",
    ):
        assert f"skeleton/native/asm/{source}" in workflow


def test_runtime_image_excludes_development_payload() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert '.[dev]' not in dockerfile
    assert "p['optional-dependencies']['local-inference']" in dockerfile
    assert "p['optional-dependencies']['hosted-inference']" in dockerfile
    assert "pip install --no-cache-dir --no-compile -r /tmp/skeleton-runtime-requirements.txt" in dockerfile
    assert "pip install --no-cache-dir --no-compile --no-deps --no-build-isolation ." in dockerfile
    assert "pip install --no-cache-dir -e" not in dockerfile
    assert "COPY tests" not in dockerfile
    assert "USER appuser" in dockerfile


def test_production_images_drop_installer_toolchain() -> None:
    root_dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    backend_dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    production, development = backend_dockerfile.split("FROM production AS development", maxsplit=1)

    # pip 26.2+ carries vendored runtime code and an embedded CycloneDX SBOM.
    # Production images install dependencies first and then remove that entire
    # installer-only surface rather than suppressing scanner findings.
    assert "/usr/local/lib/python3.14/site-packages/pip" in root_dockerfile
    assert "/usr/local/lib/python3.14/site-packages/pip-*.dist-info" in root_dockerfile
    assert "/usr/local/bin/pip*" in root_dockerfile

    # The Alpine production stage uses the installed interpreter's site path.
    # Its cleanup must still remove the package, metadata and all launchers.
    assert 'site = pathlib.Path(sysconfig.get_path("purelib"))' in production
    assert 'not site.is_relative_to(pathlib.Path("/usr/local/lib"))' in production
    assert 'raise SystemExit("unexpected Python site-packages path; refusing runtime pip cleanup")' in production
    assert 'shutil.rmtree(site / "pip")' in production
    assert 'for dist in site.glob("pip-*.dist-info"):' in production
    assert 'shutil.rmtree(dist)' in production
    assert 'for pip_bin in pathlib.Path("/usr/local/bin").glob("pip*"):' in production
    assert "pip_bin.unlink()" in production
    assert 'if importlib.util.find_spec("pip") is not None or any(site.glob("pip-*.dist-info")):' in production
    assert 'raise SystemExit("pip remains available in production")' in production

    assert "python -m ensurepip --upgrade" not in production
    assert "python -m ensurepip --upgrade" in development
    assert "python -m pip install --no-cache-dir" in development


def test_runtime_dockerfiles_keep_security_hardening() -> None:
    root_dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    backend_dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    frontend_dockerfile = (ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    frontend_nginx = (ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")

    # Production/build base images must be immutable and runtime users non-root.
    assert "ARG PYTHON_IMAGE=python:3.14-slim@sha256:" in root_dockerfile
    assert "FROM ${PYTHON_IMAGE}" in root_dockerfile
    assert "apt-get install -y --no-install-recommends ca-certificates libgomp1 libstdc++6" in root_dockerfile
    assert "rm -rf /var/lib/apt/lists/*" in root_dockerfile
    assert "USER appuser" in root_dockerfile
    assert "/sbin/nologin" in root_dockerfile
    assert "urllib.request.urlopen" in root_dockerfile
    assert "127.0.0.1:8001/api/v1/health/live" in root_dockerfile

    assert "ghcr.io/astral-sh/uv:0.12.4@sha256:" not in backend_dockerfile
    assert "ghcr.io/astral-sh/uv:${UV_VERSION}" not in backend_dockerfile
    assert "python:3.14-alpine@sha256:" in backend_dockerfile
    assert "USER appuser" in backend_dockerfile
    assert "/sbin/nologin" in backend_dockerfile
    assert "ENVIRONMENT=production" in backend_dockerfile
    assert "CORS_ORIGINS=https://cors.invalid" in backend_dockerfile

    assert "FROM nginx:1.31-alpine-slim@sha256:" in frontend_dockerfile
    assert "USER nginx" in frontend_dockerfile
    assert "EXPOSE 8080" in frontend_dockerfile
    assert "127.0.0.1:8080/healthz" in frontend_dockerfile
    assert "listen 8080;" in frontend_nginx
    assert "listen 80;" not in frontend_nginx

    # Do not add OS packages just to probe the local service.
    assert "urllib.request.urlopen" in backend_dockerfile
    # Local glibc inference permits only a bounded set of runtime OS packages;
    # the separately pinned Alpine backend retains no apt dependency.
    assert "apt-get install -y --no-install-recommends ca-certificates libgomp1 libstdc++6" in root_dockerfile
    assert "RUN apt-get" not in backend_dockerfile
    assert "curl -f http://localhost:8001/api/health" not in backend_dockerfile


def test_legacy_packaging_metadata_matches_authoritative_project() -> None:
    import configparser

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    legacy = configparser.ConfigParser()
    legacy.read(ROOT / "setup.cfg", encoding="utf-8")
    for field in ("name", "version", "description"):
        assert legacy["metadata"][field] == project["project"][field]
    assert legacy["options"]["python_requires"] == project["project"]["requires-python"]

    def lines(section, option):
        return {line.strip() for line in legacy[section][option].splitlines() if line.strip()}

    assert lines("options", "install_requires") == set(project["project"]["dependencies"])
    extras = project["project"]["optional-dependencies"]
    assert set(legacy["options.extras_require"]) == set(extras)
    for name, dependencies in extras.items():
        assert lines("options.extras_require", name) == set(dependencies)
    scripts = dict(line.split(" = ", 1) for line in lines("options.entry_points", "console_scripts"))
    assert scripts == project["project"]["scripts"]
    for name, patterns in project["tool"]["setuptools"]["package-data"].items():
        assert lines("options.package_data", name) == set(patterns)
    for name, patterns in project["tool"]["setuptools"]["packages"]["find"].items():
        assert lines("options.packages.find", name) == set(patterns)


def test_backend_runtime_pins_satisfy_backend_and_shared_root_metadata() -> None:
    """Reject a resolution conflict before the guarded image builds."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import Version

    pins = {}
    for line in (ROOT / "backend/requirements.txt").read_text(encoding="utf-8").splitlines():
        spec = line.partition("#")[0].strip()
        if not spec:
            continue
        req = Requirement(spec)
        name = canonicalize_name(req.name)
        versions = list(req.specifier)
        assert name not in pins and not req.marker and not req.url, spec
        assert len(versions) == 1 and versions[0].operator == "==", spec
        pins[name] = Version(versions[0].version)

    assert "passlib" not in pins
    assert "orjson" not in pins
    assert "bcrypt" in pins
    for metadata in (ROOT / "backend/pyproject.toml", ROOT / "pyproject.toml"):
        project = tomllib.loads(metadata.read_text(encoding="utf-8"))["project"]
        for spec in project["dependencies"]:
            req = Requirement(spec)
            name = canonicalize_name(req.name)
            if metadata.parent == ROOT and name not in pins:
                # The engine has additional dependencies in its separate image.
                continue
            assert name in pins, f"Missing production dependency: {spec}"
            assert pins[name] in req.specifier, f"{metadata}: {spec} excludes {pins[name]}"


def test_backend_and_engine_share_direct_auth_and_guarded_vector_client() -> None:
    """Both entry points need bcrypt and the same optional Chroma HTTP client."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    def select(specs, name):
        matches = [req for req in map(Requirement, specs) if canonicalize_name(req.name) == name]
        assert len(matches) == 1, (name, matches)
        return matches[0]

    clients = []
    for path in (ROOT / "pyproject.toml", ROOT / "backend/pyproject.toml"):
        project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
        assert select(project["dependencies"], "bcrypt") == Requirement("bcrypt>=5.0.0,<6")
        guarded = project["optional-dependencies"]["guarded-local"]
        assert {canonicalize_name(req.name) for req in map(Requirement, guarded)}.isdisjoint(
            {"chromadb-client", "chromadb", "orjson"}
        )
        client = select(guarded, "httpx")
        constraints = list(client.specifier)
        assert len(constraints) == 1 and constraints[0].operator == "=="
        assert not client.marker and not client.url
        clients.append(client)
    import json

    from skeleton.memory.chroma_http import CHROMA_CLIENT_VERSION

    provisioning = json.loads((ROOT / "machine/ai_local_embedding_provisioning.json").read_text(encoding="utf-8"))
    assert clients[0] == clients[1] == Requirement(provisioning["dependencies"]["thin_chroma_client"])
    assert clients[0] == Requirement(f"httpx=={CHROMA_CLIENT_VERSION}")
