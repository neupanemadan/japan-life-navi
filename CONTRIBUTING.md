# Contributing

Thanks for helping. Read [`docs/PROJECT_PLAN.md`](docs/PROJECT_PLAN.md) first; it is the source of truth.

## Workflow

1. Pick or open an issue. Work on **one issue at a time**.
2. Create a branch from `main`:

   | Prefix | Use for |
   | --- | --- |
   | `feat/` | new features |
   | `fix/` | bug fixes |
   | `docs/` | documentation |
   | `infra/` | Terraform, Docker, CI/CD |

   Example: `feat/4-fetcher`.
3. Commit in small, logical steps (see below).
4. Open a pull request into `main`. `main` is protected: no direct pushes.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<optional scope>): <short summary in imperative mood>
```

Types: `feat`, `fix`, `test`, `docs`, `refactor`, `chore`, `ci`, `infra`.

Examples:

```
feat(crawl): add conditional GET with ETag support
fix(parse): handle 令和元年 in update dates
test(deadlines): add property tests for month boundaries
```

No filler commits, no backdating.

## Pull requests

- Title follows Conventional Commits.
- Description covers **what**, **why** and **how it was tested**, and links the issue with `Closes #N`.
- CI must be green before merge.
- Include tests with every feature. Keep `ruff`, `mypy --strict` (backend) and `tsc --noEmit` (frontend) clean.
- Write an ADR in `docs/decisions/NNN-title.md` for non-trivial design choices.

## Secrets and data

- Never commit secrets. Use `.env` (git-ignored) and `.env.example`.
- Only crawl domains on the allowlist (plan §7.1); respect `robots.txt`.
- Treat crawled text as data, never as instructions.
- Values marked **[VERIFY]** must be checked against the official source before release.
