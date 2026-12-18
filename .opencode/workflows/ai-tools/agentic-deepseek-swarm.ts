import { defineWorkflow, z } from "@malhashemi/opencode-dynamic-workflows/workflow"

const Plan = z.object({
  complexity: z.enum(["simple", "complex"]),
  rationale: z.string(),
  lanes: z
    .array(
      z.object({
        id: z.string(),
        subagent: z.enum([
          "workflow-orchestrator",
          "security-sentinel",
          "test-smith",
          "doc-scribe",
          "cleaner",
          "ai-ops",
        ]),
        model: z.enum(["opencode-go/deepseek-v4.1-flash", "opencode-go/glm-5.3-flash"]),
        focus: z.string(),
      }),
    )
    .min(1)
    .max(5),
})

const LaneOutput = z.object({
  summary: z.string(),
  questions_for_peers: z.array(z.string()).max(4).default([]),
  findings: z
    .array(
      z.object({
        severity: z.enum(["Critical", "Warning", "Suggestion"]),
        file: z.string(),
        line: z.number().int().nullable(),
        title: z.string(),
        evidence: z.string(),
        suggestion: z.string(),
      }),
    )
    .max(8),
})

const PeerDialogueOutput = z.object({
  messages: z
    .array(
      z.object({
        to: z.string(),
        stance: z.enum(["agree", "challenge", "refine", "answer", "handoff"]),
        message: z.string(),
      }),
    )
    .max(4),
})

const VerifiedReport = z.object({
  verdicts: z
    .array(
      z.object({
        severity: z.enum(["Critical", "Warning", "Suggestion"]),
        file: z.string(),
        line: z.number().int().nullable(),
        title: z.string(),
        holds: z.boolean(),
        evidence: z.string(),
        suggestion: z.string(),
      }),
    )
    .max(12),
  executive_summary: z.string(),
  next_actions: z.array(z.string()).max(5),
})

