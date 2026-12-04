import sys
import tempfile
import unittest
from pathlib import Path
from research_execution import Task, Resources, LocalExecutor
from research_snapshot import snapshot
from research_storage import StorageRegistry


class TaskTests(unittest.TestCase):
    def test_minimal(self):
        t = Task('test', ['python', 'a.py'])
        self.assertEqual(t.command, ('python', 'a.py'))
        self.assertEqual(dict(t.inputs), {})

    def test_invalid_name(self):
        for name in ('../bad', '.', 'a/b', 'CON', 'bad.'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                Task(name, ['python'])

    def test_invalid_command(self):
        for command in ([], [''], [1]):
            with self.subTest(command=command), self.assertRaises(ValueError):
                Task('test', command)
        with self.assertRaises(TypeError):
            Task('test', 'python')

    def test_invalid_paths(self):
        for path in ('../escape', '/tmp/a', 'D:/a', '.', 'a\\b'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                Task('test', ['python'], outputs={'out': path})

    def test_overlapping_outputs(self):
        with self.assertRaises(ValueError):
            Task('test', ['python'], outputs={'a':'out', 'b':'out/other'})

    def test_unknown_placeholder(self):
        with self.assertRaises(ValueError):
            Task('test', ['python', '{inputs.missing}'])

    def test_resolve_preserves_other_braces(self):
        t = Task('test', ['python', '{"x": 1}', '--data={inputs.data}/a.csv', '{outputs.result}'], inputs={'data':'data'}, outputs={'result':'result'})
        self.assertEqual(t.resolve_command(inputs={'data':'D:/a b'}, outputs={'result':'D:/c'}, executables={'python':'D:/python.exe'}), ('D:/python.exe', '{"x": 1}', '--data=D:/a b/a.csv', 'D:/c'))

    def test_resources(self):
        self.assertEqual(Resources(cpus=4, memory='14 gb').memory, '14GB')
        for kwargs in ({'cpus':0}, {'cpus':True}, {'memory':'0GB'}, {'disk':'x'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Resources(**kwargs)

    def test_immutable_copy(self):
        source = ['a.py']; inputs = {'data':'data'}
        task = Task('t', ['python'], sources=source, inputs=inputs)
        source.append('b.py'); inputs['data'] = 'new'
        self.assertEqual(task.sources, ('a.py',))
        self.assertEqual(task.inputs['data'], 'data')


class LocalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.ex = LocalExecutor(project_root=self.root)

    def write(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')
        return p

    def test_real_process(self):
        self.write('src/analysis.py', 'import sys\nfrom pathlib import Path\np=Path(sys.argv[2]); p.mkdir()\n(p / "answer.txt").write_bytes(Path(sys.argv[1]).read_bytes())\nprint("hello")\nprint("warning", file=sys.stderr)\n')
        data = self.write('data space/日本語.txt', 'example')
        t = Task('run1', ['python','src/analysis.py','{inputs.data}','{outputs.result}'], sources=['src'], inputs={'data':data}, outputs={'result':'result'})
        r = self.ex.run(t, resources=Resources(cpus=4))
        self.assertTrue(r.ok)
        self.assertEqual(r.command[0], sys.executable)
        self.assertEqual((r.outputs['result']/'answer.txt').read_text(), 'example')
        self.assertEqual(r.stdout.read_text().strip(), 'hello')
        self.assertEqual(r.stderr.read_text().strip(), 'warning')
        self.assertFalse((self.root/'result').exists())
        self.assertEqual(r.inputs['data'], data)

    def test_copy_snapshot_source_and_input(self):
        self.write('a.py', 'import sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_bytes((Path(sys.argv[1])/"data.txt").read_bytes())')
        self.write('data.txt', 'original')
        code = snapshot(root=self.root, paths=['a.py'], destination=self.root/'snap_code')
        data = snapshot(root=self.root, paths=['data.txt'], destination=self.root/'snap_data')
        self.write('a.py', 'raise RuntimeError()'); self.write('data.txt','changed')
        r = self.ex.run(Task('snap', ['python','a.py','{inputs.data}','{outputs.out}'], sources=[code], inputs={'data':data}, outputs={'out':'out.txt'}))
        self.assertTrue(r.ok)
        self.assertEqual(r.outputs['out'].read_text(), 'original')
        self.assertEqual(r.inputs['data'], data.files_root)

    def test_reference_registry(self):
        self.write('original/data.txt','hello')
        s = snapshot(root=self.root/'original', destination=self.root/'snap', mode='reference')
        self.write('relocated/data.txt','hello')
        registry = StorageRegistry(self.root/'storage.json')
        registry.register(s, host='mac', path=str(self.root/'relocated'))
        ex = LocalExecutor(project_root=self.root, storage=registry, host='mac')
        r = ex.run(Task('ref', ['python','-c','import sys; print(sys.argv[1])','{inputs.data}/data.txt'], inputs={'data':s}))
        self.assertTrue(r.ok)
        self.assertEqual(r.inputs['data'], self.root/'relocated')

    def test_reference_without_registry(self):
        self.write('data/a.txt','hello')
        s = snapshot(root=self.root/'data', destination=self.root/'snap', mode='reference')
        r = self.ex.run(Task('ref', ['python','-c','pass'], inputs={'data':s}))
        self.assertEqual(r.inputs['data'], self.root/'data')

    def test_reference_source_selection(self):
        self.write('source/a.py','print("ok")'); self.write('source/excluded.txt','x')
        s = snapshot(root=self.root/'source', paths=['a.py'], destination=self.root/'snap', mode='reference')
        r = self.ex.run(Task('ref', ['python','a.py'], sources=[s]))
        self.assertTrue(r.ok)
        self.assertFalse((r.cwd/'excluded.txt').exists())

    def test_failure_and_missing_output(self):
        r = self.ex.run(Task('failed', ['python','-c','raise SystemExit(7)'], outputs={'out':'out.txt'}))
        self.assertEqual(r.exit_code,7)
        self.assertFalse(r.ok)
        self.assertEqual(r.missing_outputs, ('out',))
        self.assertTrue(r.stderr.exists())

    def test_success_without_output_is_not_ok(self):
        r = self.ex.run(Task('missing', ['python','-c','pass'], outputs={'out':'missing.txt'}))
        self.assertEqual(r.exit_code,0)
        self.assertFalse(r.ok)

    def test_no_overwrite(self):
        t = Task('one', ['python','-c','pass'])
        self.ex.run(t)
        with self.assertRaises(FileExistsError): self.ex.run(t)

    def test_source_collision(self):
        self.write('dir/a.py','pass')
        with self.assertRaises(ValueError):
            self.ex.run(Task('collision', ['python'], sources=['dir','dir/a.py']))

    def test_output_collision(self):
        self.write('a.py','pass')
        with self.assertRaises(ValueError):
            self.ex.run(Task('collision', ['python'], sources=['a.py'], outputs={'out':'a.py'}))

    def test_source_symlink(self):
        target = self.write('a.py','pass')
        (self.root/'link.py').symlink_to(target)
        with self.assertRaises(ValueError):
            self.ex.run(Task('link', ['python'], sources=['link.py']))

    def test_missing_input(self):
        with self.assertRaises(FileNotFoundError):
            self.ex.run(Task('missing', ['python'], inputs={'data':'not-exist'}))
        self.assertFalse((self.root/'runs/missing').exists())

    def test_custom_executable(self):
        ex = LocalExecutor(project_root=self.root, executables={'custom':sys.executable})
        r = ex.run(Task('custom', ['custom','-c','print(123)']))
        self.assertTrue(r.ok)
        self.assertEqual(r.stdout.read_text().strip(),'123')

    def test_missing_executable_keeps_logs(self):
        with self.assertRaises(FileNotFoundError):
            self.ex.run(Task('launch_error', ['no_such_research_executable_123']))
        self.assertTrue((self.root/'runs/launch_error/stderr.log').exists())

    def test_directory_source_containing_run(self):
        self.write('nested/a.py','pass')
        ex = LocalExecutor(project_root=self.root, run_root='nested/runs')
        with self.assertRaises(ValueError):
            ex.run(Task('recursive', ['python'], sources=['nested']))

if __name__ == '__main__': unittest.main()
