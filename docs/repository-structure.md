# Repository structure

The codebase is organized around deployable components and runtime
responsibilities. New code should live with the component that owns its lifecycle
rather than at the repository root.

## Python application

```text
aios_core/
  deploy/       App deployment and supervision
  prompts/      Runtime prompt templates
  tools/        Agent-facing tools
  *.py          Runtime orchestration, memory, sessions, and scheduling

server/
  app.py        FastAPI construction and process lifecycle
  routes/       HTTP request parsing and response shaping
  services/     Reusable device services called by routes and workers
  execution/    Run state, runners, event broadcasting, and message conversion
  gateway/      Device gateway protocol and persistence
  notifications Notification delivery runtime
  types/        Shared API and event models
```

Route modules should remain thin: validate HTTP input, call a service, and shape
the response. Business or hardware logic belongs in `server/services/` (or in an
existing domain package such as `server/execution/`). Agent behavior that does
not depend on HTTP belongs in `aios_core/`.

## Other components

- `updater/` is an independent Go module and should not import Python code.
- `release/` owns release publishing and signing.
- `examples/` contains code that is not part of the production runtime.
- `scripts/` contains operational shell entry points, not Python application
  modules.
- Runtime state belongs under the configured workspace and must stay out of
  source control.

## Repository root

Keep only project configuration and primary entry points at the root. The Python
server starts through `main.py`; Docker continues to import `main:app`.
