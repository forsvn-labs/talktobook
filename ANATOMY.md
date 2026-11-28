# Anatomy

[forsvn-labs/talktobook](https://github.com/forsvn-labs/talktobook)
contains the canonical public CLI, agent skill, and local web converter.

## Tech stack

- **CLI and local API:** Python, FastAPI/Uvicorn, Pillow and transcript retrieval; Pandoc produces EPUB and optional WeasyPrint/Kindle tooling produces other formats. [Python requirements](webapp/requirements.txt) define the local web service dependencies; job state and outputs use the filesystem.
- **Web UI:** TypeScript, React, Vite, Radix, Lucide and `fflate`. The browser edition uses a Web Worker to build the book locally and has a separate static edge build. See [UI manifest](webapp/ui/package.json) and [edge manifest](webapp/edge/package.json).
- **Deployment and tests:** [Railway config](railway.json) is a container reference, not evidence the Python service is hosted. The static web edition and local service checks are separate; see [webapp README](webapp/README.md) and the commands below.

### Runtime and delivery evidence

The local container uses `oven/bun:1` for the UI build and `python:3.12-slim` for serving. Its Dockerfile installs Pandoc and native Pango/Cairo libraries, with Calibre opt-in for AZW3. The deployed browser converter uses Cloudflare static delivery and does not require a hosted Python service ([PROGRESS.md](PROGRESS.md)).

### Direct dependencies

Declared specs come from the named manifests. Locked entries are checkout resolutions, not reports of installed or deployed versions. A range, optional package, or local fixture is not a production claim.

**[`webapp/edge/package.json`](webapp/edge/package.json)**

Lock evidence: [`webapp/edge/bun.lock`](webapp/edge/bun.lock).

| Package | Declared | Locked | Scope | Role |
| --- | --- | --- | --- | --- |
| `@cloudflare/vite-plugin` | `beta` | `2.0.0-beta.v.12` | Development | Cloudflare edge build integration |
| `cf` | `1.0.0-beta.21` | `1.0.0-beta.21` | Development | Cloudflare build CLI |
| `typescript` | `^7.0.2` | `7.0.2` | Development | Type checking and compilation |
| `vite` | `^8.3.0` | `8.3.6` | Development | Web build and dev server |

**[`webapp/requirements.txt`](webapp/requirements.txt)**

Checked in as lower bounds, not a complete frozen environment.

| Package | Declared | Locked | Scope | Role |
| --- | --- | --- | --- | --- |
| `fastapi` | `>=0.115` | Not recorded | Python environment | Local Python API |
| `uvicorn` | `[standard]>=0.30` | Not recorded | Python environment | ASGI server |
| `httpx` | `>=0.27` | Not recorded | Python environment | HTTP client / API tests |
| `python-multipart` | `>=0.0.9` | Not recorded | Python environment | Multipart uploads |
| `Pillow` | `>=10` | Not recorded | Python environment | Image processing |
| `requests` | `>=2.32` | Not recorded | Python environment | HTTP client |
| `youtube-transcript-api` | `>=1.2.4` | Not recorded | Python environment | YouTube transcript retrieval |
| `weasyprint` | `>=62` | Not recorded | Python environment | PDF generation |

**[`webapp/ui/package.json`](webapp/ui/package.json)**

Lock evidence: [`webapp/ui/bun.lock`](webapp/ui/bun.lock).

| Package | Declared | Locked | Scope | Role |
| --- | --- | --- | --- | --- |
| `class-variance-authority` | `^0.7.1` | `0.7.1` | Runtime | Component style variants |
| `clsx` | `^2.1.1` | `2.1.1` | Runtime | Class-name composition |
| `fflate` | `^0.8.3` | `0.8.3` | Runtime | Browser ZIP / EPUB assembly |
| `lucide-react` | `^1.41.0` | `1.47.0` | Runtime | UI icons |
| `radix-ui` | `^1.6.7` | `1.6.7` | Runtime | UI primitives |
| `react` | `^19.2.8` | `19.3.0` | Runtime | React view layer |
| `react-dom` | `^19.2.8` | `19.3.0` | Runtime | DOM renderer |
| `sonner` | `^2.0.8` | `2.0.8` | Runtime | Toast notifications |
| `tailwind-merge` | `^3.6.0` | `3.7.0` | Runtime | Tailwind class conflict resolution |
| `@shadcn/lint` | `0.1.0` | `0.1.0` | Development | UI convention linting |
| `@tailwindcss/vite` | `^4.3.3` | `4.3.3` | Development | Tailwind build integration |
| `@types/node` | `^26.4.1` | `26.6.1` | Development | TypeScript declaration support |
| `@types/react` | `^19.2.18` | `19.3.0` | Development | TypeScript declaration support |
| `@types/react-dom` | `^19.2.4` | `19.3.0` | Development | TypeScript declaration support |
| `@vitejs/plugin-react` | `^6.1.0` | `6.1.1` | Development | Vite React build integration |
| `oxlint` | `^1.81.0` | `1.83.0` | Development | Linting |
| `tailwindcss` | `^4.3.3` | `4.3.3` | Development | CSS generation |
| `tw-animate-css` | `^1.4.0` | `1.4.0` | Development | CSS animations |
| `typescript` | `~6.0.2` | `6.0.3` | Development | Type checking and compilation |
| `vite` | `^8.2.2` | `8.3.0` | Development | Web build and dev server |

## At a glance

```text
scripts/             CLI transcript cleanup and EPUB assembly
examples/            Authored sample transcript
SKILL.md             Agent workflow
brand/               Public brand guidance
DESIGN.md            Reading-page visual rules
webapp/              Local converter, UI, samples, and tests
docs/                CLI reference
railway.json         Container build and health-check configuration
```

## Code

| Path | Responsibility |
| --- | --- |
| `scripts/build.py` | CLI entry point, transcript cleanup, EPUB assembly |
| `webapp/app/main.py` | FastAPI routes and job orchestration |
| `webapp/app/engine.py` | Preview and conversion pipeline |
| `webapp/app/storage.py` | Disk job state and output files |
| `webapp/app/config.py` | Runtime configuration |
| `webapp/app/samples.py` | Authored demo edition access |
| `webapp/ui/src/` | React converter and reading page |
| `webapp/static/` | Fallback UI, fonts, and public site text |
| `webapp/samples/` | Three original demo editions |
| `webapp/scripts/` | Reproducible social asset recipes |
| `webapp/tests/` | API, output, asset, and regression checks |
| `webapp/Dockerfile` | Container build |

A URL or uploaded transcript enters FastAPI or the CLI. The engine cleans
and safely parses the input, assembles the reading preview and EPUB,
then saves job state and files on disk. The UI polls job status and
downloads outputs. Pandoc is required for EPUB. Optional runtimes add
PDF and AZW3. Generated assets use tracked recipes.

Commands:

- CLI: `python3 scripts/build.py examples/sample-transcript.md`.
- Local web app: `cd webapp && ./run.sh`.
- Python checks, from webapp: `python3 -m unittest discover -s tests`.
- UI checks, from webapp/ui: `bun install --frozen-lockfile`,
  `bun run build`, then `bun run lint`.

List tracked paths with `git ls-tree -r --name-only HEAD`.

## Read before changing

- [DESIGN.md](DESIGN.md) before visual changes.
- [webapp/README.md](webapp/README.md) before web setup, endpoint, or asset changes.
- [docs/CLI.md](docs/CLI.md) and [SKILL.md](SKILL.md) before CLI or attribution changes.

## Where new work goes

| To add | Put it in |
| --- | --- |
| CLI parsing or EPUB behavior | `scripts/build.py` |
| API or conversion behavior | `webapp/app/` |
| Converter or reading-page UI | `webapp/ui/src/` |
| Authored demonstration content | `examples/` or `webapp/samples/` |
| API, output, or regression checks | `webapp/tests/` |
| Social asset recipe | `webapp/scripts/` |

Conventions: keep creator attribution in outputs. Use synthetic inputs or
original demo samples in tests. Track asset recipes, not generated images.

## Knowledge

| Location | Contents |
| --- | --- |
| Google Drive, neutral project key `forsvn/talktobook` | Private research, transcripts, generated editions, original media, exports, review captures |
| This public repository | Code, authored examples, licenses, required runtime assets, code-dependent documentation |

Resolve the key in the owner's private registry. Folder identities and
private account details remain there. New knowledge follows
[BRAIN.md](BRAIN.md).

## Other documents

- [README.md](README.md): setup and public introduction.
- [CHANGELOG.md](CHANGELOG.md): release-evidence limits.
- [PROGRESS.md](PROGRESS.md): source history, current state, and acceptance gaps.
- [webapp/DEPLOY.md](webapp/DEPLOY.md): local container build and generated assets.
- [brand/BRAND.md](brand/BRAND.md): public brand guidance.

The free static browser edition enters through `webapp/ui/src/browser-main.tsx`.
`webapp/ui/src/BrowserApp.tsx` owns the converter, and
`webapp/ui/src/lib/source-reader.ts` rejects stale file completions.
`webapp/ui/src/lib/book-worker.ts` owns cancellation and
`webapp/ui/src/lib/browser-book.ts` packages EPUB and Markdown locally.
`webapp/edge/` builds and deploys only static public assets.
Browser checks: `webapp/ui/tests/hardening-e2e.sh`.

See [reading proof](webapp/docs/reading-proof.md) for the full validator command
and physical handoff. `webapp/ui/tests/run-epubcheck.sh` validates synthetic
browser and CLI outputs; `webapp/tests/epubcheck_cli.py` builds CLI fixtures.
`webapp/ui/src/components/support.tsx` owns the optional owner support link.
