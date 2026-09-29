import json
from typing import List, Dict, Any


def normalize_hot_cache_entries(
    hot_cache_entries: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Normalizes a list of hot-cache entries into a consistent format.
    Each entry is expected to have 'content' and 'metadata' fields.
    If 'content' is missing, the entire entry is used as content.
    If 'metadata' is missing, an empty dict is used.
    """
    normalized_entries = []
    for entry in hot_cache_entries:
        content = entry.get("content", entry)
        metadata = entry.get("metadata", {})
        normalized_entries.append({"content": content, "metadata": metadata})
    return normalized_entries


def write_knowledge_jsonl(
    normalized_entries: List[Dict[str, Any]], output_path: str = "knowledge.jsonl"
):
    """
    Writes normalized knowledge entries to a JSONL file.
    Each line in the file is a JSON object.
    """
    with open(output_path, "w") as f:
        for entry in normalized_entries:
            f.write(json.dumps(entry) + "\n")


def generate_agent_spec_update(knowledge_file_path: str = "knowledge.jsonl") -> str:
    """
    Generates a string representing an update to an agent's specification,
    indicating how it should utilize the knowledge.jsonl file.
    This is a placeholder and should be adapted to the actual agent spec format.
    """
    return f"""
# Agent Specification Update
The agent should be aware of and utilize the knowledge stored in '{knowledge_file_path}'.
When responding to queries, consider information from this knowledge base.
Implement a retrieval mechanism to query '{knowledge_file_path}' for relevant context.
"""


if __name__ == "__main__":
    # Example usage:
    sample_hot_cache_entries = [
        {"item_id": "123", "name": "Song A", "artist": "Artist X", "genre": "Pop"},
        {"content": "User frequently listens to rock music.", "user_id": "user456"},
        {
            "product_id": "789",
            "category": "Electronics",
            "metadata": {"source": "website_click"},
        },
        {
            "content": "New album release by Artist Y, very popular.",
            "metadata": {"release_date": "2023-10-26"},
        },
    ]

    print("Normalizing hot-cache entries...")
    normalized = normalize_hot_cache_entries(sample_hot_cache_entries)
    print(f"Normalized entries: {json.dumps(normalized, indent=2)}")

    output_file = "knowledge.jsonl"
    print(f"Writing normalized entries to {output_file}...")
    write_knowledge_jsonl(normalized, output_file)
    print(f"Content of {output_file}:")
    with open(output_file, "r") as f:
        print(f.read())

    print("\nGenerating agent spec update...")
    agent_spec = generate_agent_spec_update(output_file)
    print(agent_spec)
