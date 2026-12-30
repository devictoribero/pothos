import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = os.path.join(ROOT, "plugins", "pothos", "skills", "component-design", "scripts", "check_contract.py")


class CheckContractTest(unittest.TestCase):
    def check(self, bullet, *tests):
        with tempfile.TemporaryDirectory() as tmp:
            readme, spec = os.path.join(tmp, "README.md"), os.path.join(tmp, "Menu.test.tsx")
            with open(readme, "w") as fh:
                fh.write(f"## Behavior\n\n- {bullet}\n")
            with open(spec, "w") as fh:
                fh.write("".join(f'it("{t}", () => {{}});\n' for t in tests))
            out = subprocess.run([sys.executable, CHECK, readme, spec], capture_output=True, text=True)
        return out.returncode, out.stdout

    def test_a_test_that_says_the_opposite_does_not_cover_a_line(self):
        for bullet, test in (("Pressing Escape never closes the menu while a save is pending", "closes the menu when pressing Escape"),
                             ("Enter submits the draft", "does not submit the draft on Enter"),
                             ("Enter never submits an empty draft", "submits the draft on Enter")):
            code, out = self.check(bullet, test)
            self.assertEqual(code, 1, out)
            self.assertIn(f"says the opposite (only one of the two is negative): {test}", out)

    def test_two_ways_of_saying_not_agree(self):
        for bullet, test in (("The button never submits a form by accident", "does not submit a form by default"),
                             ("Escape cannot close a pending menu", "doesn't close a pending menu on Escape"),
                             ("The card has no interactive element", "never renders an interactive element in the card")):
            code, out = self.check(bullet, test)
            self.assertEqual(code, 0, out)

    def test_the_right_test_wins_over_a_closer_one_that_says_the_opposite(self):
        code, out = self.check("Enter never submits an empty draft", "Enter submits an empty draft", "keeps an empty draft, never submits it")
        self.assertEqual(code, 0, out)
        self.assertIn("keeps an empty draft", out)


if __name__ == "__main__":
    unittest.main()
