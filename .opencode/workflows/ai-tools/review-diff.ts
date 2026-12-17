import { defineWorkflow, z } from "@malhashemi/opencode-dynamic-workflows/workflow"

const Findings = z.object({
  findings: z
    .array(
      z.object({
        file: z.string(),
        line: z.number().int().nullable(),
        claim: z.string().describe("A concrete correctness, security, or regression issue with evidence"),
      }),
    )
    .max(8),
})

const Verified = z.object({
  verdicts: z
    .array(
      z.object({
        file: z.string(),
        line: z.number().int().nullable(),
        claim: z.string(),
        holds: z.boolean().describe("True only when the current code confirms the finding"),
        evidence: z.string(),
      }),
    )
    .max(8),
})

export default defineWorkflow({
  meta: {
    name: "review-diff",
    description: "Review changed files with parallel read-only units, then adversarially verify every finding",
    whenToUse: "Before committing or opening a pull request",
    phases: [{ title: "review" }, { title: "verify" }],
    args: z
      .object({
        base: z.string().default("HEAD"),
        focus: z.string().default("correctness, security, and regressions"),
      })
      .default({ base: "HEAD", focus: "correctness, security, and regressions" }),
    permissions: [{ action: "edit", resource: "*", effect: "deny" }],
    concurrency: 3,
  },
  async run({ agent, pipeline, collect, phase, log, $, args }) {
    phase("review")
    const files = (await $`git diff --name-only ${args.base}`).stdout
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean)
    if (files.length === 0) {
      log("No changed files")
      return { files: [], confirmed: [] }
    }

    const results = collect(
      await pipeline(
        files,
        (file) =>
          agent(
            `Read-only review of the changed file ${file} against the current diff. Focus on: ${args.focus}. Report only concrete findings with file, line, and claim. Do not edit anything.`,
            { label: `review:${file}`, phase: "review", subagent: "ai-ops", schema: Findings },
          ),
        (found, file) =>
          found &&
          found.findings.length > 0 &&
          agent(
            `Adversarially verify each finding against the actual code in ${file}. Default to holds=false if the current code does not clearly confirm it. Return one verdict per finding.\n${JSON.stringify(found.findings)}`,
            { label: `verify:${file}`, phase: "verify", subagent: "ai-ops", schema: Verified },
          ).then((v) => ({ file, verdicts: v?.verdicts ?? [] })),
      ),
    )

    const confirmed = results.flatMap((r) => r.verdicts.filter((v) => v.holds))
    log(`${confirmed.length} finding(s) confirmed across ${files.length} file(s)`)
    return { files, confirmed }
  },
})
