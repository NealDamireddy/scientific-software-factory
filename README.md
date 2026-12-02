# Lab Factory

Lab Factory is a researcher workspace for lab projects. Start at **What are you investigating?** to open or create a project. A project holds experiments, procedures and analysis apps. Lab Factory finds the readings, procedures and apps that fit your question. Under **Lab operations**, **Work orders** lists the work your agents submit for review, and **Reference library** lets you find manuals and published methods for an instrument. [Lab Factory guide](lab-factory/README.md)

## Run the app

With Node.js, npm and uv installed, run these commands from the repository root.

```sh
npm ci
npm start
```

Open [Lab Factory on localhost](http://127.0.0.1:8000/). The workspace saves projects, experiments and work orders in `runs/lab-factory/portal.sqlite3`.

When you ask a question with no method text, the local worker can find published sources first. [Find sources for a procedure](lab-factory/README.md#find-sources-for-a-procedure)

| What do you want to do? | Where to start |
| --- | --- |
| Upload a protocol and CSV with simulated caffeine or density readings | [Upload and review an analysis](lab-factory/docs/analysis-api.md) |
| Create a local work order, connect an agent, or review a submission | [Local quickstart](lab-factory/README.md#local-quickstart) |
| Find an instrument manual or published method for an experiment | [Reference library guide](lab-factory/README.md#find-evidence-for-an-experiment) |
| Deploy to Vercel and manage access | [Deployment and access](lab-factory/docs/hosted.md) |

The shared demo uses public reviewer access. Anyone with its URL can read uploads and make review decisions. Use the supplied examples or data you can share publicly.

## Working in the repository

Everything lives in `lab-factory/` and `reference-ui/`.

- `lab-factory/src/labfactory/` holds the Python service, the `labfactory` CLI and the MCP tools. `lab-factory/src/lab_codex_worker/` holds the local Codex worker launcher.
- `reference-ui/` holds the researcher workspace. `npm run build:lab` builds it into `lab-factory/public/research/`.
- `lab-factory/tests/` holds the backend tests. `tests/integrated/` holds the browser tests.

To run the backend tests, start at the repository root.

```sh
cd lab-factory
uv sync --locked
uv run --locked pytest tests
```

To check the workspace, run `npm run typecheck` in `reference-ui/`. [Workspace guide](reference-ui/README.md)

The EVOLVE demos and the earlier sample-data web app are kept on the branch `archive/evolve`.

## License

[MIT License](LICENSE)
