from typing import Dict, Any, List


class ValidatedLearning:
    """Represents a validated learning outcome or model."""

    def __init__(self, learning_id: str, model_path: str, metrics: Dict[str, Any]):
        self.learning_id = learning_id
        self.model_path = model_path
        self.metrics = metrics

    def __repr__(self):
        return f"ValidatedLearning(id='{self.learning_id}', model='{self.model_path}')"


class HotAgent:
    """Represents a HOT agent, typically for real-time, high-priority tasks."""

    def __init__(self, agent_id: str, description: str):
        self.agent_id = agent_id
        self.description = description
        self.linked_learnings: List[ValidatedLearning] = []

    def link_learning(self, learning: ValidatedLearning):
        self.linked_learnings.append(learning)

    def __repr__(self):
        return f"HotAgent(id='{self.agent_id}', learnings={len(self.linked_learnings)})"


class ColdAgent:
    """Represents a COLD agent, typically for batch processing, analytical tasks, or long-term learning."""

    def __init__(self, agent_id: str, description: str):
        self.agent_id = agent_id
        self.description = description
        self.linked_learnings: List[ValidatedLearning] = []

    def link_learning(self, learning: ValidatedLearning):
        self.linked_learnings.append(learning)

    def __repr__(self):
        return (
            f"ColdAgent(id='{self.agent_id}', learnings={len(self.linked_learnings)})"
        )


class ChainRegistry:
    """
    A central registry for managing agents and linking validated learnings to them.
    Supports both HOT (real-time) and COLD (batch/analytical) agents.
    """

    def __init__(self):
        self.hot_agents: Dict[str, HotAgent] = {}
        self.cold_agents: Dict[str, ColdAgent] = {}
        self.learnings: Dict[str, ValidatedLearning] = {}

    def register_hot_agent(self, agent_id: str, description: str) -> HotAgent:
        if agent_id in self.hot_agents:
            raise ValueError(f"Hot Agent with ID '{agent_id}' already exists.")
        agent = HotAgent(agent_id, description)
        self.hot_agents[agent_id] = agent
        return agent

    def register_cold_agent(self, agent_id: str, description: str) -> ColdAgent:
        if agent_id in self.cold_agents:
            raise ValueError(f"Cold Agent with ID '{agent_id}' already exists.")
        agent = ColdAgent(agent_id, description)
        self.cold_agents[agent_id] = agent
        return agent

    def add_validated_learning(
        self, learning_id: str, model_path: str, metrics: Dict[str, Any]
    ) -> ValidatedLearning:
        if learning_id in self.learnings:
            raise ValueError(
                f"Validated Learning with ID '{learning_id}' already exists."
            )
        learning = ValidatedLearning(learning_id, model_path, metrics)
        self.learnings[learning_id] = learning
        return learning

    def link_learning_to_agent(self, learning_id: str, agent_id: str, agent_type: str):
        learning = self.learnings.get(learning_id)
        if not learning:
            raise ValueError(f"Learning with ID '{learning_id}' not found.")

        if agent_type.lower() == "hot":
            agent = self.hot_agents.get(agent_id)
            if not agent:
                raise ValueError(f"Hot Agent with ID '{agent_id}' not found.")
            agent.link_learning(learning)
        elif agent_type.lower() == "cold":
            agent = self.cold_agents.get(agent_id)
            if not agent:
                raise ValueError(f"Cold Agent with ID '{agent_id}' not found.")
            agent.link_learning(learning)
        else:
            raise ValueError(
                f"Unknown agent type: '{agent_type}'. Must be 'hot' or 'cold'."
            )

    def get_agent_learnings(
        self, agent_id: str, agent_type: str
    ) -> List[ValidatedLearning]:
        if agent_type.lower() == "hot":
            agent = self.hot_agents.get(agent_id)
            if agent:
                return agent.linked_learnings
        elif agent_type.lower() == "cold":
            agent = self.cold_agents.get(agent_id)
            if agent:
                return agent.linked_learnings
        return []

    def __repr__(self):
        return f"ChainRegistry(hot_agents={len(self.hot_agents)}, cold_agents={len(self.cold_agents)}, learnings={len(self.learnings)})"
