import importlib.util
import tempfile
import unittest
from pathlib import Path


SOURCE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "dotnet_adapter", SOURCE / "bundles/tests-dotnet/files/scripts/test-adapters/dotnet.py")
dotnet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dotnet)

NUNIT = """using NUnit.Framework;
namespace Calc.Tests
{
    [Category("cpu-high")]
    public class CalcTests
    {
        [Test, Category("fast")]
        public void Adds() => Assert.AreEqual(2, new[] { 1, 1 }[0] + 1);

        [TestCase(1, 2)]
        [TestCase("a]b", 4)]
        [NUnit.Framework.CategoryAttribute("slow")]
        public void Pairs(object a, int b) { if (a != null) { } }

        // [Test] public void Commented() { }
        /* [Test] */ public void Helper() { var url = "http://x//y"; }

        public class Inner
        {
            [Test, Category("fast")]
            public async Task<int> Nested<T>() { return 1; }
        }
    }
}
"""
XUNIT = """namespace Calc.More;
public class XTests
{
    [Fact, Trait("Category", "fast")] public void A() { }
    [Theory]
    [InlineData(1)]
    [Trait("Category", "slow"), Trait("Category", "exclusive"), Trait("Owner", "me")]
    public void B(int x) { }
}
"""
TRX = """<?xml version="1.0" encoding="utf-8"?>
<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">
  <Results>
    <UnitTestResult testId="a" outcome="Passed" duration="00:00:00.5000000" startTime="2024-01-01T10:00:00.0000000+00:00" endTime="2024-01-01T10:00:00.5000000+00:00" />
    <UnitTestResult testId="b" outcome="Passed" duration="00:00:01.0000000" startTime="2024-01-01T10:00:01.0000000+00:00" endTime="2024-01-01T10:00:02.0000000+00:00" />
    <UnitTestResult testId="c" outcome="Failed" duration="00:00:00.2500000" />
    <UnitTestResult testId="d" outcome="NotExecuted" />
    <UnitTestResult testId="e" outcome="Passed" />
  </Results>
  <TestDefinitions>
    <UnitTest id="a"><TestMethod className="N.C" name="Adds" /></UnitTest>
    <UnitTest id="b"><TestMethod className="N.C" name="Pairs(1,2)" /></UnitTest>
    <UnitTest id="c"><TestMethod className="N.C" name="Pairs(3,4)" /></UnitTest>
    <UnitTest id="d"><TestMethod className="N.C+Inner" name="N.C+Inner.Skipped" /></UnitTest>
    <UnitTest id="e"><TestMethod className="N.C" name="NotAsked" /></UnitTest>
  </TestDefinitions>
</TestRun>
"""


class DotnetAdapterTests(unittest.TestCase):
    def test_nunit_sources(self):
        self.assertEqual(dotnet.parse(NUNIT), [
            ("Calc.Tests.CalcTests.Adds", {"fast", "cpu-high"}),
            ("Calc.Tests.CalcTests.Pairs", {"slow", "cpu-high"}),
            ("Calc.Tests.CalcTests+Inner.Nested", {"fast"}),
        ])

    def test_xunit_file_scoped_namespace(self):
        self.assertEqual(dotnet.parse(XUNIT), [
            ("Calc.More.XTests.A", {"fast"}),
            ("Calc.More.XTests.B", {"slow", "exclusive"}),
        ])

    def test_trx_results_merge_cases(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.trx"
            p.write_text(TRX, encoding="utf-8")
            got = {}
            dotnet.read_trx(p, {"N.C.Adds", "N.C.Pairs", "N.C+Inner.Skipped"}, got)
        self.assertEqual(got, {
            "N.C.Adds": {"result": "passed", "seconds": 0.5},
            "N.C.Pairs": {"result": "failed", "seconds": 1.25},
            "N.C+Inner.Skipped": {"result": "skipped", "seconds": 0},
        })

    def test_trx_group_spans(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.trx"
            p.write_text(TRX, encoding="utf-8")
            spans = {}
            dotnet.read_trx(p, {"N.C.Adds", "N.C.Pairs", "N.C+Inner.Skipped"}, {}, spans)
        # N.C: from the first test's start (10:00:00) to the last one's end (10:00:02)
        self.assertEqual(spans, {"N.C": [dotnet.moment("2024-01-01T10:00:00.0000000+00:00"),
                                         dotnet.moment("2024-01-01T10:00:02.0000000+00:00")]})

    def test_group_is_the_fixture_class(self):
        self.assertEqual([dotnet.group_of(i) for i, _ in dotnet.parse(NUNIT)],
                         ["Calc.Tests.CalcTests", "Calc.Tests.CalcTests", "Calc.Tests.CalcTests+Inner"])
        self.assertEqual(dotnet.moment("2024-01-01T10:00:02.1234567+00:00"),
                         dotnet.moment("2024-01-01T10:00:02.123456"))
        self.assertIsNone(dotnet.moment(""))

    def test_spans_of_two_invocations_are_summed_not_merged(self):
        totals = {}
        dotnet.add_span(totals, "N.C", dotnet.moment("2024-01-01T10:00:00"), dotnet.moment("2024-01-01T10:00:01"))
        # the next `dotnet test` invocation runs the same fixture again after a long gap: only its own span counts
        dotnet.add_span(totals, "N.C", dotnet.moment("2024-01-01T10:00:30"), dotnet.moment("2024-01-01T10:00:32"))
        self.assertEqual(totals, {"N.C": 3.0})  # 1s + 2s, not 32s from the first start to the last end

    def test_filters_are_chunked(self):
        ids = [f"N.C.Test{i:04}" for i in range(600)]
        chunks = dotnet.filters(ids)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= dotnet.FILTER_CHUNK for c in chunks))
        self.assertEqual(sum(c.count("FullyQualifiedName~") for c in chunks), 600)


if __name__ == "__main__":
    unittest.main()
