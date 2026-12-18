"""Tests for the tolerant tool-call JSON parsing."""

import unittest

from gemini_web.tools import parse_tool_calls, strip_tool_json

TOOLS = {"read", "write", "edit", "bash"}


class ParseToolCallsTest(unittest.TestCase):
    def test_simple_call(self):
        text = '{"tool_calls":[{"name":"read","arguments":{"path":"/tmp/a.txt"}}]}'
        self.assertEqual(
            parse_tool_calls(text, TOOLS),
            [{"name": "read", "arguments": {"path": "/tmp/a.txt"}}],
        )

    def test_markdown_fence(self):
        text = '```json\n{"tool_calls":[{"name":"read","arguments":{"path":"a"}}]}\n```'
        self.assertEqual(
            parse_tool_calls(text, TOOLS),
            [{"name": "read", "arguments": {"path": "a"}}],
        )

    def test_unescaped_double_quotes(self):
        # The most frequent failure: a literal quote inside a command.
        text = '{"tool_calls":[{"name":"bash","arguments":{"command":"echo "hi" > f"}}]}'
        self.assertEqual(
            parse_tool_calls(text, TOOLS),
            [{"name": "bash", "arguments": {"command": 'echo "hi" > f'}}],
        )

    def test_prose_around_json(self):
        text = 'Sure! Here it is:\n{"tool_calls":[{"name":"read","arguments":{"path":"x"}}]}\nDone.'
        self.assertEqual(
            parse_tool_calls(text, TOOLS),
            [{"name": "read", "arguments": {"path": "x"}}],
        )

    def test_trailing_comma(self):
        text = '{"tool_calls":[{"name":"read","arguments":{"path":"x"},}]}'
        self.assertEqual(
            parse_tool_calls(text, TOOLS),
            [{"name": "read", "arguments": {"path": "x"}}],
        )

    def test_curly_quotes(self):
        text = '{\u201ctool_calls\u201d:[{\u201cname\u201d:\u201cread\u201d,\u201carguments\u201d:{}}]}'
        self.assertEqual(parse_tool_calls(text, TOOLS), [{"name": "read", "arguments": {}}])

    def test_markdown_wrapped_url_is_unwrapped(self):
        text = '{"tool_calls":[{"name":"bash","arguments":{"command":"curl [https://x.dev/a](https://x.dev/a)"}}]}'
        self.assertEqual(
            parse_tool_calls(text, TOOLS),
            [{"name": "bash", "arguments": {"command": "curl https://x.dev/a"}}],
        )

    def test_unknown_tool_is_rejected(self):
        text = '{"tool_calls":[{"name":"rm_rf","arguments":{}}]}'
        self.assertIsNone(parse_tool_calls(text, TOOLS))

    def test_short_form_only_when_whole_answer(self):
        self.assertEqual(
            parse_tool_calls('{"name":"read","arguments":{"path":"x"}}', TOOLS),
            [{"name": "read", "arguments": {"path": "x"}}],
        )
        # A quoted example inside prose must never be executed.
        self.assertIsNone(
            parse_tool_calls('Example: {"name":"read","arguments":{"path":"x"}}', TOOLS)
        )

    def test_nested_function_shape(self):
        text = '{"tool_calls":[{"function":{"name":"read","arguments":{"path":"y"}}}]}'
        self.assertEqual(
            parse_tool_calls(text, TOOLS),
            [{"name": "read", "arguments": {"path": "y"}}],
        )

    def test_plain_text_is_not_a_call(self):
        self.assertIsNone(parse_tool_calls("Here is your answer.", TOOLS))
        self.assertIsNone(parse_tool_calls("", TOOLS))

    def test_strip_tool_json(self):
        text = 'ok {"tool_calls":[{"name":"a","arguments":{}}]} fin'
        self.assertEqual(strip_tool_json(text), "ok  fin")
        self.assertEqual(strip_tool_json("no json here"), "no json here")


if __name__ == "__main__":
    unittest.main()
