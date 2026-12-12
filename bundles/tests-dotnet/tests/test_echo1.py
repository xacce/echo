"""tests-dotnet's core:import: the first line of tests-dotnet.txt is its target."""
from echo.testkit import TestCase


class Echo1Test(TestCase):
    def test_the_target_comes_over(self):
        p = self.project(units=["tests-dotnet"], local={"requires": {"tests-dotnet": ">=1"}})
        v1 = p.echo1({"tests-dotnet.txt": "\nsrc/App.sln\nignored\n"})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["tests-dotnet"], {"target": "src/App.sln"})
