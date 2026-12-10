"""Test adapter for .NET (NUnit, xUnit, MSTest) through `dotnet test`. See scripts/tests.py for the contract.

list: reads the C# sources (tracked and untracked, not ignored; bin/ obj/ skipped), no build. A test is a method
with [Test], [TestCase], [TestCaseSource], [UnityTest], [Fact], [Theory] or [TestMethod]. Its tags: [Category("x")]
(NUnit), [Trait("Category", "x")] (xUnit), [TestCategory("x")] (MSTest), on the method and on its class.
Id: Namespace.Class.Method, nested classes as Outer+Inner. Group: the fixture class (Namespace.Class, nested as
Outer+Inner), the tests dotnet test prepares together.

run: `dotnet build TARGET`, then `dotnet test TARGET --no-build` filtered to the ids, results read from TRX;
"_groups" adds each group's span: its first test's start to its last test's end within one `dotnet test`
invocation, summed over invocations (not from the first of one to the last of another, which would include the gap
between them). TARGET: the first line of `_echo/tests-dotnet.txt` (a .sln or .csproj path); without it dotnet picks
the one in the repo root. Order: dotnet test runs in the framework's own order, whatever the order of the ids (a
filter cannot order), so a shuffled run (the filler's) is not shuffled here.
"""
import json
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "_echo" / "tests-dotnet.txt"
TEST_ATTRS = {"Test", "TestCase", "TestCaseSource", "UnityTest", "Fact", "Theory", "TestMethod", "DataTestMethod"}
TRX = "{http://microsoft.com/schemas/VisualStudio/TeamTest/2010}"
FILTER_CHUNK = 6000

TOKEN = re.compile(r"""
    (?P<ns>\bnamespace\s+(?P<nsname>[\w.]+)\s*(?P<nsend>;|(?=\{)))
  | (?P<type>\b(?:class|struct|record|interface)\s+(?P<tname>\w+))
  | (?P<attr>\[(?P<abody>(?:[^\[\]"]|"(?:[^"\\]|\\.)*")*)\])
  | (?P<method>\b(?P<mname>\w+)\s*(?:<[^<>()]*>)?\s*\()
  | (?P<open>\{) | (?P<close>\}) | (?P<semi>;)
""", re.X)
ATTR_ITEM = re.compile(r"\s*([\w.]+)\s*(?:\((.*?)\))?\s*(?:,|$)", re.S)
KINDS = ("ns", "type", "attr", "method", "open", "close", "semi")
STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


def strip_comments(text: str) -> str:
    """Drops // and /* */ comments, keeps strings (regular, verbatim @"", char literals)."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        elif text.startswith('@"', i):
            j = i + 2
            while j < n and not (text[j] == '"' and text[j + 1:j + 2] != '"'):
                j += 2 if text[j] == '"' else 1
            out.append(text[i:j + 1]); i = j + 1
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1]); i = j + 1
        else:
            out.append(c); i += 1
    return "".join(out)


def attributes(body: str) -> list[tuple[str, list[str]]]:
    """`Test, Category("fast")` -> [("Test", []), ("Category", ["fast"])]."""
    out = []
    for m in ATTR_ITEM.finditer(body):
        if not m.group(1):
            continue
        name = m.group(1).split(".")[-1]
        name = name[:-len("Attribute")] if name.endswith("Attribute") and name != "Attribute" else name
        out.append((name, STRING.findall(m.group(2) or "")))
    return out


def categories(attrs: list[tuple[str, list[str]]]) -> set[str]:
    out = set()
    for name, args in attrs:
        if name in ("Category", "TestCategory"):
            out.update(args)
        elif name == "Trait" and len(args) == 2 and args[0] == "Category":
            out.add(args[1])
    return out


def parse(text: str) -> list[tuple[str, set[str]]]:
    """[(Namespace.Class.Method, tags)] for the test methods in one C# file. Scopes: (kind, name, tags, depth)."""
    tests, scopes, pending, pending_type = [], [], [], None
    file_ns, depth = "", 0

    def at_member_level() -> bool:
        return not scopes or scopes[-1][3] == depth

    for m in TOKEN.finditer(strip_comments(text)):
        kind = next(k for k in KINDS if m.group(k) is not None)
        if kind == "open":
            depth += 1
            if pending_type:
                scopes.append((*pending_type, depth))
                pending_type = None
            pending = []
        elif kind == "close":
            if scopes and scopes[-1][3] == depth:
                scopes.pop()
            depth -= 1
            pending = []
        elif not at_member_level():
            continue
        elif kind == "semi":
            pending, pending_type = [], None
        elif kind == "ns":
            if m.group("nsend") == ";":
                file_ns = m.group("nsname")
            else:
                pending_type = ("ns", m.group("nsname"), set())
        elif kind == "attr":
            pending += attributes(m.group("abody"))
        elif kind == "type":
            pending_type = ("type", m.group("tname"), categories(pending))
            pending = []
        elif kind == "method" and pending:
            if scopes and scopes[-1][0] == "type" and any(n in TEST_ATTRS for n, _ in pending):
                ns = ".".join([file_ns] * bool(file_ns) + [s[1] for s in scopes if s[0] == "ns"])
                cls = "+".join(s[1] for s in scopes if s[0] == "type")
                tests.append((f"{ns + '.' if ns else ''}{cls}.{m.group('mname')}", categories(pending) | scopes[-1][2]))
            pending = []
    return tests


