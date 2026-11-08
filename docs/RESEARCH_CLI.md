# Research CLI

`video-studio research "topic"` requests a structured research report from the Perplexity Agent API. Set `PERPLEXITY_API_KEY` in the environment before running it. This request uses the paid API; a Perplexity subscription does not establish API access or a spending limit. The command sends the topic to Perplexity. Do not put secrets or private source material in the topic unless you intend to share it with that provider.

Use `--model MODEL` to request another supported model, and `--json` for machine-readable output. The request uses medium effort, a 4,096 output-token limit, a 120-second client timeout, and does not request provider-side response storage. These limits do not establish a dollar budget. A timeout does not prove the provider stopped or that no charge occurred.

Sources and confidence scores are model-generated and unverified. Check the original sources before relying on a report. This command does not publish content or feed the video pipeline. It does not replace the existing medical research guardrails.

The provider contract is based on the [Agent API](https://docs.perplexity.ai/docs/agent-api/quickstart) and [structured output](https://docs.perplexity.ai/docs/agent-api/building-agents/shape-output) documentation. Tests mock provider responses; live API and cost behavior have not been verified.
