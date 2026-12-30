"""Reading test names from vitest files, and reading its report."""
import factory_run as f
import product_settings as ps

SUITE = ps.Suite("frontend", ps.Command(("node",), "frontend"), runner="vitest")


def test_titles_are_read_from_the_file(tmp_path):
    (tmp_path / "a.test.tsx").write_text('''
describe("not a test", () => {
  test("AC-1: shows (all) systems", async () => {});
  it('AC-2: it\\'s "quoted"', () => {});
  test.skip(`AC-3: later`, () => {});
  test.each([
    ["low", 1],
    ["high", 2],
  ])("AC-12: %s risk", (risk, n) => {});
  test.each([1, 2] as const)("AC-4: case %i", (n) => {});
});
const latest = contest("no", 1);
''')
    names = f.test_names(tmp_path, ["a.test.tsx"])
    assert names == sorted(f"a.test.tsx: {t}" for t in (
        "AC-1: shows (all) systems", 'AC-2: it\\\'s "quoted"', "AC-3: later", "AC-12: %s risk", "AC-4: case %i"))
    covered = [n for n in ("1", "2", "3", "4", "5", "12") if any(f.covers_criterion(t, n) for t in names)]
    assert covered == ["1", "2", "3", "4", "12"]


def test_python_names_still_count_for_criteria():
    assert f.covers_criterion("test_ac1_denied", "1")
    assert not f.covers_criterion("test_ac12_denied", "1")
    assert f.without_case("test_a[x-1]") == "test_a"
    assert f.without_case("a.test.ts: AC-1: list[0]") == "a.test.ts: AC-1: list[0]"


def test_a_file_that_cannot_load_is_not_a_failed_test():
    xml = """<testsuites>
      <testcase classname="tests/new.test.ts" name="tests/new.test.ts"><failure/></testcase>
      <testcase classname="tests/a.test.ts" name="x &gt; works"/>
      <testcase classname="tests/a.test.ts" name="x &gt; works"><failure/></testcase>
      <testcase classname="tests/a.test.ts" name="later"><skipped/></testcase>
      <testcase classname="other/tests/a.test.ts" name="not asked for"/>
    </testsuites>"""
    outcomes, not_loaded = f.vitest_cases(xml, SUITE, ["frontend/tests/new.test.ts", "frontend/tests/a.test.ts"])
    assert not_loaded == ["frontend/tests/new.test.ts"]
    assert outcomes == {"a.test.ts: x > works": "passed", "a.test.ts: x > works (again)": "failed", "a.test.ts: later": "skipped"}
    assert f.vitest_cases("", SUITE, ["frontend/tests/a.test.ts"]) == ({}, [])


def test_each_runner_gets_its_own_files():
    paths = ["frontend/tests/a.test.tsx", "frontend/tests/helpers.ts", "frontend/tests/b.spec.ts", "backend/tests/test_a.py"]
    assert SUITE.files(paths) == ["frontend/tests/a.test.tsx"]