def cs_files() -> list[str]:
    r = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.cs"],
                       cwd=ROOT, capture_output=True, check=True)
    files = [f for f in r.stdout.decode("utf-8").split("\0") if f]
    return sorted({f for f in files if not {"bin", "obj"} & set(f.split("/")[:-1]) and (ROOT / f).exists()})


def cmd_list() -> int:
    out = []
    for f in cs_files():
        text = (ROOT / f).read_text(encoding="utf-8-sig", errors="replace")
        if "[" not in text:
            continue
        out += [{"id": tid, "file": f, "group": group_of(tid), "tags": sorted(tags)}
                for tid, tags in parse(text)]
    print(json.dumps(out))
    return 0


def target() -> list[str]:
    if CONFIG.exists():
        for line in CONFIG.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.startswith("#"):
                return [line.strip()]
    return []


def filters(ids: list[str]) -> list[str]:
    out, cur = [], ""
    for i in ids:
        term = f"FullyQualifiedName~{i}"
        if cur and len(cur) + len(term) + 1 > FILTER_CHUNK:
            out.append(cur); cur = ""
        cur = f"{cur}|{term}" if cur else term
    return out + [cur] if cur else out


def outcome(o: str) -> str:
    return {"Passed": "passed", "NotExecuted": "skipped", "Inconclusive": "skipped"}.get(o, "failed")


def seconds(d: str) -> float:
    h, m, s = (d or "0:0:0").split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def group_of(tid: str) -> str:
    """The fixture class of a test id: the tests it prepares together are one group."""
    return tid.rsplit(".", 1)[0]


def moment(text: str | None) -> datetime | None:
    """A TRX timestamp ("2024-01-01T10:00:00.1234567+00:00") as a naive datetime; None when absent."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?", text or "")
    if not m:
        return None
    try:
        return datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}.{(m.group(3) or '0')[:6].ljust(6, '0')}")
    except ValueError:
        return None


def read_trx(path: Path, wanted: set[str], into: dict[str, dict], spans: dict[str, list] | None = None) -> None:
    root = ET.parse(path).getroot()
    names = {}
    for ut in root.iter(f"{TRX}UnitTest"):
        tm = ut.find(f"{TRX}TestMethod")
        if tm is not None:
            cls, name = tm.get("className", ""), tm.get("name", "")
            name = name[len(cls) + 1:] if name.startswith(cls + ".") else name
            names[ut.get("id")] = f"{cls}.{name.split('(', 1)[0]}"
    rank = {"skipped": 0, "passed": 1, "failed": 2}
    for r in root.iter(f"{TRX}UnitTestResult"):
        tid = names.get(r.get("testId"))
        if tid not in wanted:
            continue
        res, sec = outcome(r.get("outcome", "")), seconds(r.get("duration"))
        prev = into.get(tid)
        if prev:
            res = max(res, prev["result"], key=rank.get)
            sec += prev["seconds"]
        into[tid] = {"result": res, "seconds": round(sec, 3)}
        if spans is not None:
            began, ended = moment(r.get("startTime")), moment(r.get("endTime"))
            if began and ended:
                low, high = spans.get(group_of(tid), (began, ended))
                spans[group_of(tid)] = [min(low, began), max(high, ended)]


def add_span(totals: dict[str, float], group: str, low: datetime, high: datetime) -> None:
    """One invocation's span of a group, added to the group's total; two invocations are not one span."""
    totals[group] = round(totals.get(group, 0.0) + (high - low).total_seconds(), 3)


def cmd_run(ids_file: str, report: str) -> int:
    ids = [l.strip() for l in Path(ids_file).read_text(encoding="utf-8").splitlines() if l.strip()]
    results: dict[str, dict] = {}
    totals: dict[str, float] = {}
    if subprocess.run(["dotnet", "build", *target()], cwd=ROOT).returncode == 0:
        with tempfile.TemporaryDirectory() as d:
            for i, flt in enumerate(filters(ids)):
                out = Path(d) / str(i)
                subprocess.run(["dotnet", "test", *target(), "--no-build", "--results-directory", str(out),
                                "--logger", "trx", "--filter", flt], cwd=ROOT)
                spans: dict[str, list] = {}
                for trx in sorted(out.rglob("*.trx")):
                    read_trx(trx, set(ids), results, spans)
                for group, (low, high) in spans.items():
                    add_span(totals, group, low, high)
    out = dict(results)
    if totals:
        out["_groups"] = totals
    Path(report).write_text(json.dumps(out), encoding="utf-8")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["list"]:
        return cmd_list()
    if argv[:1] == ["run"] and len(argv) == 3:
        return cmd_run(argv[1], argv[2])
    print("usage: dotnet.py list | run IDS REPORT", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
