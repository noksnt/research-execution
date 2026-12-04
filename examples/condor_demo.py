"""Tiny Windows roundtrip. No research data or new Windows installation needed."""
import argparse
from pathlib import Path
import tempfile
import time
from uuid import uuid4

from research_execution import CondorExecutor, Resources, Task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='lab-analysis-pc')
    parser.add_argument('--work-root', default='D:/senta/work')
    parser.add_argument('--python', help='Absolute Windows path to an existing, Condor-readable python.exe')
    parser.add_argument('--rscript', default='C:/Program Files/R/R-4.5.0/bin/Rscript.exe')
    parser.add_argument('--resume', type=Path, help='Previously printed local run directory')
    parser.add_argument('--wait-seconds', type=int, default=120, help='Maximum time to poll; 0 submits only')
    args = parser.parse_args()
    if args.wait_seconds < 0: parser.error('--wait-seconds must be >= 0')
    if args.resume:
        directory = args.resume.expanduser().resolve(strict=True)
        root = directory.parent.parent
        name = directory.name
    else:
        root = Path(tempfile.mkdtemp(prefix='research-execution-condor-')).resolve()
        name = 'research-execution-demo-' + uuid4().hex
    executor = CondorExecutor(project_root=root, host=args.host, work_root=args.work_root,
        executables={'python':args.python} if args.python else {'Rscript':args.rscript})
    if args.resume:
        job = executor.load_job(name)
    else:
        (root/'input.txt').write_text('hello research\n',encoding='utf-8')
        if args.python:
            script='analysis.py'
            (root/script).write_text('import sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_text(Path(sys.argv[1]).read_text().upper(), encoding="utf-8")\nprint("HELLO RESEARCH")\n',encoding='utf-8')
            command=['python',script,'{inputs.data}','{outputs.result}']
        else:
            script='analysis.R'
            (root/script).write_text('args <- commandArgs(trailingOnly=TRUE)\nwriteLines(toupper(readLines(args[1])), args[2])\ncat("HELLO RESEARCH\\n")\n',encoding='utf-8')
            command=['Rscript','--vanilla',script,'{inputs.data}','{outputs.result}']
        task=Task(name,command,sources=[script],inputs={'data':'input.txt'},outputs={'result':'result/output.txt'})
        print('Local run directory:',root/'runs'/name,flush=True)
        print('Remote run directory:',args.work_root.rstrip('/')+'/'+name,flush=True)
        job=executor.submit(task,resources=Resources(cpus=1,memory='512MB',disk='100MB'))
    print('Job ID:',job.job_id,flush=True)
    print('Local run directory:',job.directory,flush=True)
    print('Remote run directory:',job.remote_directory,flush=True)
    if args.wait_seconds == 0: return 0
    deadline=time.monotonic()+args.wait_seconds
    while True:
        state=executor.status(job)
        print('Status:',state.state,state.reason or '',flush=True)
        if state.terminal:
            result=executor.collect(job)
            print('Exit code:',result.exit_code,'Missing outputs:',result.missing_outputs,flush=True)
            if not result.ok:
                print('FAIL: inspect',result.directory,flush=True); return 1
            output=result.outputs['result'].read_text(encoding='utf-8').strip()
            print('Output:',output,flush=True)
            if output!='HELLO RESEARCH': raise RuntimeError('Unexpected output')
            print('PASS: Condor execution and collection',flush=True)
            print('Artifacts retained:',result.directory,flush=True)
            return 0
        if state.state=='held' or time.monotonic()>=deadline:
            print('Not complete; resume later with --resume and the printed local run directory.',flush=True)
            return 2
        time.sleep(3)


if __name__=='__main__': raise SystemExit(main())
