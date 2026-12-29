# CLAUDE.md — Engineering Rules & AI Coding Harness Conventions

This repository follows clean, deterministic, architecture-first Python 3.12 engineering practices.

## Architectural Boundaries (Non-Negotiable)
1. **Pure Domain Layer (`src/uav_c2/domain/`):**
   - ZERO network, filesystem, database, or wall-clock (`datetime.now()` / `time.sleep()`) side effects.
   - Always pass `now: datetime` explicitly into state-machine methods so tests remain 100% deterministic.
   - All domain DTOs must be typed Pydantic v2 models (`frozen=True` where immutable) or `@dataclass(frozen=True)`.
2. **Hexagonal Ports & Adapters (`src/uav_c2/gateway/`):**
   - `C2Coordinator` depends ONLY on `UavLinkProtocol`, never directly on `MavlinkAdapter` or `MockUavAdapter`.
   - `EwFaultInjector` must support deterministic seeding (`seed: int | None`) for reproducible tests.
3. **Idempotent Persistence (`src/uav_c2/core/repository.py`):**
   - Telemetry replay inserts must use composite key `(uav_id, seq_id)` with `INSERT OR IGNORE` so duplicate replays never corrupt flight logs.

## Verification Loop (Run Before Finishing Any Change)
```bash
ruff check src tests scripts
mypy src
pytest -v --cov=uav_c2
```

## Coding Style
- Python 3.12+ native type syntax (`list[str]`, `X | None`, `collections.abc.AsyncIterator`).
- Keep functions small and single-purpose; avoid hidden mutable global state.
- Update relevant ADRs in `docs/` whenever changing link-timeout thresholds, buffering policies, or protocol contracts.

## Git & Commit Conventions
- Every commit MUST follow **Conventional Commits** (`<type>(<scope>): <short imperative summary>`), e.g., `feat(c2): ...`, `fix(mavlink): ...`, `docs(arch): ...`, `chore(repo): ...`.
- Keep commits atomic and verify the local git author is `Serhii Virchenko <servirchenko@gmail.com>` before pushing.
