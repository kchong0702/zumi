# Coding guidelines

These rules apply to all code in the harness. For how the harness is put together, read [the architecture overview](../architecture/overview.md).

## Follow the library's convention

Before you build a mechanism, check whether LangChain, LangGraph, deepagents, AG-UI or another library the harness uses already has one. If it does, use it the way its documentation shows. Don't invent a parallel version.

Examples in this codebase:

| Need                                               | Convention used                                                                                                                                                                              |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Offer a tool only after a skill is read            | deepagents `metadata.include_tools` with `SkillsMiddleware(tools=...)`                                                                                                                       |
| Serve an agent's graph over AG-UI                  | `ag-ui-langgraph`'s `LangGraphAgent`                                                                                                                                                         |
| Continue a resumed run from a checkpoint           | `ag-ui-langgraph`'s continue mode, with `forwardedProps.nodeName`                                                                                                                            |
| Keep a conversation across turns                   | A LangGraph checkpoint thread per `threads` row, saved by the agent runtime's `GrpcCheckpointer`                                                                                             |
| Use an MCP server's tools                          | `langchain.mcp`'s `MCPAdapter`                                                                                                                                                               |
| Pass a client's choice, such as a mode, into a run | AG-UI `forwardedProps`, which `ag-ui-langgraph` puts into the graph's input                                                                                                                  |
| Answer without the agent's model, in code          | A `before_agent` hook that jumps to the end, with `hook_config(can_jump_to=["end"])`                                                                                                         |
| Give the model a tool's failure as its result      | LangChain's `ToolErrorMiddleware`, given the tools it covers                                                                                                                                 |
| Summarise a long thread                            | LangChain's `SummarizationMiddleware`                                                                                                                                                        |
| Try a failed model call again, or on another model | LangChain's `ModelRetryMiddleware` and `ModelFallbackMiddleware`, from `model_call_middleware`                                                                                               |
| Pick the model an agent runs on for a run          | LangChain's `ModelRouterMiddleware`, from `model_router_middleware`, with a `BaseDecisionModel` as its classifier                                                                            |
| Register a run with another service as the user    | Keycloak's standard token exchange, as the harness's own client                                                                                                                              |
| Call the MCP server as the run's user              | A run token from the Zumi API, sent by an `httpx.Auth` on the MCP connection                                                                                                                 |
| Check a local tool against the run token's scope   | A LangChain `AgentMiddleware` with `awrap_tool_call`, as `ToolScopeMiddleware` does                                                                                                          |
| Let an agent edit a folder                         | A deepagents `FilesystemBackend` route with `FilesystemPermission` rules, as the wiki                                                                                                        |
| Do something when the agent ends, or send it back  | A node after the agent in a LangGraph `StateGraph`, with a conditional edge back to it, as Sothoth's graph                                                                                   |
| Show the client a message only once it is checked  | `ag-ui-langgraph`'s `emit-messages` metadata and `manually_emit_message` event                                                                                                               |
| Count a run's tokens and tool calls                | A LangChain `AsyncCallbackHandler`                                                                                                                                                           |
| Cap how often one tool is called in a run          | LangChain's `ToolCallLimitMiddleware`, as Sothoth's research limits                                                                                                                          |
| Hand part of an agent's own job to a subagent      | A deepagents `SubAgent` in `build_agent`'s `subagents`, run by `task`, with `response_format` for what it returns, as Sothoth's researcher                                                   |
| Check a Keycloak token                             | PyJWT with its `PyJWKClient`                                                                                                                                                                 |
| Wire singletons and dependencies                   | `dependency-injector` containers                                                                                                                                                             |
| Tell another service of a change once it commits   | An `outbox` row written in the change's transaction, sent by the relay's `OutboxWorker` through `MessageQueue` with its id as `Nats-Msg-Id`                                                  |
| Hand work to one free process and try it again     | An `outbox` row on a `Subject` of its own, handled by an `OutboxWorker` given one function, and a `RunSignal` `NOTIFY` sent with that transaction, as `threads.wake` does with `Runner.wake` |
| Repeat a job of the harness's own                  | A command in `src/jobs/` that does what is due once, started by a clock outside the harness, with what is due in the feature's own table                                                     |

If the library's convention doesn't fit, say why in the PR description before you write your own.

## Agents and subagents

Read [the architecture overview](../architecture/overview.md) for how an agent is put together. When you write one:

- An agent owns all its tools and skills. Keep them in its own `tools/` and `skills/` folders.
- A tool that only one skill uses is a skill tool. List it under `metadata.include_tools` in that skill's `SKILL.md`, and pass it to `build_agent` in `skill_tools`, so the agent is offered it only after it reads the skill.
- To give an agent a subagent, such as Zumi handing a question to Sothoth, add a tool to the agent that runs the subagent's graph, opened with its container's `open_graph`: the task's description as its only message, none of the caller's state, and only its final message back. This departs on purpose from deepagents' `task`, which passes the caller's state in and merges the subagent's changed keys back. Doing neither means parallel tasks can't clash on a shared key. Turn any error from the subagent's run, except LangGraph's `GraphBubbleUp`, into a `ToolException`, so a failed task fails only its own step. Build the subagent before the agent whose tool runs it.
- To split one agent's own job, such as deep research giving each sub-question to a researcher that shares its sources and limits, pass a deepagents `SubAgent` to `build_agent` in `subagents` and let the agent run it with `task`. Give it a `response_format` for what it hands back, and keep a state key it changes private (`PrivateStateAttr`) or give the key a reducer, so `task` calls run side by side don't clash.
- Build each agent in one place, `build_agent` in its `agent.py`, and use that build wherever it runs, served on its own or as a subagent. Its container only wires it. Change what it is offered per run with config and middleware, not with a second build. Build it per run, in `make_graph` in its `graph.py`, only when its tools depend on the run: when they come from something the run holds open, as Sothoth's browser tools do, or when they are loaded with the caller's token, as Zumi's and Sothoth's MCP tools are.

## Simplicity

- Keep it simple. Add an abstraction, layer, base class or registry only when the task needs it now.
- Write something that is used in only one place inline. Don't extract it into a variable, function or type.
- Prefer a library over custom logic.
- Make the smallest change that does the task.
- Don't nest a function inside another function when a module-level function works.
- Remove folders, files and code that nothing uses anymore.

## Layout

- Name Python packages and modules in snake_case. Hyphens appear only in app folders under `apps/`, skill folders, and the names of Markdown, config and migration files.
- Group related files into a folder.
- Put a helper above the function that uses it. Put the file's main item at the bottom.
- Start a file with its imports: no module docstring and no comment at the top.
- Let `__init__.py` only re-export.
- Put plain data types (models that hold only data) that several modules import in `schemas.py`, enums in `enums.py` and editable text in `values.py`. Keep one that only one place uses in that place.
- Keep an exception that one package uses inside that package.
- Put tests under `tests/`, mirroring `src/`.
- Take settings such as URLs, limits and model names from config. Never hardcode them.
- Write `.env.example` with no comments and no commented-out variables. Leave each secret empty, and give every other variable the value that bootstraps the app locally.

## Database

- Give each feature a folder in `src/features/` with the files it needs, such as `runs`, `quizzes` or `feedback`, which keeps no tables: `enums.py` for enums only, `constants.py` for fixed values that several modules import, `models.py` for the tables, `schemas.py` for the pydantic models, `repository.py` for the queries, `domain.py` for the feature's pure rules, which touch no database, network or files, `service.py` for a service class holding the feature's steps, which calls `domain.py`, which never imports FastAPI and raises the errors of `src/core/exceptions.py`, `router.py` for its routes, the only file that deals with HTTP, and `errors.py` when it has its own exceptions. `src/app/routers.py` mounts each feature's router, and `src/app/handlers/exception.py` turns the services' errors into responses.
- Give what more than one feature uses, such as `Author` or the outbox, a folder of its own in `src/shared/`, with the same file names as a feature: `src/shared/author/enums.py`.
- Give each outbox `Subject` one subclass of `OutboxPayload` ending in `Payload` for what its messages hold, in `src/shared/outbox/schemas.py`.
- Define each table as a SQLAlchemy ORM model in its feature's `models.py`, with `Mapped` types, and import it in `src/db/models.py`, which is how Alembic finds it. Don't use `Table` objects.
- Keep `src/db/` to what every feature shares: the engine, the ORM `Base`, `AuditMixin`, `EnumText` and the routes' `database` dependency in `session.py`. `src/infrastructure/stores/` is only for what LangGraph keeps in Postgres.
- Run, queue, cancel and follow a run only through agent_runtime's public API, through `Runner` in `src/core/runners/runner.py`, and run its graph only in a `RunHandler`. Don't copy what the agent runtime manages, such as a run's status, attempts, leases, events or the input it keeps to replay the run, into the harness's tables. Keep the harness's own facts about a run, such as whether a due job sent it, on `harness.runs`. A signal of the harness's own between processes, such as a wake, is a `RunSignal` `NOTIFY` sent in the transaction that adds its outbox row.
- Read and write the tables through an `AsyncSession`, with queries on the models. Use `EnumText` for a column that holds an enum.
- Leave primary keys, foreign keys and unique constraints unnamed: `Base`'s naming convention names them. Give a check only its own part, such as `subject`, which becomes `ck_threads_subject`.
- Give every table `AuditMixin`, which records when and by whom a row was created and last changed. `created_by` and `updated_by` are only for that audit: a column with a meaning of its own, such as who wrote an experiment, gets its own name. An `on_conflict_do_update` sets `updated_at` and `updated_by` itself, since SQLAlchemy only fills them in on an update.
- In a repository, import the feature's own models as `models`, such as `models.Quiz`, so a table isn't mistaken for a pydantic type. Import another feature's model by name.

