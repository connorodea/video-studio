# Agent harness evaluation

Reviewed 2026-11-06. This is a design evaluation, not a benchmark. FilmFusion already has an agent, tool grants, conversations, and job services in the parallel agent API work. Keep those as the product boundary; do not create a second public agent or permission system merely to adopt a harness.

Hermes also already exists in the separate `aividio-orchestrator` project: its [README](/Volumes/ToshibaODEA/worktrees/aividio-orchestrator/fleet-orch-004/README.md) describes a Hermes-based lane orchestrator, and [its phase 2 record](/Volumes/ToshibaODEA/worktrees/aividio-orchestrator/fleet-orch-004/docs/PHASE2.md) describes a shadow-mode install. A read-only cron listing at 2026-11-06 22:45 UTC reported `orchestrator-tick` active and its 15:44 MST run as `ok`; this is a point-in-time scheduler observation, not proof that all orchestrator functions or FilmFusion integrations work. The older phase 2 record says paused, while the [task list](/Volumes/ToshibaODEA/worktrees/aividio-orchestrator/fleet-orch-004/docs/TASKS.yaml) records a later resume. Do not add another Hermes runtime to FilmFusion.

| Candidate | Useful capabilities documented upstream | Fit and limits for FilmFusion |
| --- | --- | --- |
| Existing FilmFusion agent | The agent API lane contains conversations, tool grants, tool modes, and action traces. | Best first path: extend the existing services and expose only authorized video operations. Branch state is not evidence that a feature has shipped. |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent) | Its docs describe MCP, OpenRouter-compatible providers, toolsets and several terminal backends. | Worth testing as an **external client** against a tenant-scoped FilmFusion MCP interface. Hermes plugins can run local code; [its plugin docs](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/plugins/index.md) do not define a plugin sandbox. Do not give it direct Resolve scripting access or assume its terminal sandbox isolates Resolve. |
| [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/) | The Python SDK documents agents, sessions, MCP and non-OpenAI model adapters. | Candidate for a bounded, offline adapter evaluation if the existing agent needs SDK functionality. Provider compatibility varies; test the actual OpenRouter endpoint and models instead of assuming identical tool or streaming behavior. This is distinct from the hosted Agents API. |
| [LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence) | Checkpointers persist graph state and support resumption; stores hold separately scoped application data. | Candidate for long multi-step workflows only if measured recovery or review needs exceed existing jobs. Checkpoints are not proof a Resolve mutation stopped, nor a substitute for application authorization or reconciliation. |

## Recommended evaluation

1. Finish the existing agent API and resource-ownership contract with the owning lanes. Keep Resolve execution disabled until its isolation and recovery requirements are met.
2. Build one **offline** contract suite using the same fake editing service for each candidate. Measure successful tool selection, correct tenant context, handling of malformed tool output, cancellation, duplicate calls, interrupted runs, and output validity. Capture latency and token usage when live model tests are available within the configured budget.
3. For Hermes, use a disposable environment and explicitly allow only the test MCP server. Its documentation describes [MCP plugin allowlists](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/plugins.md); independently test actual process, filesystem, credential, and network boundaries before use.
4. For any graph or session framework, test a crash immediately before and after a mocked side effect. A checkpoint or timeout cannot determine whether a remote edit occurred; keep the job ledger and operation-specific reconciliation authoritative.
5. Compare results and operational costs before adding a dependency. This evaluation did not exercise a harness against FilmFusion or establish production readiness.

No framework choice removes the need for tenant and asset authorization, isolated Resolve instances, version checks, controlled file access, audit logs, or a safe recovery policy.
