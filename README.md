# mini-aios

A small, self-hosted AI agent runtime inspired by OpenClaw. It provides a local
FastAPI server, agent tools, scheduled tasks, memory and dreaming workflows, and
a signed host updater for appliance deployments.

## Repository layout

```text
aios_core/   Agent runtime, tools, memory, scheduling, and deployment logic
server/      HTTP application, routes, services, gateway, and run orchestration
updater/     Standalone Go host updater
release/     Signed update publishing tools
tests/       Python tests and fixtures
docs/        Architecture, operations, and updater documentation
examples/    Standalone experiments and historical prototypes
scripts/     Installation and local updater scripts
```

See [docs/repository-structure.md](docs/repository-structure.md) for ownership
rules and the more detailed server layout.

## Run locally

The project requires Python 3.12 and uses [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run python main.py
```

The server listens on `0.0.0.0:8765` by default. Override it with
`AIOS_SERVER_HOST` and `AIOS_SERVER_PORT`.

To run the interactive terminal client:

```bash
uv run python cli.py
```

## Test

```bash
make test
make updater-test
```

## Signed updater

The repository includes a signed release publisher and host updater for Linux
appliances, plus a Docker Desktop test path for macOS:

```bash
make mac-updater-demo
```

To test the GitHub-hosted signed development feed on a Mac (with Docker Desktop
running and at least 5 GiB free):

```bash
make mac-github-updater-test
```

On a fresh Linux device with Docker Engine and Compose installed, provision the
application environment and run:

```bash
sudo ./scripts/install-linux-updater.sh --app-env /path/to/app.env
```

The installer bootstraps the first signed release and enables the updater daemon
for the current boot and future boots. See
[docs/updater-implementation.md](docs/updater-implementation.md) for publishing,
Linux installation, security boundaries, and local testing.
