import { defineWorkflow, z } from "@malhashemi/opencode-dynamic-workflows/workflow"

const Answer = z.object({
  answer: z.string(),
  confidence: z.number().min(0).max(1),
  key_points: z.array(z.string()).max(5),
})

const Synthesis = z.object({
  summary: z.string(),
  consensus: z.array(z.string()).max(6),
  disagreements: z.array(z.string()).max(4),
  recommendation: z.string(),
})

export default defineWorkflow({
  meta: {
    name: "model-consensus",
    description: "Ask independent non-Copilot models the same question, then synthesize agreement and disagreement",
    whenToUse: "For design decisions, root-cause hypotheses, or ambiguous questions",
    phases: [{ title: "answers" }, { title: "synthesize" }],
    args: z
      .object({
        question: z.string().min(1),
        context: z.string().default(""),
      })
      .default({ question: "Summarize the current project status from the provided context.", context: "" }),
    permissions: [{ action: "edit", resource: "*", effect: "deny" }],
    concurrency: 3,
  },
  async run({ agent, parallel, collect, phase, log, args }) {
    phase("answers")
    const candidates = [
      { label: "deepseek", model: "opencode-go/deepseek-v4.1-flash" },
      { label: "glm", model: "opencode-go/glm-5.3-flash" },
      { label: "mimo", model: "opencode-go/mimo-v2.6-flash" },
    ]
    const answers = collect(
      await parallel(
        candidates.map(
          (c) => () =>
            agent(
              `Answer this question carefully and concisely.\n\nQuestion: ${args.question}\n\nContext:\n${args.context}\n\nReturn structured answer with confidence and key points.`,
              { label: c.label, phase: "answers", model: c.model, subagent: "ai-ops", schema: Answer },
            ).then((a) => a && { model: c.model, ...a }),
        ),
      ),
    )
    log(`${answers.length}/${candidates.length} model answer(s) returned`)
    if (answers.length === 0) return { candidates: [], synthesis: null }

    phase("synthesize")
    const synthesis = await agent(
      `Synthesize the independent answers below. Identify consensus, disagreements, and one recommendation. Be explicit when a claim is unsupported.\n${JSON.stringify(answers)}`,
      { label: "synthesize", phase: "synthesize", model: "opencode-go/deepseek-v4.1-flash", subagent: "ai-ops", schema: Synthesis },
    )
    return { candidates: answers, synthesis }
  },
})
