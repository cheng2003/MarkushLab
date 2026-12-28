import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("quality_gate", Path(__file__).with_name("check-new.py"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class GateTests(unittest.TestCase):
    def test_new_error_same_count_on_changed_line_is_rejected(self):
        issue = ("ts", "TS7006", "implicit any")
        before = ({"src/a.js": ["old", "keep"]}, {"src/a.js": [(1, 2, issue)]}, {})
        after = ({"src/a.js": ["new", "keep"]}, {"src/a.js": [(1, 2, issue)]}, {})
        self.assertEqual(len(gate.compare(before, after)), 1)

    def test_shifted_existing_issue_is_allowed_but_extra_copy_is_rejected(self):
        issue = ("eslint", "rule", 1, "warning")
        before = ({"src/a.js": ["a", "b"]}, {"src/a.js": [(2, 1, issue)]}, {})
        after = ({"src/a.js": ["new", "a", "b"]}, {"src/a.js": [(3, 1, issue), (3, 1, issue)]}, {})
        self.assertEqual(len(gate.compare(before, after)), 1)

    def test_new_formatting_change_is_rejected(self):
        before = ({"src/a.js": ["a", "b"]}, {}, {"src/a.js": gate.format_diagnostics("a\nb", "a\nb")})
        after = ({"src/a.js": ["a", "  b"]}, {}, {"src/a.js": gate.format_diagnostics("a\n  b", "a\nb")})
        self.assertTrue(gate.compare(before, after))

    def test_existing_formatting_debt_does_not_hide_new_spacing(self):
        old = "const a=1;\nconst b = 2;\n"
        formatted = "const a = 1\nconst b = 2\n"
        changed = "const a=1;\nconst b  = 2;\n"
        before = ({"src/a.js": old.splitlines()}, {}, {"src/a.js": gate.format_diagnostics(old, formatted)})
        after = ({"src/a.js": changed.splitlines()}, {}, {"src/a.js": gate.format_diagnostics(changed, formatted)})
        self.assertTrue(gate.compare(before, after))

    def test_reflow_of_unchanged_jsx_does_not_create_a_new_source_error(self):
        old = "const view = <div>\n  {items.map(x=>x)}\n</div>\n"
        new = "const view = <div>\n  {items.map(x=>x)}\n    <span />\n</div>\n"
        old_formatted = "const view = (\n  <div>\n    {items.map((x) => x)}\n  </div>\n)\n"
        new_formatted = "const view = (\n  <div>\n    {items.map((x) => x)}\n    <span />\n  </div>\n)\n"
        before = ({"src/a.jsx": old.splitlines()}, {}, {"src/a.jsx": gate.format_diagnostics(old, old_formatted)})
        after = ({"src/a.jsx": new.splitlines()}, {}, {"src/a.jsx": gate.format_diagnostics(new, new_formatted)})
        self.assertFalse(gate.compare(before, after))


    def test_changed_line_whitespace_and_removed_final_newline(self):
        def sample(s):
            return ({"src/a.js": s.splitlines(keepends=True)}, {}, {"src/a.js": ([], {})})

        good = "const x = 1\nconst y = 2\n"
        for broken in (good.rstrip(), good.replace("1", "11   ")):
            self.assertTrue(gate.compare(sample(good), sample(broken)))
        self.assertFalse(gate.compare(sample(good), sample(good)))


if __name__ == "__main__":
    unittest.main()
