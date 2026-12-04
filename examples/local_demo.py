"""Tiny local run; no research data required."""

from pathlib import Path
from tempfile import mkdtemp

from research_execution import LocalExecutor, Task

root = Path(mkdtemp(prefix="research-execution-demo-")).resolve()
(root / "analysis.py").write_text(
    "import sys\nfrom pathlib import Path\n"
    "Path(sys.argv[2]).write_text(Path(sys.argv[1]).read_text().upper())\n"
    'print("analysis complete")\n',
    encoding="utf-8",
)
(root / "input.txt").write_text("hello research\n", encoding="utf-8")
task = Task(
    name="demo",
    command=["python", "analysis.py", "{inputs.data}", "{outputs.result}"],
    sources=["analysis.py"],
    inputs={"data": "input.txt"},
    outputs={"result": "result.txt"},
)

result = LocalExecutor(project_root=root).run(task)
assert result.ok, result.stderr.read_text()
assert result.outputs["result"].read_text() == "HELLO RESEARCH\n"

print("PASS: local execution")
print("Run directory:", result.directory)
print("Output:", result.outputs["result"].read_text().strip())
print("Artifacts retained:", root)
