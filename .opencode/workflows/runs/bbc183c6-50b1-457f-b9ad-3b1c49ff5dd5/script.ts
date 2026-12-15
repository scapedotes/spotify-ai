import { defineWorkflow } from "@malhashemi/opencode-dynamic-workflows/workflow"

export default defineWorkflow({
  meta: { name: "delegate-coder-ok", description: "Delegate the exact prompt to coder" },
  async run({ agent }) {
    return await agent("TASK: 1.1\nACCEPTANCE: Reply with exactly OK\nReply with exactly OK", { label: "coder", subagent: "coder" })
  },
})
