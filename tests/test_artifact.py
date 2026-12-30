import datetime
import re
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugins", "pothos", "skills", "explain", "scripts", "artifact.py")


def run(args, cwd):
    return subprocess.run([sys.executable, SCRIPT, *args], cwd=cwd, capture_output=True, text=True)


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        self.home = os.path.join(self.tmp.name, "home")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "git@github.com:acme/shop.git"], check=True)
        os.environ["POTHOS_HOME"] = self.home
        os.environ["POTHOS_NO_OPEN"] = "1"
        self.base = os.path.join(self.home, "artifacts", "github.com", "acme", "shop")

    def tearDown(self):
        os.environ.pop("POTHOS_HOME", None)
        os.environ.pop("POTHOS_NO_OPEN", None)
        self.tmp.cleanup()

    def finish(self, folder):
        path = os.path.join(folder, "index.html")
        with open(path) as fh:
            text = fh.read()
        with open(path, "w") as fh:
            fh.write(re.sub(r"\s*<p class=\"callout\" data-pothos-placeholder>.*?</p>", "", text))

    def new(self, slug="checkout-flow", title="Checkout flow"):
        result = run(["new", "--slug", slug, "--title", title], self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_new_creates_a_private_folder_from_the_template(self):
        folder = self.new()
        self.assertEqual(folder, os.path.join(self.base, f"{datetime.date.today().isoformat()}-checkout-flow"))
        page = open(os.path.join(folder, "index.html")).read()
        self.assertIn("<title>Checkout flow</title>", page)
        self.assertIn('data-theme="light"', page)
        self.assertIn('id="theme-toggle"', page)
        self.assertIn("data-pothos-placeholder", page)
        self.assertTrue(os.path.isdir(os.path.join(folder, "diagrams")))
        self.assertEqual(os.listdir(self.repo), [".git"])

    def commit(self):
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty",
                        "-m", "c"], check=True)
        return subprocess.run(["git", "-C", self.repo, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()

    def test_the_template_speaks_the_page_language_and_has_its_meta_line(self):
        head = self.commit()
        page = open(os.path.join(self.new(), "index.html")).read()
        self.assertIn(f'<div class="meta">shop · {datetime.date.today().isoformat()} · {head}</div>', page)
        self.assertIn(">Dark theme</button>", page)
        self.assertNotIn("Tema", page)
        self.assertNotIn("{{", page)
        folder = run(["new", "--slug", "pagos", "--title", "Pagos", "--lang", "es-ES"], self.repo).stdout.strip()
        self.assertIn("'Tema claro' : 'Tema oscuro'", open(os.path.join(folder, "index.html")).read())

    def test_put_refuses_empty_or_broken_input_and_keeps_the_page(self):
        folder = self.new()
        path = os.path.join(folder, "index.html")
        before = open(path).read()
        for data in (b"", b" \n", b"\xff\xfe page"):
            result = subprocess.run([sys.executable, SCRIPT, "put", folder, "index.html"], cwd=self.repo, input=data, capture_output=True)
            self.assertEqual(result.returncode, 1, data)
            self.assertIn(b"is unchanged", result.stderr)
            self.assertEqual(open(path).read(), before)

    def test_register_follows_the_commit_of_an_updated_page_and_makes_its_diagrams_light(self):
        first = self.commit()
        folder = self.new()
        self.finish(folder)
        with open(os.path.join(folder, "summary.md"), "w") as fh:
            fh.write("# One\n")
        index = lambda: open(os.path.join(self.base, "INDEX.md")).read()
        diagram = os.path.join(folder, "diagrams", "flow.html")
        with open(diagram, "w") as fh:
            fh.write("<html data-theme=\"dark\"><script>theme=window.matchMedia('(prefers-color-scheme: light)').matches?'light':'dark';</script></html>")
        self.assertEqual(run(["register", folder], self.repo).returncode, 0)
        self.assertIn('data-theme="light"', open(diagram).read())
        second = self.commit()
        run(["register", folder], self.repo)
        self.assertIn(f"commit {first}", index())
        with open(os.path.join(folder, "summary.md"), "w") as fh:
            fh.write("# Two\n")
        run(["register", folder], self.repo)
        self.assertIn(f"commit {second}", index())
        self.assertEqual(index().count("checkout-flow/index.html"), 1)

    def test_new_rejects_bad_slugs_and_reuses_existing_folders(self):
        self.assertEqual(run(["new", "--slug", "Bad Slug", "--title", "x"], self.repo).returncode, 64)
        first = self.new()
        again = run(["new", "--slug", "checkout-flow", "--title", "Checkout flow"], self.repo)
        self.assertEqual(again.stdout.strip(), first)
        self.assertIn("update it", again.stderr)

    def test_light_patches_archify_defaults(self):
        path = os.path.join(self.tmp.name, "d.html")
        with open(path, "w") as fh:
            fh.write('<html data-theme="dark"><script>t = window.matchMedia(\'(prefers-color-scheme: light)\').matches ? \'light\' : \'dark\'; f = function (e) { apply(e.matches ? \'light\' : \'dark\'); };</script>')
        self.assertEqual(run(["light", path], self.repo).returncode, 0)
        text = open(path).read()
        self.assertIn('data-theme="light"', text)
        self.assertIn("t = 'light';", text)
        self.assertNotIn("e.matches ? 'light' : 'dark'", text)

    def test_register_writes_one_line_per_artifact_and_list_prints_it(self):
        folder = self.new()
        self.assertEqual(run(["register", folder], self.repo).returncode, 1)
        with open(os.path.join(folder, "summary.md"), "w") as fh:
            fh.write("x\n")
        self.assertEqual(run(["register", folder], self.repo).returncode, 1)  # notice still there
        self.finish(folder)
        with open(os.path.join(folder, "summary.md"), "w") as fh:
            fh.write("# Checkout charges the card after stock is reserved.\n\nMore facts.\n")
        self.assertEqual(run(["register", folder], self.repo).returncode, 0)
        self.assertEqual(run(["register", folder], self.repo).returncode, 0)
        index = open(os.path.join(self.base, "INDEX.md")).read()
        self.assertEqual(index.count("Checkout flow"), 1)
        self.assertIn("Checkout charges the card after stock is reserved.", index)
        self.assertIn("Checkout flow", run(["list"], self.repo).stdout)

    def test_register_removes_archify_receipts_but_keeps_diagrams(self):
        folder = self.new()
        self.finish(folder)
        with open(os.path.join(folder, "summary.md"), "w") as fh:
            fh.write("# Answer.\n")
        diagrams = os.path.join(folder, "diagrams")
        os.makedirs(os.path.join(diagrams, ".old-receipts"))
        os.makedirs(os.path.join(diagrams, "review-2"))
        for name in ("flow.json", "flow.html", "flow.finalize.json", "flow.finalize-summary.json", "flow.browser-check.json",
                     "flow.delivery.json", "flow.delivery-pending.json", "review-2/flow.html", "review-2/flow.finalize.json", ".old-receipts/old.json"):
            with open(os.path.join(diagrams, name), "w") as fh:
                fh.write("{}")
        result = run(["register", folder], self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("removed 7 archify receipt file(s)", result.stdout)
        left = sorted(os.path.relpath(os.path.join(r, f), diagrams) for r, _, fs in os.walk(diagrams) for f in fs)
        self.assertEqual(left, ["flow.html", "flow.json", "review-2/flow.html"])
        self.assertNotIn("removed", run(["register", folder], self.repo).stdout)

    def test_put_writes_inside_the_folder_only(self):
        folder = self.new()
        ok = subprocess.run([sys.executable, SCRIPT, "put", folder, "summary.md"], input="# Hi\n", capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(open(os.path.join(folder, "summary.md")).read(), "# Hi\n")
        escape = subprocess.run([sys.executable, SCRIPT, "put", folder, "../../evil.md"], input="x", capture_output=True, text=True)
        self.assertEqual(escape.returncode, 1)
        outside = subprocess.run([sys.executable, SCRIPT, "put", self.repo, "x.md"], input="x", capture_output=True, text=True)
        self.assertEqual(outside.returncode, 1)
        self.assertEqual(os.listdir(self.repo), [".git"])

    @unittest.skipUnless(shutil.which("node"), "the vendored archify renders with node")
    def test_light_works_on_real_archify_output(self):
        archify = os.path.join(ROOT, "plugins", "pothos", "skills", "archify")
        example = os.path.join(archify, "examples", "agent-tool-call.workflow.json")
        page = os.path.join(self.tmp.name, "real.html")
        rendered = subprocess.run(["node", os.path.join(archify, "bin", "archify.mjs"), "render", "workflow", example, page],
                                  cwd=self.tmp.name, capture_output=True, text=True)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        asks_the_system = re.compile(r"\(prefers-color-scheme: light\)'\)\.matches|e\.matches\s*\?")
        self.assertRegex(open(page).read(), asks_the_system)
        self.assertEqual(run(["light", page], self.repo).returncode, 0)
        self.assertNotRegex(open(page).read(), asks_the_system)
        again = run(["light", page], self.repo)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already light", again.stdout)

    def test_light_patches_the_compact_lines_of_archify_3_5(self):
        path = os.path.join(self.tmp.name, "compact.html")
        with open(path, "w") as fh:
            fh.write("<html data-theme=\"dark\"><script>theme=window.matchMedia('(prefers-color-scheme: light)').matches?'light':'dark';"
                     "var onChange=function(e){ if(saved)return; apply(e.matches?'light':'dark'); };</script></html>")
        self.assertEqual(run(["light", path], self.repo).returncode, 0)
        self.assertEqual(open(path).read(), "<html data-theme=\"light\"><script>theme='light';var onChange=function(e){ if(saved)return; return; };</script></html>")

    def test_light_refuses_a_page_that_would_still_follow_the_system(self):
        path = os.path.join(self.tmp.name, "future.html")
        page = "<html data-theme=\"dark\"><script>theme=window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'</script></html>"
        with open(path, "w") as fh:
            fh.write(page)
        result = run(["light", path], self.repo)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not an archify page this script knows how to patch", result.stderr)
        self.assertEqual(open(path).read(), page)

    def test_light_refuses_unknown_pages(self):
        plain = os.path.join(self.tmp.name, "plain.html")
        with open(plain, "w") as fh:
            fh.write("<html>x</html>")
        self.assertEqual(run(["light", plain], self.repo).returncode, 1)

    def test_index_is_sorted_newest_first(self):
        base = self.base
        for folder, title in [("2026-01-01-zebra", "Zebra old"), ("2026-10-08-alpha", "Alpha new")]:
            path = os.path.join(base, folder)
            os.makedirs(path)
            with open(os.path.join(path, "meta.json"), "w") as fh:
                fh.write('{"title": "%s", "created": "%s"}' % (title, folder[:10]))
            with open(os.path.join(path, "summary.md"), "w") as fh:
                fh.write("x\n")
            with open(os.path.join(path, "index.html"), "w") as fh:
                fh.write("<html><body>page</body></html>")
            run(["register", path], self.repo)
        index = open(os.path.join(base, "INDEX.md")).read()
        self.assertLess(index.index("Alpha new"), index.index("Zebra old"))
        later = os.path.join(base, "2026-10-08-aaa-later")
        os.makedirs(later)
        with open(os.path.join(later, "meta.json"), "w") as fh:
            fh.write('{"title": "Same day, later", "created": "2026-10-08"}')
        with open(os.path.join(later, "summary.md"), "w") as fh:
            fh.write("x\n")
        with open(os.path.join(later, "index.html"), "w") as fh:
            fh.write("<html><body>page</body></html>")
        run(["register", later], self.repo)
        index = open(os.path.join(base, "INDEX.md")).read()
        self.assertLess(index.index("Same day, later"), index.index("Alpha new"))

    def test_put_refuses_folders_that_are_not_artifacts(self):
        folder = self.new()
        parent = os.path.dirname(folder)
        result = subprocess.run([sys.executable, SCRIPT, "put", parent, "INDEX.md"], input="pwned", capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)

    def test_usage_errors_exit_64_and_lang_is_set(self):
        self.assertEqual(run(["new", "--slug"], self.repo).returncode, 64)
        folder = run(["new", "--slug", "en-page", "--title", "T", "--lang", "en"], self.repo).stdout.strip()
        self.assertIn('<html lang="en"', open(os.path.join(folder, "index.html")).read())

    def test_sidebar_lists_every_page_with_nesting(self):
        parent = self.new("pothos-overview", "pothos overview")
        child = run(["new", "--slug", "work-model", "--title", "Work model", "--parent", os.path.basename(parent)], self.repo).stdout.strip()
        for folder in (parent, child):
            self.finish(folder)
            with open(os.path.join(folder, "summary.md"), "w") as fh:
                fh.write("x\n")
            self.assertEqual(run(["register", folder], self.repo).returncode, 0)
        nav = open(os.path.join(self.base, "nav.js")).read()
        data = json.loads(nav.split("window.POTHOS_NAV = ", 1)[1].split(";\n", 1)[0])
        by_folder = {p["folder"]: p for p in data}
        self.assertIsNone(by_folder[os.path.basename(parent)]["parent"])
        self.assertEqual(by_folder[os.path.basename(child)]["parent"], os.path.basename(parent))
        self.assertIn("df-nav", nav)
        page = open(os.path.join(parent, "index.html")).read()
        self.assertEqual(page.count('<script src="../nav.js"></script>'), 1)
        latest = os.path.join(self.base, "latest")
        self.assertEqual(os.readlink(latest), os.path.basename(child))
        self.assertNotIn("latest", [p["folder"] for p in data])

    def test_old_pages_get_the_sidebar_and_parents_cannot_loop(self):
        a = self.new("a-topic", "A")
        b = run(["new", "--slug", "b-topic", "--title", "B", "--parent", os.path.basename(a)], self.repo).stdout.strip()
        old = os.path.join(a, "index.html")
        with open(old, "w") as fh:
            fh.write("<html><body>old page</body></html>")
        self.assertEqual(run(["nav"], self.repo).returncode, 0)
        self.assertIn('<script src="../nav.js"></script>', open(old).read())
        self.assertEqual(run(["parent", a, b], self.repo).returncode, 1)
        self.assertEqual(run(["parent", b, "none"], self.repo).returncode, 0)
        self.assertEqual(run(["new", "--slug", "c", "--title", "C", "--parent", "missing"], self.repo).returncode, 64)

    def test_writing_commands_refuse_folders_outside_the_artifacts_home(self):
        page = os.path.join(self.repo, "docs", "page")
        os.makedirs(page)
        for name in ("index.html", "summary.md"):
            with open(os.path.join(page, name), "w") as fh:
                fh.write("x\n")
        with open(os.path.join(page, "meta.json"), "w") as fh:
            json.dump({"title": "One", "created": "2026-01-01"}, fh)
        self.assertEqual(run(["register", page], self.repo).returncode, 1)
        self.assertEqual(run(["parent", page, "none"], self.repo).returncode, 1)
        self.assertEqual(sorted(os.listdir(os.path.join(self.repo, "docs"))), ["page"])
        self.assertEqual(sorted(os.listdir(page)), ["index.html", "meta.json", "summary.md"])

    def test_register_through_the_latest_link_names_the_real_folder(self):
        folder = self.new()
        self.finish(folder)
        with open(os.path.join(folder, "summary.md"), "w") as fh:
            fh.write("One\n")
        self.assertEqual(run(["register", folder], self.repo).returncode, 0)
        self.assertEqual(run(["register", os.path.join(self.base, "latest")], self.repo).returncode, 0)
        self.assertEqual(os.readlink(os.path.join(self.base, "latest")), os.path.basename(folder))
        with open(os.path.join(self.base, "INDEX.md")) as fh:
            self.assertEqual(fh.read().count("- ["), 1)

    def test_new_accepts_the_parent_as_a_path(self):
        parent = self.new("parent", "Parent")
        result = run(["new", "--slug", "child", "--title", "Child", "--parent", parent], self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(result.stdout.strip(), "meta.json")) as fh:
            self.assertEqual(json.load(fh)["parent"], os.path.basename(parent))

    def test_light_twice_leaves_the_dark_theme_css_alone(self):
        path = os.path.join(self.tmp.name, "d.html")
        with open(path, "w") as fh:
            fh.write('<html data-theme="dark"><style>[data-theme="dark"] { color: white }</style>'
                     "<script>" + "window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'" + "</script></html>")
        self.assertEqual(run(["light", path], self.repo).returncode, 0)
        self.assertEqual(run(["light", path], self.repo).returncode, 0)
        with open(path) as fh:
            text = fh.read()
        self.assertIn('<html data-theme="light">', text)
        self.assertIn('[data-theme="dark"] { color: white }', text)

    def test_nav_on_a_repository_without_pages_creates_the_folder(self):
        result = run(["nav"], self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.base, "nav.js")))

    def test_open_respects_no_open(self):
        folder = self.new()
        result = run(["open", os.path.join(folder, "index.html")], self.repo)
        self.assertIn("not opened", result.stdout)

    def test_outside_a_repository_uses_the_general_folder(self):
        outside = os.path.join(self.tmp.name, "loose")
        os.makedirs(outside)
        result = run(["new", "--slug", "idea", "--title", "Idea"], outside)
        self.assertIn(os.path.join("artifacts", "general"), result.stdout)


if __name__ == "__main__":
    unittest.main()