export default defineWorkflow({
  meta: {
    name: "agentic-deepseek-swarm",
    description:
      "5-phase agentic multi-agent swarm (Plan -> Concurrent Specialists -> Inter-Agent Peer Dialogue -> Adversarial Verify -> Synthesize) powered by DeepSeek v4.1 Flash + GLM 5.3 Flash cleaner tier",
    whenToUse:
      "For complex PR reviews, architecture audits, multi-file debugging, or pre-merge verification requiring parallel specialists that talk to each other",
    phases: [
      { title: "plan" },
      { title: "fanout" },
      { title: "peer-dialogue" },
      { title: "verify" },
      { title: "synthesize" },
    ],
    args: z
      .object({
        objective: z
          .string()
          .default("Review current changes for correctness, security, tests, and hygiene."),
        base: z
          .string()
          .default("")
          .describe("Optional git base ref for diff context"),
      })
      .default({
        objective: "Review current changes for correctness, security, tests, and hygiene.",
        base: "",
      }),
    permissions: [{ action: "edit", resource: "*", effect: "deny" }],
    concurrency: 4,
  },
  async run({ agent, parallel, collect, phase, log, $, args }) {
    phase("plan")
    let base = args.base.trim()
    if (base && (base.startsWith("-") || !/^[A-Za-z0-9._/~^@{}-]+$/.test(base))) {
      throw new Error(`Invalid git base ref: ${base}`)
    }
    if (!base) {
      const originMaster = await $`git rev-parse --verify --quiet origin/master`
      if (originMaster.exitCode === 0 && originMaster.stdout.trim()) {
        const mb = await $`git merge-base HEAD ${originMaster.stdout.trim()}`
        if (mb.exitCode === 0 && mb.stdout.trim()) base = mb.stdout.trim()
      }
      if (!base) base = "HEAD"
    }
    const diffStat = (await $`git diff --stat ${base}`).stdout.trim()
    const plan = await agent(
      `Plan a concurrent multi-agent workflow for this objective.\n\nObjective: ${args.objective}\n\nDiff stat (${base}):\n${diffStat || "(no diff)"}\n\nAssign 2-4 focused specialist lanes with unique IDs. Use opencode-go/deepseek-v4.1-flash for deep reasoning/security/tests and opencode-go/glm-5.3-flash for mechanical cleaner/doc checks.`,
      {
        label: "planner",
        phase: "plan",
        model: "opencode-go/deepseek-v4.1-flash",
        subagent: "workflow-orchestrator",
        schema: Plan,
      },
    )
    const lanes = plan?.lanes ?? [
      {
        id: "security",
        subagent: "security-sentinel" as const,
        model: "opencode-go/deepseek-v4.1-flash" as const,
        focus: "Audit security, secret safety, and workflow injection vectors.",
      },
      {
        id: "tests",
        subagent: "test-smith" as const,
        model: "opencode-go/deepseek-v4.1-flash" as const,
        focus: "Verify test coverage, assertions, and regression risks.",
      },
      {
        id: "cleaner",
        subagent: "cleaner" as const,
        model: "opencode-go/glm-5.3-flash" as const,
        focus: "Spot mechanical lint, formatting, dead code, and doc drift.",
      },
    ]
    log(`Planned ${lanes.length} specialist lane(s) (complexity=${plan?.complexity ?? "complex"})`)

    phase("fanout")
    const laneResults = collect(
      await parallel(
        lanes.map(
          (lane) => () =>
            agent(
              `Execute specialist lane '${lane.id}' for objective: ${args.objective}\nFocus: ${lane.focus}\nBase ref: ${base}\nRead-only inspection only. Report only evidence-backed findings and optional questions_for_peers.`,
              {
                label: `lane:${lane.id}`,
                phase: "fanout",
                model: lane.model,
                subagent: lane.subagent,
                schema: LaneOutput,
              },
            ).then((res) => res && { lane: lane.id, subagent: lane.subagent, model: lane.model, ...res }),
        ),
      ),
    )

    phase("peer-dialogue")
    const peerDialogues =
      laneResults.length >= 2
        ? collect(
            await parallel(
              laneResults.slice(0, 3).map(
                (selfLane) => () =>
                  agent(
                    `You are specialist '${selfLane.lane}'. Read your peers' findings and questions below and respond concisely (agree, challenge false positives, answer questions, or hand off cross-domain risks).\n\nPeers:\n${JSON.stringify(laneResults.filter((x) => x.lane !== selfLane.lane))}`,
                    {
                      label: `peer:${selfLane.lane}`,
                      phase: "peer-dialogue",
                      model: selfLane.model,
                      subagent: selfLane.subagent,
                      schema: PeerDialogueOutput,
                    },
                  ).then((res) => res && { from: selfLane.lane, messages: res.messages }),
              ),
            ),
          )
        : []
    log(`Exchanged ${peerDialogues.reduce((n, d) => n + d.messages.length, 0)} peer message(s)`)

    phase("verify")
    const verified = await agent(
      `Adversarially verify every specialist finding against the current repository code, peer dialogue, and diff (${base}). Mark holds=false unless directly confirmed by code. Produce executive_summary and prioritized next_actions.\n\nFindings:\n${JSON.stringify(laneResults)}\n\nPeer Dialogue:\n${JSON.stringify(peerDialogues)}`,
      {
        label: "adversarial-verifier",
        phase: "verify",
        model: "opencode-go/deepseek-v4.1-flash",
        subagent: "workflow-orchestrator",
        schema: VerifiedReport,
      },
    )

    phase("synthesize")
    const confirmed = verified?.verdicts.filter((v) => v.holds) ?? []
    log(`${confirmed.length} verified finding(s) confirmed across ${laneResults.length} lane(s)`)
    return {
      base,
      complexity: plan?.complexity ?? "complex",
      lanes: laneResults,
      peer_dialogue: peerDialogues,
      confirmed,
      executive_summary: verified?.executive_summary ?? "",
      next_actions: verified?.next_actions ?? [],
    }
  },
})
