"""Tests for prompt building, compaction and derailment detection."""

import unittest

from gemini_web.prompts import (
    FALLBACK_MESSAGE,
    KEEP_MESSAGES,
    MAX_PROMPT_CHARS,
    build_continuation_prompt,
    build_router_prompt,
    build_tool_prompt,
    final_content,
    message_key,
    messages_to_prompt,
    new_messages,
    should_retry,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "write",
            "description": "Write a file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        },
    }
]
NAMES = {"write"}


class MessagesToPromptTest(unittest.TestCase):
    def test_tool_protocol_goes_last(self):
        prompt = messages_to_prompt(
            [{"role": "user", "content": "hello"}], tools=TOOLS
        )
        self.assertIn("hello", prompt)
        self.assertGreater(prompt.index("Output rules"), prompt.index("hello"))

    def test_system_prompt_is_kept(self):
        prompt = messages_to_prompt(
            [
                {"role": "system", "content": "be terse"},
                {"role": "user", "content": "hi"},
            ]
        )
        self.assertIn("be terse", prompt)

    def test_old_messages_are_dropped(self):
        messages = [{"role": "user", "content": f"m{i}"} for i in range(KEEP_MESSAGES + 5)]
        prompt = messages_to_prompt(messages)
        self.assertIn("earlier message(s) omitted", prompt)
        self.assertNotIn("m0", prompt)
        self.assertIn(f"m{KEEP_MESSAGES + 4}", prompt)

    def test_prompt_is_bounded(self):
        messages = [{"role": "user", "content": "x" * 20_000} for _ in range(20)]
        prompt = messages_to_prompt(messages, tools=TOOLS)
        self.assertLessEqual(len(prompt), MAX_PROMPT_CHARS + 2)
        # The protocol must survive the truncation.
        self.assertIn("Output rules", prompt)

    def test_tool_results_are_truncated(self):
        prompt = messages_to_prompt(
            [
                {"role": "user", "content": "go"},
                {"role": "tool", "content": "y" * 10_000, "name": "write"},
            ]
        )
        self.assertLess(len(prompt), 5_000)


class ContinuationPromptTest(unittest.TestCase):
    def test_actions_are_listed_and_system_prompt_dropped(self):
        messages = [
            {"role": "system", "content": "HUGE SYSTEM PROMPT"},
            {"role": "user", "content": "create a file"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "1",
                        "function": {
                            "name": "write",
                            "arguments": '{"path":"a.txt","content":"' + "z" * 5000 + '"}',
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "1", "name": "write", "content": "Created"},
        ]
        prompt = build_continuation_prompt(TOOLS, None, messages)
        self.assertNotIn("HUGE SYSTEM PROMPT", prompt)
        self.assertIn("write(", prompt)
        # Large content is summarized by size, so the model does not rewrite it.
        self.assertIn("chars>", prompt)
        self.assertIn("Created", prompt)


class ShouldRetryTest(unittest.TestCase):
    def test_normal_answer_does_not_retry(self):
        self.assertFalse(should_retry("The file is at /tmp/a.txt.", "read it", NAMES))

    def test_refusal_triggers_retry(self):
        self.assertTrue(
            should_retry("I don't have access to a terminal.", "write a file", NAMES)
        )
        self.assertTrue(
            should_retry("Je n'ai pas accès à un outil.", "écris un fichier", NAMES)
        )

    def test_unreadable_json_triggers_retry(self):
        self.assertTrue(should_retry('{"tool_calls": broken', "write", NAMES))

    def test_pasted_code_with_write_tool_triggers_retry(self):
        code = "```python\n" + "\n".join(f"line{i}" for i in range(20)) + "\n```"
        self.assertTrue(should_retry("Here you go:\n" + code, "create the file", NAMES))
        # Without a write tool, pasted code is a legitimate answer.
        self.assertFalse(should_retry("Here you go:\n" + code, "create the file", {"read"}))

    def test_empty_answer_triggers_retry(self):
        self.assertTrue(should_retry("   ", "hi", NAMES))


class MiscTest(unittest.TestCase):
    def test_final_content_never_leaks_protocol(self):
        text = '{"tool_calls":[{"name":"write","arguments":{}}]}'
        self.assertEqual(final_content(text), FALLBACK_MESSAGE)

    def test_final_content_removes_gemini_artifacts(self):
        text = "Look https://googleusercontent.com/card/1 here"
        self.assertEqual(final_content(text), "Look here")

    def test_message_key_is_stable(self):
        message = {"role": "user", "content": "hello"}
        self.assertEqual(message_key(message), message_key(dict(message)))
        self.assertNotEqual(
            message_key(message), message_key({"role": "user", "content": "other"})
        )

    def test_new_messages_skips_system(self):
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "a"},
            {"role": "user", "content": "b"},
        ]
        self.assertEqual(
            new_messages(messages, 1), [{"role": "user", "content": "b"}]
        )

    def test_tool_prompt_mentions_schema(self):
        prompt = build_tool_prompt(TOOLS)
        self.assertIn("write", prompt)
        self.assertIn("parameters", prompt)
        self.assertIn("tool_calls", prompt)

    def test_router_prompt_contains_latest_result(self):
        messages = [
            {"role": "user", "content": "do it"},
            {"role": "tool", "name": "write", "content": "Created"},
        ]
        prompt = build_router_prompt(TOOLS, None, messages)
        self.assertIn("do it", prompt)
        self.assertIn("Created", prompt)


if __name__ == "__main__":
    unittest.main()
