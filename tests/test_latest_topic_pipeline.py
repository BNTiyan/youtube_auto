import unittest
from latest_topic_pipeline import normalize_topic_package


class LatestTopicNormalizeTests(unittest.TestCase):
    def test_handles_list_search_terms_and_prefixes(self):
        pkg = normalize_topic_package({
            "category": ["ai"],
            "video_topic": "How MCP Works",
            "video_summary": "Model Context Protocol simplifies tool calling.",
            "short_text": "Curiosity hook: Why do AI agents struggle with APIs?",
            "search_terms": ["MCP", "AI agent", "architecture"],
            "topic_tags": "ai, mcp, agents",
            "points": ["First point", "Second point"],
        })
        self.assertEqual(pkg["category"], "ai")
        self.assertEqual(pkg["search_terms"], "MCP, AI agent, architecture")
        self.assertEqual(pkg["short_text"], "Why do AI agents struggle with APIs?")
        self.assertEqual(pkg["topic_tags"], ["ai", "mcp", "agents"])


if __name__ == "__main__":
    unittest.main()