## Prompts

- Never hardcode a system prompt or a middleware's prompt in Python. Both go in prompt files. A tool's description and error messages, and a failure reason the user sees, stay in the code they belong to.
- Put an agent's system prompt in `src/agents/<agent>/prompts/system.md`. Add `system.<model_family>.md`, such as `system.claude.md`, only when one model family needs different wording. Zumi's is followed by `research.md` or `research_off.md`: put what holds only while the user has Research on in the first.
- Put each check's, middleware's and tool's prompt in its own file in the agent's `prompts/checks/`, `prompts/middlewares/` or `prompts/tools/`, named after its module, and read it with `read_prompt`. Mark where run data goes with a `$name` placeholder and fill it with `string.Template`, so braces in the prompt stay literal. Read it with `read_prompt` each time it is used and don't keep the text, such as in a `functools.cache` function, so a new version takes effect without a restart.
- Start each prompt file with the front matter `read_prompt` validates: `version`, `description`, `author`, `date` and `status`. Quote `version`, such as `"1.10"`, because YAML reads an unquoted `1.10` as the number 1.1. Raise `version` and set `date` when you change the text: a change under the same version isn't published (see [Prompts in MLflow](../architecture/overview.md#prompts-in-mlflow)).

## Types

- Use the real type. Don't use `Any` or a bare `dict`.
- Put `model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)` inside each pydantic class. Don't add a base class only to share config.
- Mark an overriding method with `@override`.
- Prefer being explicit over silencing a linter or type checker.
- Parse outside data into a model at the boundary, and trust the type after that.

## Names

- A name says exactly what the thing is or does. Rename a misleading name.
- Give a table's class its table's name, such as `Thread` for `threads`, and end the name of a DTO that returns a table's row to the app in `Read`, such as `ThreadRead`, and of one that rows are written from in `Write`, such as `QuizWrite`.
- A class-based middleware (an `AgentMiddleware` subclass) is named for what it provides, as a noun phrase ending in `Middleware`, such as `ToolAllowlistMiddleware`. A function-based middleware (one made with a decorator such as `@wrap_model_call` or `@before_agent`) is named for what it does, starting with a verb, such as `dynamic_model_call`. Its module has the same name, in snake case.
- Start the name of each public function in a feature's `repository.py` that reads or writes the database with the CRUD verb for its main effect: `create_*` inserts, `get_*` returns one row or None, `list_*` returns many, `update_*` changes rows and `delete_*` removes them. When a function does two of these, join the verbs, such as `get_or_create_*`. Use another verb only for an operation that is not plain CRUD, such as `lock`, `count_*`, `has_*`, or `lease_*` for outbox messages.

## Docstrings and comments

- Don't put a docstring on a class itself, except a table's model in `models.py`, whose docstring says what a row is. Its columns need none when their names say enough.
- Give every function, and every field in a class, a docstring of at most two lines. Say what it does, not what happens around it, and never name its callers or other modules.
- Give every pydantic model `use_attribute_docstrings=True` in its `model_config`, so each field's docstring is its description. Keep `Field(description=...)` only where there is no class body, such as a tool's `create_model` arguments. `tests/test_model_docstrings.py` checks that every model has the setting and every field a description.
- A tool's schema carries its description, and the model sees each description once.
- Don't write code comments. Log with structlog, not `print`.

## Migrations

Migration files and `env.py` follow Alembic's own output, so the layout and comment rules above don't apply to them.

- Generate every migration with `alembic revision --autogenerate`. Keep the file as Alembic and its ruff post-write hooks write it, its comments included.
- `env.py` and `script.py.mako` start from `alembic init -t async`. Leave `script.py.mako` as Alembic's template. Change `env.py` only where the app needs it, such as its database URL, engine, metadata, the tables it manages and its schema. It also takes a Postgres advisory lock keyed to the app (`pg_advisory_xact_lock(hashtext('harness migrations'))`, as in alembic#633) at the start of the migration transaction, before creating the schema, so migrations started together run one at a time.
- Don't use `autocommit_block()` in a migration. It commits the migration transaction early and so releases the lock.
- Write each migration so the previous release still works on the new schema. An older image can't upgrade a newer database, so roll back past a migration by downgrading first.
- When autogenerate misses something, fix the model in `models.py` so that it generates it. Don't edit the migration.
- If a migration needs a line autogenerate can't write, list each such line in the PR and say why.

## Tests

- Assert what a user of the code can observe, not how it works inside.

## Git

- Use Conventional Commits: `type(scope): summary`, with `feat`, `fix`, `refactor` or `chore`, and `harness` or the agent's name as the scope.
- Rebase onto the base branch. Never merge it in. Force-push only after a rebase, with `--force-with-lease`.
- Show evidence in the PR that the change works, and keep the PR small enough to review.
