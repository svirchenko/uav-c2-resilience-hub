# AGENTS.md — Engineering Rules & AI Coding Harness Conventions

This repository follows clean, deterministic, architecture-first Python 3.12 engineering practices.

## Architectural Boundaries (Non-Negotiable)
1. **Pure Domain Layer (`src/uav_c2/domain/`):**
   - ZERO network, filesystem, database, or wall-clock (`datetime.now()` / `time.sleep()`) side effects.
   - Always pass `now: datetime` explicitly into state-machine methods so tests remain 100% deterministic.
   - All domain DTOs must be typed Pydantic v2 models (`frozen=True` where immutable) or `@dataclass(frozen=True)`.
2. **Hexagonal Ports & Adapters (`src/uav_c2/gateway/`):**
   - `C2Coordinator` depends ONLY on `UavLinkProtocol`, never directly on `MavlinkAdapter`, `MockUavAdapter`, or `GrpcEdgeAdapter`.
   - `EwFaultInjector` must support deterministic seeding (`seed: int | None`) for reproducible tests.
3. **Idempotent Persistence (`src/uav_c2/core/repository.py`):**
   - Telemetry replay inserts must use session-scoped composite key `(uav_id, session_id, seq_id)` with `INSERT OR IGNORE` so duplicate replays never corrupt flight logs.

## Verification Loop (Run Before Finishing Any Change)

### Python (`src/uav_c2/`)
```bash
ruff check src tests scripts
mypy src
pytest -v --cov=uav_c2
```

### Modern C++20 Edge Companion Agent (`edge-agent/`)
1. **Pure Domain Layer (`edge-agent/src/domain/`):**
   - ZERO network, filesystem, SQLite, or wall-clock (`std::chrono::system_clock::now()` / `steady_clock::now()`) side effects.
   - Always inject time/timestamps explicitly as parameters (`int64_t now_ms` / `std::chrono::milliseconds`) for 100% deterministic GoogleTest suites.
2. **RAII-Only & Value Semantics:**
   - Standard: **C++20**, built via **CMake + `CMakePresets.json`** (`sanitizers`, `release`).
   - Strictly forbid raw `new`/`delete`, owning raw pointers, and `void*` in business logic; use `std::unique_ptr`, STL containers, and RAII wrappers for SQLite/sockets/descriptors.
   - Compile with `-Wall -Wextra -Werror -Wpedantic` (mount third-party C headers like MAVLink v2 as `SYSTEM` includes).
3. **C++20 Verification Loop:**
```bash
cmake --preset sanitizers
cmake --build --preset sanitizers
ctest --preset sanitizers --output-on-failure
```
Also verify formatting (`clang-format`) and static analysis (`clang-tidy`) whenever modifying `edge-agent/`.

## Coding Style
- Python 3.12+ native type syntax (`list[str]`, `X | None`, `collections.abc.AsyncIterator`).
- Keep functions small and single-purpose; avoid hidden mutable global state.
- Update relevant ADRs in `docs/` whenever changing link-timeout thresholds, buffering policies, or protocol contracts.

## Git & Commit Conventions
- Every commit MUST follow **Conventional Commits** (`<type>(<scope>): <short imperative summary>`), e.g., `feat(c2): ...`, `fix(mavlink): ...`, `docs(arch): ...`, `chore(repo): ...`.
- Keep commits atomic and verify the local git author is `Serhii Virchenko <servirchenko@gmail.com>` before pushing.
