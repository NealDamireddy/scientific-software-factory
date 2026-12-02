# Operating a shared Lab Factory

One Lab Factory Vercel deployment serves the researcher workspace at `/`, plus the API and Streamable HTTP MCP at their existing paths. The Python function uses `lab-factory/uv.lock`.

## Git deployment

For a Git deployment from this monorepo, set the Vercel project’s settings as follows.

- Set **Root Directory** to `lab-factory`.
- Enable **Include source files outside of the Root Directory in the Build Step**. The build reads `reference-ui/` and its lockfile.
- Do not skip builds when only files outside the Root Directory change.
- Leave the build, install and output commands unset. `vercel.json` supplies them.
- Turn off preview deployments, or give Preview its own empty Blob store. A preview that has the production storage variables writes to the live database.
- Connect the production Vercel project to Git only after this work merges, so the first Git build is main.
- Disconnect or delete the `scientific-software-factory` and `lab-factory` Vercel projects. Their sources are no longer on main, so their builds would fail.

The repository’s main ruleset on GitHub requires the checks `Workspace typecheck and unit tests`, `Workspace build and browser tests` and `backend`.

## CLI upload

For a CLI upload of the Lab Factory directory alone, first run `npm ci` and `npm run build:lab` at the repository root. Both build only the workspace. The existing production release used this CLI workflow with the uploaded directory as its Vercel project root (`.`). To verify the built files locally, run `node lab-factory/scripts/build_portal.mjs --check` from the root. [Local app launcher](../../README.md#run-the-app)

## Memory stewardship and agent setup

The workspace has no screens for Lab memory or agent access. Steward lab memory with `labfactory memory …` (see [Lab memory](../README.md#lab-memory)) and the `/api/memory/…` routes. Set up agents with the MCP notes in [Connect a coding agent](../README.md#connect-a-coding-agent) and the `LABFACTORY_AGENTS` variable below.

## Who can review

The shared Vercel demo uses public reviewer access. Anyone with the URL may read all work orders, download uploaded protocols and readings, inspect numerical control reports, approve or reject a numbered submission, and run an approved analysis. Public reviewers may also submit jobs and supply replacement controls when the workflow allows it. This applies to records uploaded before public review was enabled as well as new uploads. The history keeps prior decisions and attributes new public decisions to a single shared identity. In that mode anyone with the URL can also read all reference library text, including entries scoped to a single lab, add shared text that is pinned into every lab's new procedure work and sent to its worker, and share any entry.

Other deployments use named reviewer sign-in by default. Set `LABFACTORY_PUBLIC_REVIEW=1` and redeploy to enable public review. To restore named sign-in, configure the reviewer map and session key, remove the flag, and redeploy. MCP workers require their own bearer tokens in both modes.

## Shared reference collection

The application bundles source metadata, publisher links, evidence locations, original summaries and scope notes. A read-only SQLite index serves the same collection to the workspace and to agents. Search matches indexed terms, handles configured synonyms and ranks findings within the chosen instrument or technique. The evidence brief quotes the collection's summaries and links back to the records. Searches work offline after installation. Opening a publisher's document requires access to that site.

Agents can discover the following JSON resources with MCP resources/list and resources/templates/list over HTTP or stdio.

| Resource URI | Contents |
| --- | --- |
| `labfactory://references/catalog` | Exact model IDs, technique scopes, source counts and curated experiments with objectives, source IDs and equipment requirements |
| `labfactory://references/search/{instrument}/{query}` | Matches, limitations and citations for a URL-encoded objective. Use `all` for a cross-instrument search. |
| `labfactory://references/source/{source_id}` | One current curated record with its publisher link and digest |

Creating a reference work order snapshots the selected catalog records in the lab's private database. For each selected source with shared text, both reference-order actions pin the shared edition current when the order is created. Later edits apply only to new orders. The agent reads that snapshot through `get_work_order_context`. Its document IDs are available for citations. Published procedures enter the work order as external references. Selecting a model supplies planning context. Local firmware, accessories, performance and executable commands still need to be established by the lab. The SHA-256 digest identifies the curated record. The publisher hosts the underlying document.

Source text is stored in the application database (`library_texts`, `library_entries`), either shared or per lab. Each text is at most 256 KiB. The Vercel Blob backend's 8 MiB limit covers the whole database including this text, so use Turso for a library of any size. "Lab-private" is a usage scope, not access control, until accounts exist.

To expand coverage, add a model to an `instruments*.json` array and records to a source JSON array in `src/labfactory/reference_data/`. Record the publisher, stable URL, edition or DOI, precise locator, scope, technique and search topics. Give each record a unique ID. Link a model only when the manufacturer documents it or the authors say they used it. Technique labels, synonyms and example searches live in `search.json`. Run the suite and check a supported objective and an unsupported one before deploying the edition.

The `experiments` entries in `search.json` pair an objective with published procedures, independent research and requirements such as detectors or optical accessories. Each model has at least two guides. The suite runs each applicable guide against each model and checks the citations in the returned brief. For a procedure that explicitly prescribes a model, use `method_instrument_ids`. For equipment the publication actually used, use `instrument_ids`. Record a documented incompatibility in the scope note and `excluded_instrument_ids` so the procedure stays out of searches for that model. Selecting an experiment prioritizes its curated references. A reviewer can also enter a free-text objective.

## Honey analysis submissions

A reviewer creates a honey order with `POST /api/honey/orders`. The order pins the HI96800 manual, Hanna’s honey application guide, the IHC method and Barbour et al.’s study. A connected worker gets the references, original publisher links, instrument, objective and submission format from `get_work_order_context`. Creating an order leaves it open for the worker. To replay the previously authored example, use the client command in the README.

The submitted program chooses operations and supplies a conversion table, source roles and numerical tests. The host interprets the submitted operations on decimal numbers. For this example the agent chose to average the duplicate indices, linearly interpolate between tabulated values and round half up to one decimal place. Hanna and IHC publish the table. Interpolation and the reporting rule are choices in this simulation. The paper provides evidence of use on the same instrument. [Hanna application, p. 3](https://hannainst.de/media/8c/17/87/1675090525/Honiganalyse2023.pdf) · [IHC method 1, pp. 10–14](https://www.ihc-platform.net/wp-content/uploads/2024/08/ihcmethods2009.pdf) · [Barbour et al., physicochemical analysis](https://link.springer.com/article/10.1007/s44473-026-00307-1)

The verifier compares the submitted table with a digest calculated independently from the 61 published IHC pairs. It runs the agent’s tests and checks its numerical output for all 601 representable duplicate means in the supported interval. Each input must be a simulated 20 °C nD20 reading in increments of 0.0001. The overlap of the method and meter is 1.4740–1.5040. A reading outside that interval withholds the estimate. The digest on the approval identifies the exact artifact run. A result receipt records both readings, units, approval, worker, and the editions of all four source records. Validation on physical instruments or real honey requires a separate experiment.

## B12 source and result records

`POST /api/b12/orders` submits the checked-in `src/labfactory/b12_example.py` as a bundled example and runs the verifier for this work order. It reuses source written for this simulation. For a new agent-authored implementation, a reviewer can send `POST /api/b12/orders` with `{"mode":"agent"}` using a same-origin JSON request. This opens an ordinary MCP work order. The agent receives the pinned protocol and a function signature, writes its implementation, and submits `{"source":"..."}` through the existing tools. The command below submits a source file in the environment of its issued worker.

```sh
uv run --locked python examples/submit_remote_example.py "$order" \
  --url https://neal-lab-factory.vercel.app/mcp --worker lab-agent \
  --source src/labfactory/b12_example.py
```

The factory evaluates arithmetic, local assignments, indexing of the three readings, `sum(readings)` and `len(readings)` in a bounded interpreter. Expected reference values belong to the factory. Approval rechecks the numbered submission. Each saved reading set can be run on that approved release, and repeated requests return its original receipt. Reopening an order retrieves the stored readings, results and review history.

## Storage

A private Vercel Blob store can hold the SQLite snapshot, capped at 8 MiB. Each operation reads the current snapshot and conditionally writes the new state using its ETag. Larger deployments can use Turso with `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN`. When Blob stores uploaded files, back up the database and the separate content-addressed upload objects for either backend. Verify restored files against the SHA-256 digests on their saved records before switching the deployment. [Storage and recovery](analysis-api.md#storage-and-recovery)

Remote artifacts are limited to 128 KiB of compact UTF-8 JSON, 256 steps, 256 settings per action and 256 characters per instrument ID or command. Reviewer JSON imports are limited to 1 MiB per request.

Lab memory starts empty on a hosted database. A request never replays history into it, because on Turso each statement is a round trip and an existing database could need more time than one request has. After the first deploy that includes lab memory, build it from existing releases, rejections and runs once, from a machine with the same storage variables set:

```bash
TURSO_DATABASE_URL=… TURSO_AUTH_TOKEN=… uv run --locked labfactory memory backfill --hosted
```

Use `BLOB_READ_WRITE_TOKEN=…` instead for a Blob store, or `LABFACTORY_LOCAL_DB=…` for a local hosted-mode database. Each release and run is recorded as of when it happened, so calibrations and maintenance entered before the backfill still count as changes since then. The command holds the database's write lock until it finishes, so run it when the site is quiet. It prints how many rows it replayed and skipped; running it again changes nothing.

## Production configuration

Link the project directory to the intended Vercel project. For a private Blob snapshot or Blob-backed uploads, connect a private Blob store to Production so the integration supplies `BLOB_READ_WRITE_TOKEN`. Set the origin and identity variables below, then redeploy.

| Variable | Value |
| --- | --- |
| `LABFACTORY_PUBLIC_ORIGIN` | The portal’s HTTPS origin, such as `https://neal-lab-factory.vercel.app` |
| `LABFACTORY_PUBLIC_REVIEW` | Set to `1` for public review. Leave unset for named reviewer sign-in. |
| `LABFACTORY_REVIEWERS` | Required for named sign-in. JSON object mapping reviewer names to salted PBKDF2-SHA256 password verifiers. |
| `LABFACTORY_AGENTS` | JSON object mapping unique worker names to SHA-256 digests of separately issued high-entropy tokens |
| `LABFACTORY_SESSION_KEY` | Required for named sign-in. Independent random signing secret, at least 32 characters. |

Keep an administrator copy of each verifier map in a password manager or a private directory outside the repository. To add or rotate one credential, generate a random secret in your password manager. From `lab-factory/`, run the matching command below and paste the secret at its hidden prompt. Each command prints only the verifier to place in that identity’s map.

```sh
uv run --locked python -c 'from getpass import getpass; from labfactory.hosted_auth import password_hash; print(password_hash(getpass("Reviewer password: ")))'
uv run --locked python -c 'from getpass import getpass; from labfactory.hosted_auth import token_digest; print(token_digest(getpass("Random agent token: ")))'
```

Preserve the map entries for identities that continue to need access. After changing the production environment, deploy the project again. Restrict or retire previous deployment URLs that still use the old environment. Named reviewer sessions expire after eight hours. Changing a reviewer’s verifier or the session signing key invalidates affected sessions on the new deployment.

Give each agent only its own bearer token and worker name. The four work-order MCP tools list work, retrieve pinned context, claim and submit for analysis and procedure orders, and the read-only `get_lab_memory` reads what the lab has learned. Procedure drafts use six more: `claim_procedure_draft` leases the next queued draft, `submit_procedure_draft` records an authored draft after the server verifies it, `fail_procedure_draft` reports a failed attempt, and `worker_check_in` tells the site the worker is connected. `search_method_sources` and `submit_procedure_sources` find and attach published method sources for a draft that has none; they answer only in a local workspace and return an error on a hosted deployment. A reviewer can approve or reject using **Work orders** or the reviewer API. The release event records the reviewer identity, submission number and reviewed artifact digest. The Vercel project and storage administrators are trusted to manage credentials and stored data.

## Background worker

The server queues procedure drafts, offline apps, stage plots and tabular analyses and never runs a model itself. One worker process claims and completes all of it over the agent API. Run it on any machine with a signed-in Codex CLI:

```sh
labfactory worker --url https://neal-lab-factory.vercel.app/mcp --worker lab-agent \
  --token-file "$HOME/.config/labfactory/neal-lab-factory/agent-token" --interval 20
```

The worker name must be configured in `LABFACTORY_AGENTS` with its own token. Several workers may run at once: each draft is leased to one worker at a time, and a draft lease lasts 33 minutes. A failed draft is not offered again for five minutes, and a draft that fails three times stops until someone presses **Try drafting again** on the researcher's page, which shows its error. An analysis claim expires after 30 minutes, after which another worker may take the request over. Without a connected worker, new drafts wait in the queue.

The worker checks its Codex CLI sign-in about once a minute. While the CLI is not signed in, the worker claims nothing and does not check in, so the site reports that no worker is connected and stops queueing library-only orders for it; it logs `Codex CLI is not signed in; not claiming work.` once, checks again about once a minute, never exits, and logs `Codex CLI is signed in; claiming work.` when the sign-in returns. After three failed drafts in a row (a rate limit or an outage, for example) it stops claiming drafts and checking in for ten minutes and logs `3 drafts failed in a row; not claiming drafts for 10 minutes.`; it then tries one draft, and a further failure pauses it again at once. Analysis work continues during a pause.

Against a hosted site, poll every 15 to 30 seconds (`--interval`; the default is 5). On the Vercel Blob backend each heartbeat is a whole-database write, at most once a minute per worker. The worker logs one line per event to stderr, prefixed `Worker:`; it never prints a token. `--once` runs a single cycle and exits.

**Upgrading.** A Mac worker installed before this release keeps running the old one-pass script. That script never checks in, so the site reports no worker connected until you run `install_analysis_worker.py` again from the new release.

**First worker after upgrading.** Every procedure draft that was left without a submission, for example by an earlier "drafter unavailable" error, is now queued. Once the first worker connects it drafts them all automatically, at up to about fifteen model calls each. To see them first, call `GET /api/procedure-drafts`: the drafts with status `drafting` are the ones waiting for a worker.

To keep a worker running on a Mac, run the installer from `lab-factory/` in a committed release for the signed-in user.

```sh
python3 scripts/install_analysis_worker.py --url https://neal-lab-factory.vercel.app/mcp \
  --worker lab-agent --token-file "$HOME/.config/labfactory/neal-lab-factory/agent-token"
launchctl print "gui/$(id -u)/com.labfactory.analysis-author"
```

It runs one long-lived `python -m labfactory.worker` process, started at login and restarted by launchd if it stops, so the count that stops retrying a failing analysis request after three failures survives between polls. It polls every 20 seconds and checks in with the site every minute while it works. The installed worker uses a version-specific Python environment under `~/.local/share/labfactory/analysis-worker/`. Its logs are in the `logs/` subdirectory. An explicit `needs_input` stops that order for reviewer attention. Correct incomplete inputs by creating a new order with a revised protocol or mapping. To process one analysis order manually, run `python -m labfactory.tabular_worker --url URL/mcp --worker NAME --token-file PATH --order WO-N` in the project environment.
