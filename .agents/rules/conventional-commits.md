---
trigger: always_on
---

# Git & Conventional Commits Rule

Every commit created or pushed in this repository MUST follow the **Conventional Commits v1.0.0** specification:

```text
<type>(<optional scope>): <short imperative summary>
```

## Allowed Types
- `feat`: New feature or capability (e.g., `feat(c2): add QGC MAVLink proxy`)
- `fix`: Bug fix (e.g., `fix(mavlink): handle ArduPilot MISSION_REQUEST handshake`)
- `docs`: Documentation or architecture diagrams (e.g., `docs(arch): add C4 context and container diagrams`)
- `refactor`: Code restructuring without behavior change
- `test`: Adding or updating tests
- `chore`: Maintenance, build, CI, dependencies, licensing, or repository config
- `perf`: Performance improvement
- `ci`: CI/CD workflow changes

## Guidelines
- Use lowercase imperative mood in the subject line (no trailing period, ideally ≤ 72 chars).
- Keep commits focused and atomic; add bullet points in the body when summarizing multiple related changes.
- Always verify local git author is personal (`Serhii Virchenko <servirchenko@gmail.com>`) before committing.
