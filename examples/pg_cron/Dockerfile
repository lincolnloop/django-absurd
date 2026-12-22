# django-absurd example image. Deps are pinned in this example's pyproject.toml
# and uv.lock, not here, following the lincolnloop django-layout Dockerfile
# convention. Build context = repo root.
FROM python:3.14.6-slim@sha256:7bec7ddcddeff7975d6ba9b4be7dd6f6b2f55e7491539145e2978f7f97ce9144

COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV PATH=/opt/venv/bin:${PATH}
# No .git in the build context (.dockerignore) — feed hatch-vcs a version.
ENV SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0

# The django-absurd package (this example's editable `../..` path dependency) plus
# the example's pyproject, laid out so `[tool.uv.sources] path="../.."` resolves to
# /src. `uv sync --locked` installs exactly examples/pg_cron/uv.lock, failing the
# build if that lock has drifted from the pyproject beside it.
WORKDIR /src
COPY pyproject.toml README.md ./
COPY django_absurd ./django_absurd
COPY examples/pg_cron/pyproject.toml examples/pg_cron/uv.lock ./examples/pg_cron/
RUN --mount=type=cache,target=/root/.cache/uv \
  uv sync --locked --no-install-project --project /src/examples/pg_cron

# The single-file app; the bind mount in compose.yaml overlays it live at run time.
WORKDIR /src/examples/pg_cron
COPY examples/pg_cron/app.py ./

EXPOSE 8000
# `nanodjango run` applies migrations + creates the admin/admin superuser
# (idempotent), then serves. The worker service overrides `command:`.
CMD ["nanodjango", "run", "app.py", "0.0.0.0:8000", "--user=admin", "--pass=admin"]
