import { defineWorkflow, z } from "@malhashemi/opencode-dynamic-workflows/workflow"

const QaResult = z.object({
  url: z.string(),
  title: z.string(),
  heading: z.string().nullable().describe("Main h1 heading text, or null when absent"),
  pass: z.boolean(),
  evidence: z.string().describe("Observed DOM/browser tool evidence, not an HTTP fetch"),
})

export default defineWorkflow({
  meta: {
    name: "qa-smoke",
    description: "Run one browser QA check with the Playwright MCP custom agent (no Copilot quota)",
    whenToUse: "Before shipping a UI change or when a quick real-browser smoke test is needed",
    phases: [{ title: "browser-qa" }],
    args: z
      .object({
        url: z.string().default("https://example.com"),
        expectTitle: z.string().default("Example Domain"),
      })
      .default({ url: "https://example.com", expectTitle: "Example Domain" }),
    permissions: [{ action: "edit", resource: "*", effect: "deny" }],
    concurrency: 1,
  },
  async run({ agent, phase, log, args }) {
    phase("browser-qa")
    const result = await agent(
      `You must use the Playwright MCP browser tools (not a raw HTTP fetch) to open ${args.url}. Read the live page title and main h1 heading. The expected title is ${JSON.stringify(args.expectTitle)}. Set pass=true only if the observed title matches and the page loaded, and include the tool observations as evidence. Do not edit files or print secrets.`,
      {
        label: "browser-qa",
        phase: "browser-qa",
        subagent: "playwright-qa",
        model: "opencode-go/deepseek-v4.1-flash",
        schema: QaResult,
      },
    )
    log(result ? `title=${result.title} pass=${result.pass}` : "QA unit failed")
    return result
  },
})
