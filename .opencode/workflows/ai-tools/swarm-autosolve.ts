import { defineWorkflow, z } from "@malhashemi/opencode-dynamic-workflows/workflow"

const SolvePlan = z.object({
  summary: z.string(),
  files_in_scope: z.array(z.string()).max(12),
  verify_command: z.string(),
})

const ImplementationResult = z.object({
  summary: z.string(),
  files_changed: z.array(z.string()),
  notes_for_reviewer: z.string(),
})

const ReviewVerdict = z.object({
  verdict: z.enum(["approve", "request-changes"]),
  feedback: z.string(),
  issues: z.array(z.string()).max(8).default([]),
})

export default defineWorkflow({
  meta: {
    name: "swarm-autosolve",
    description:
      "Multi-agent autonomous Coder <-> Reviewer <-> Verification loop powered by DeepSeek v4.1 Flash + GLM 5.3 Flash",
    whenToUse:
      "For end-to-end bug fixes, feature implementation, or CI remediation requiring coding, local verification, and adversarial peer review",
    phases: [
      { title: "plan" },
      { title: "implement" },
      { title: "verify" },
      { title: "review" },
    ],
    args: z.object({
      objective: z.string().describe("Concrete coding or bug-fix objective"),
      verify_cmd: z
        .string()
        .default("uv run ruff format --check && uv run ruff check")
        .describe("Verification command executed after coding"),
      max_rounds: z.number().int().min(1).max(3).default(2),
    }),
    concurrency: 2,
  },
  async run({ agent, phase, log, $, args }) {
    phase("plan")
    const plan = await agent(
      `Inspect the repository and produce a minimal atomic implementation plan for:\n${args.objective}\n\nFollow AGENTS.md strictly (uv run, no from __future__, no # type: ignore).`,
      {
        label: "planner",
        phase: "plan",
        model: "opencode-go/deepseek-v4.1-flash",
        subagent: "workflow-orchestrator",
        schema: SolvePlan,
      },
    )

    let feedback = ""
    let lastVerdict: z.infer<typeof ReviewVerdict> | undefined
    const dialogue: Array<{ round: number; from: string; to: string; note: string }> = []

    for (let round = 1; round <= args.max_rounds; round += 1) {
      phase("implement")
      const impl = await agent(
        `Round ${round}/${args.max_rounds}. Implement the objective with minimal diffs and tests.\n\nObjective: ${args.objective}\nPlan: ${JSON.stringify(plan)}\n${feedback ? `\nPrevious Reviewer/Verification feedback to fix:\n${feedback}` : ""}`,
        {
          label: `coder-r${round}`,
          phase: "implement",
          model: "opencode-go/deepseek-v4.1-flash",
          subagent: "workflow-orchestrator",
          schema: ImplementationResult,
        },
      )
      dialogue.push({
        round,
        from: `coder-r${round}`,
        to: `reviewer-r${round}`,
        note: impl?.notes_for_reviewer ?? impl?.summary ?? "Completed coding round",
      })

      phase("verify")
      const checkCmd = plan?.verify_command || args.verify_cmd
      const verifyRes = await $`bash -lc ${checkCmd}`
      const verifyOk = verifyRes.exitCode === 0
      log(`Round ${round} verify exit=${verifyRes.exitCode}`)

      phase("review")
      const diffText = (await $`git diff --unified=3`).stdout.slice(0, 12000)
      lastVerdict = await agent(
        `Adversarially review Round ${round} changes for objective: ${args.objective}\n\nVerify command (${checkCmd}) exit=${verifyRes.exitCode}:\n${(verifyRes.stdout + "\n" + verifyRes.stderr).slice(-2000)}\n\nDiff:\n${diffText}`,
        {
          label: `reviewer-r${round}`,
          phase: "review",
          model: "opencode-go/deepseek-v4.1-flash",
          subagent: "security-sentinel",
          schema: ReviewVerdict,
        },
      )
      dialogue.push({
        round,
        from: `reviewer-r${round}`,
        to: round < args.max_rounds ? `coder-r${round + 1}` : "done",
        note: `${lastVerdict?.verdict ?? "unknown"}: ${lastVerdict?.feedback ?? ""}`,
      })

      if (verifyOk && lastVerdict?.verdict === "approve") {
        log(`Auto-solve converged and approved in round ${round}`)
        break
      }
      feedback = [
        verifyOk ? "" : `Verify failed (exit ${verifyRes.exitCode}): ${(verifyRes.stdout + "\n" + verifyRes.stderr).slice(-1500)}`,
        lastVerdict?.feedback ?? "",
        ...(lastVerdict?.issues ?? []),
      ]
        .filter(Boolean)
        .join("\n")
    }

    return {
      objective: args.objective,
      plan,
      verdict: lastVerdict,
      dialogue,
    }
  },
})
