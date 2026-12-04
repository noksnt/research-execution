import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_execution import CondorExecutor, CondorError, Task, Resources
from research_execution.condor import _job_id, _submit_text, _remote
from research_snapshot import snapshot
from research_storage import StorageRegistry


class CondorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / 'project'; self.project.mkdir()
        self.remote = self.root / 'remote'; self.remote.mkdir()
        self.storage = StorageRegistry(self.root / 'storage.json')
        self.ex = CondorExecutor(project_root=self.project, host='lab-analysis-pc',
            work_root='D:/senta/work', storage=self.storage,
            executables={'python':'D:/runtime/python.exe'}, environment={'R_LIBS_USER':'D:/libs'})
        (self.project/'analysis.py').write_text('print("hello")')
        (self.project/'data.txt').write_text('hello')
        self.queue = [{'ClusterId':42,'ProcId':0,'JobStatus':1}]
        self.history = []
        self.calls = []
        for name, fn in [('upload',self.upload),('download',self.download),('_remote',self.ssh)]:
            p = patch('research_execution.condor.'+name, side_effect=fn)
            p.start(); self.addCleanup(p.stop)
    def path(self, p):
        return self.remote / p.removeprefix('D:/senta/work/')
    def upload(self, *, source, host, destination):
        self.calls.append('upload'); shutil.copytree(source, self.path(destination))
    def download(self, *, source, host, destination):
        self.calls.append('download'); p=self.path(source)
        if p.is_dir(): shutil.copytree(p,destination)
        else: shutil.copy2(p,destination)
    def ssh(self, host, action, **data):
        self.calls.append(action)
        if action=='submit':
            (self.path(data['path'])/'submit.receipt').write_text('42.0 - 42.0')
            return '42.0 - 42.0'
        if action=='receipt': return (self.path(data['path'])/'submit.receipt').read_text()
        if action=='queue': return json.dumps(self.queue)
        if action=='history': return json.dumps(self.history)
        if action=='artifacts': return json.dumps([n for n in ('collected','stdout.log','stderr.log','condor.log') if (self.path(data['path'])/n).exists()])
        raise AssertionError(action)
    def task(self, name='job', **kwargs):
        fields=dict(command=['python','analysis.py','{inputs.data}','{outputs.result}'], sources=['analysis.py'], inputs={'data':'data.txt'}, outputs={'result':'result/out.txt'})
        fields.update(kwargs)
        return Task(name, **fields)
    def completed(self, job, code=0, output=True):
        self.queue=[]; self.history=[{'ClusterId':42,'ProcId':0,'JobStatus':4,'ExitCode':code,'ExitBySignal':False}]
        p=self.path(job.remote_directory)/'collected'; (p/'work/result').mkdir(parents=True)
        (p/'stdout.log').write_text('done'); (p/'stderr.log').write_text('')
        if output: (p/'work/result/out.txt').write_text('HELLO')
        (self.path(job.remote_directory)/'condor.log').write_text('event')
    def test_submit_layout_and_resources(self):
        j=self.ex.submit(self.task(),resources=Resources(cpus=4,memory='14GB',disk='2GB'))
        self.assertEqual(j.job_id,'42.0'); p=self.path(j.remote_directory)
        self.assertTrue((p/'work/analysis.py').exists()); self.assertEqual((p/'inputs/data/data.txt').read_text(),'hello')
        cfg=json.loads((p/'execution.json').read_text()); self.assertEqual(cfg['executable'],'D:/runtime/python.exe')
        self.assertEqual(cfg['arguments'],'analysis.py ../inputs/data/data.txt result/out.txt'); self.assertEqual(cfg['environment']['R_LIBS_USER'],'D:/libs')
        sub=(p/'job.sub').read_text(); self.assertIn('request_memory = 14336',sub); self.assertIn('request_disk = 2097152',sub); self.assertIn('request_cpus = 4',sub)
        self.assertEqual(self.ex.load_job('job'),j)
    def test_reference_not_uploaded(self):
        data=snapshot(root=self.project,paths=['data.txt'],destination=self.root/'snap',mode='reference')
        self.storage.register(data,host='lab-analysis-pc',path='D:/data big/eeg')
        j=self.ex.submit(self.task(inputs={'data':data})); p=self.path(j.remote_directory)
        self.assertEqual(list((p/'inputs').iterdir()),[])
        self.assertIn('"D:/data big/eeg"',json.loads((p/'execution.json').read_text())['arguments'])
    def test_reference_missing_registration(self):
        data=snapshot(root=self.project,paths=['data.txt'],destination=self.root/'snap',mode='reference')
        with self.assertRaises(KeyError): self.ex.submit(self.task(inputs={'data':data}))
        self.assertEqual(self.calls,[])
    def test_copy_snapshot(self):
        data=snapshot(root=self.project,paths=['data.txt'],destination=self.root/'snap',mode='copy')
        j=self.ex.submit(self.task(inputs={'data':data})); self.assertTrue((self.path(j.remote_directory)/'inputs/data/data.txt').exists())
    def test_no_overwrite(self):
        self.ex.submit(self.task())
        with self.assertRaises(FileExistsError): self.ex.submit(self.task())
    def test_status_and_collect(self):
        j=self.ex.submit(self.task()); self.assertEqual(self.ex.status(j).state,'idle')
        self.queue[0].update(JobStatus=5,HoldReason='test hold'); self.assertEqual(self.ex.status(j).reason,'test hold')
        with self.assertRaises(CondorError): self.ex.collect(j)
        self.completed(j); r=self.ex.collect(j)
        self.assertTrue(r.ok); self.assertEqual(r.outputs['result'].read_text(),'HELLO'); self.assertEqual(r.stdout.read_text(),'done')
        calls=len(self.calls); self.assertEqual(self.ex.collect(j),r); self.assertEqual(len(self.calls),calls)
    def test_failed_and_missing(self):
        j=self.ex.submit(self.task()); self.completed(j,code=7,output=False); r=self.ex.collect(j)
        self.assertFalse(r.ok); self.assertEqual(r.exit_code,7); self.assertEqual(r.missing_outputs,('result',))
    def test_success_missing_output(self):
        j=self.ex.submit(self.task()); self.completed(j,output=False); self.assertFalse(self.ex.collect(j).ok)
    def test_unknown_not_success(self):
        j=self.ex.submit(self.task()); self.queue=[]; self.assertEqual(self.ex.status(j).state,'unknown')
        with self.assertRaises(CondorError): self.ex.collect(j)
    def test_receipt_recovery(self):
        j=self.ex.submit(self.task()); p=j.directory/'job.json'; d=json.loads(p.read_text()); d['job_id']=None; p.write_text(json.dumps(d))
        self.assertEqual(self.ex.load_job('job'),j)
    def test_collect_failure_retry(self):
        j=self.ex.submit(self.task()); self.completed(j)
        with patch('research_execution.condor.download',side_effect=RuntimeError('network')):
            with self.assertRaises(RuntimeError): self.ex.collect(j)
        self.assertFalse((j.directory/'collection').exists()); self.assertTrue(self.ex.collect(j).ok)
    def test_queue_identity(self):
        j=self.ex.submit(self.task()); self.queue[0]['Iwd']='D:/other'
        with self.assertRaises(CondorError): self.ex.status(j)
    def test_different_executor(self):
        j=self.ex.submit(self.task()); self.ex.host='other'
        with self.assertRaises(CondorError): self.ex.status(j)
    def test_missing_python_mapping(self):
        self.ex.executables={}
        with self.assertRaises(ValueError): self.ex.submit(self.task())
        self.assertNotIn('upload',self.calls)

class CommandTests(unittest.TestCase):
    def test_terse(self):
        self.assertEqual(_job_id('123.0 - 123.0'),'123.0')
        self.assertEqual(_job_id('123.0'),'123.0')
        with self.assertRaises(CondorError): _job_id('123.0 - 123.1')
    def test_submit_defaults(self):
        s=_submit_text(Resources(),'test'); self.assertNotIn('request_memory',s); self.assertIn('transfer_output_files = collected',s)

if __name__=='__main__': unittest.main()
