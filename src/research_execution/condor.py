"""Windows HTCondor backend, controlled from a local Python environment."""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from typing import Mapping

from research_snapshot import Snapshot
from research_storage import StorageRegistry
from research_transport import upload, download
from .local import LocalExecutor, _kind
from .task import Task, Resources, relative_path


class CondorError(RuntimeError):
    """Submission, scheduler query or collection did not complete."""


_ID = re.compile(r"[0-9]+\.[0-9]+\Z")
_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$d = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__DATA__')) | ConvertFrom-Json
"""
_ACTIONS = {
    'submit': r"""
Set-Location -LiteralPath $d.path
$r = @(& condor_submit -terse job.sub)
if ($LASTEXITCODE -ne 0) { throw "condor_submit failed: $LASTEXITCODE" }
$t = $r -join "`n"
[IO.File]::WriteAllText((Join-Path $d.path 'submit.receipt'), $t, (New-Object Text.UTF8Encoding($false)))
$t
""",
    'receipt': r"""[IO.File]::ReadAllText((Join-Path $d.path 'submit.receipt'))""",
    'queue': r"""
& condor_q $d.id -json
if ($LASTEXITCODE -ne 0) { throw "condor_q failed: $LASTEXITCODE" }
""",
    'history': r"""
& condor_history $d.id -limit 1 -json
if ($LASTEXITCODE -ne 0) { throw "condor_history failed: $LASTEXITCODE" }
""",
    'artifacts': r"""
$names = @('collected','stdout.log','stderr.log','condor.log')
$r = @($names | Where-Object { Test-Path -LiteralPath (Join-Path $d.path $_) })
ConvertTo-Json -InputObject $r -Compress
""",
}

# ASCII-only wrapper; user strings are read from UTF-8 JSON, not evaluated as PS.
_WRAPPER = r"""$ErrorActionPreference = 'Stop'
$scratch = (Get-Location).Path
$work = Join-Path $scratch 'work'
$collect = Join-Path $scratch 'collected'
$dest = Join-Path $collect 'work'
$utf8 = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Path $dest -Force | Out-Null
New-Item -ItemType Directory -Path $work -Force | Out-Null
$out = Join-Path $collect 'stdout.log'
$err = Join-Path $collect 'stderr.log'
$code = 50
$cfg = $null
try {
    $cfg = Get-Content -LiteralPath (Join-Path $scratch 'execution.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $env:TEMP = $scratch
    $env:TMP = $scratch
    $env:TMPDIR = $scratch
    foreach ($p in $cfg.environment.PSObject.Properties) {
        [Environment]::SetEnvironmentVariable($p.Name, [string]$p.Value, 'Process')
    }
    foreach ($p in $cfg.outputs.PSObject.Properties) {
        $target = Join-Path $work ([string]$p.Value)
        New-Item -ItemType Directory -Path ([IO.Path]::GetDirectoryName($target)) -Force | Out-Null
    }
    $params = @{FilePath=[string]$cfg.executable; WorkingDirectory=$work; RedirectStandardOutput=$out; RedirectStandardError=$err; Wait=$true; PassThru=$true}
    if ($cfg.arguments -ne '') { $params.ArgumentList = [string]$cfg.arguments }
    $proc = Start-Process @params
    $code = $proc.ExitCode
} catch {
    [Console]::Error.WriteLine($_.Exception.ToString())
    [IO.File]::WriteAllText((Join-Path $collect 'runner_error.txt'), $_.Exception.ToString(), $utf8)
}
try {
    if ($null -ne $cfg) {
        foreach ($p in $cfg.outputs.PSObject.Properties) {
            $source = Join-Path $work ([string]$p.Value)
            if (Test-Path -LiteralPath $source) {
                $target = Join-Path $dest ([string]$p.Value)
                New-Item -ItemType Directory -Path ([IO.Path]::GetDirectoryName($target)) -Force | Out-Null
                Move-Item -LiteralPath $source -Destination $target
            }
        }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.ToString())
    [IO.File]::WriteAllText((Join-Path $collect 'collection_error.txt'), $_.Exception.ToString(), $utf8)
    $code = 51
}
[IO.File]::WriteAllText((Join-Path $collect 'exit_code.txt'), [string]$code, $utf8)
exit $code
"""


def _remote(host: str, action: str, **data) -> str:
    payload = base64.b64encode(json.dumps(data, ensure_ascii=False).encode('utf-8')).decode('ascii')
    script = _PS.replace('__DATA__', payload) + _ACTIONS[action]
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    if len(encoded) + 120 > 8191:
        raise ValueError('Remote SSH command too long')
    try:
        proc = subprocess.run(['ssh', '-o', 'BatchMode=yes', host, 'powershell.exe',
                               '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                              capture_output=True, check=False)
    except OSError as exc:
        raise CondorError(f'Cannot launch SSH: {exc}') from exc
    if proc.returncode:
        raise CondorError(f'{action}: SSH exited {proc.returncode}: ' +
                          (proc.stderr or proc.stdout).decode('utf-8', errors='replace').strip())
    return proc.stdout.decode('utf-8-sig').strip()


def _windows(value) -> str:
    text = str(value).replace('\\', '/').rstrip('/')
    if not re.fullmatch(r'[A-Za-z]:/.+', text) or any(
        not p or p in ('.', '..') or p[-1] in ' .' or any(ord(c) < 32 or c in '<>:"|?*[]' for c in p)
        for p in text[3:].split('/')
    ):
        raise ValueError(f'Expected absolute Windows drive path: {value!r}')
    if any(p.split('.')[0].rstrip().upper() in {'CON','PRN','AUX','NUL','CONIN$','CONOUT$', *[f'{prefix}{n}' for prefix in ('COM','LPT') for n in '123456789¹²³']} for p in text[3:].split('/')):
        raise ValueError(f'Reserved Windows path component: {value!r}')
    return text[0].upper() + text[1:]


def _write_json(path: Path, data):
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(path)


def _job_id(text: str) -> str:
    # -terse emits first - last; a single proc must have identical endpoints.
    m = re.fullmatch(r'\s*(\d+\.\d+)(?:\s*-\s*(\d+\.\d+))?\s*', text)
    if not m or (m[2] is not None and m[1] != m[2]):
        raise CondorError(f'Unexpected condor_submit -terse response: {text!r}')
    return m[1]


def _submit_text(resources: Resources, name: str) -> str:
    lines = [
        'universe = vanilla',
        'executable = C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
        'arguments = -NoProfile -NonInteractive -ExecutionPolicy Bypass -File run_job.ps1',
        'transfer_executable = False', 'should_transfer_files = YES',
        'transfer_input_files = run_job.ps1, execution.json, work, inputs',
        'when_to_transfer_output = ON_EXIT', 'transfer_output_files = collected',
        f'request_cpus = {resources.cpus}',
    ]
    # HTCondor uses MB for request_memory and KB for request_disk; explicit
    # integer conversion also supports TB consistently.
    for key, value, unit in [('request_memory', resources.memory, 1024**2), ('request_disk', resources.disk, 1024)]:
        if value:
            m = re.fullmatch(r'(\d+)(KB|MB|GB|TB)', value)
            size = int(m[1]) * 1024 ** ({'KB':1,'MB':2,'GB':3,'TB':4}[m[2]])
            lines.append(f'{key} = {(size + unit - 1) // unit}')
    lines += [f'batch_name = {name}', 'output = stdout.log', 'error = stderr.log',
              'log = condor.log', 'queue 1']
    return '\n'.join(lines) + '\n'


def _copy_input(source: Path, dest: Path, run: Path):
    kind = _kind(source)
    if kind == 'dir':
        if run.is_relative_to(source):
            raise ValueError(f'Input directory contains run directory: {source}')
        dest.mkdir(parents=True, exist_ok=False)
        for child in source.iterdir():
            _copy_input(child, dest / child.name, run)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)


@dataclass(frozen=True)
class CondorJob:
    name: str
    job_id: str
    host: str
    remote_directory: str
    directory: Path


@dataclass(frozen=True)
class JobStatus:
    state: str
    exit_code: int | None = None
    reason: str | None = None
    @property
    def terminal(self) -> bool:
        return self.state in ('completed', 'failed', 'removed')


@dataclass(frozen=True)
class CondorResult:
    job: CondorJob
    directory: Path
    outputs: Mapping[str, Path]
    stdout: Path
    stderr: Path
    exit_code: int | None
    missing_outputs: tuple[str, ...]
    status: JobStatus
    @property
    def ok(self) -> bool:
        return self.status.state == 'completed' and self.exit_code == 0 and not self.missing_outputs


class CondorExecutor:
    """Submit one Task per job to an existing Windows access/execute point.

    Copy inputs are staged; reference inputs must be registered for the remote
    host and readable by HTCondor's execute account. No environment installation.
    """
    def __init__(self, *, host: str, work_root: str, project_root: str | Path = '.',
                 run_root: str | Path = 'runs', storage: StorageRegistry | None = None,
                 local_host: str = 'mac', executables: Mapping[str, str] | None = None,
                 environment: Mapping[str, str] | None = None):
        if not isinstance(host, str) or not _HOST.fullmatch(host):
            raise ValueError('Invalid SSH host alias')
        self.host = host
        self.work_root = _windows(work_root)
        self.storage = storage
        self._local = LocalExecutor(project_root=project_root, run_root=run_root,
                                    storage=storage, host=local_host)
        self.run_root = self._local.run_root
        self.executables = dict(executables or {})
        self.environment = dict(environment or {})
        if any(not isinstance(k, str) or not k or '=' in k or '\x00' in k or
               not isinstance(v, str) or '\x00' in v for k, v in self.environment.items()):
            raise ValueError('Invalid environment variable')

    def _record(self, name: str) -> tuple[Path, dict]:
        Task(name, ['unused'])  # same portable name validation
        directory = self.run_root / name
        data = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
        if data['name'] != name or data['host'] != self.host or data['remote_directory'] != self.work_root + '/' + name:
            raise CondorError('Job belongs to a different executor or run directory')
        return directory, data

    def submit(self, task: Task, *, resources: Resources | None = None) -> CondorJob:
        if not isinstance(task, Task):
            raise TypeError('task must be a Task')
        if resources is None:
            resources = Resources()
        if not isinstance(resources, Resources):
            raise TypeError('resources must be Resources')
        directory = self.run_root / task.name
        remote = self.work_root + '/' + task.name
        if directory.exists() or directory.is_symlink():
            raise FileExistsError(directory)
        plan = self._local._source_plan(task, directory)
        for rel in task.outputs.values():
            _windows('D:/work/' + rel)
        # Resolve reference locations before creating or uploading anything.
        refs = {}
        locals_ = {}
        for key, value in task.inputs.items():
            if isinstance(value, Snapshot) and value.mode == 'reference':
                if self.storage is None:
                    raise ValueError(f'Reference input {key} requires StorageRegistry')
                refs[key] = _windows(self.storage.resolve(value, host=self.host))
            else:
                locals_[key] = self._local._root(value)
        directory.mkdir(parents=True, exist_ok=False)
        bundle = directory / 'bundle'
        work = bundle / 'work'
        work.mkdir(parents=True)
        (bundle / 'inputs').mkdir()
        for rel, (kind, path) in sorted(plan.items()):
            dest = work / rel
            if kind == 'dir':
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        inputs = dict(refs)
        for key, path in locals_.items():
            dest = bundle / 'inputs' / key
            if _kind(path) == 'file':
                dest = dest / path.name
            _copy_input(path, dest, directory)
            inputs[key] = '../' + dest.relative_to(bundle).as_posix()
        command = task.resolve_command(inputs=inputs, outputs=task.outputs, executables=self.executables)
        exe = command[0]
        # Never accidentally run the Mac interpreter path on the worker. Require
        # explicit mapping for Python; other bare executable names use worker PATH.
        if exe == 'python' and 'python' not in self.executables:
            raise ValueError('Configure executables={"python": "D:/.../python.exe"} for Windows')
        if '/' in exe or '\\' in exe or ':' in exe:
            exe = _windows(exe)
        if any('\r' in a or '\n' in a for a in command):
            raise ValueError('Multiline Windows command arguments are not supported')
        _write_json(bundle / 'execution.json', {'executable': exe,
                    'arguments': subprocess.list2cmdline(list(command[1:])),
                    'environment': self.environment, 'outputs': dict(task.outputs)})
        (bundle / 'run_job.ps1').write_text(_WRAPPER, encoding='ascii')
        (bundle / 'job.sub').write_text(_submit_text(resources, task.name), encoding='ascii')
        data = {'name': task.name, 'host': self.host, 'remote_directory': remote,
                'job_id': None, 'outputs': dict(task.outputs)}
        upload(source=bundle, host=self.host, destination=remote)
        _write_json(directory / 'job.json', data)
        try:
            jid = _job_id(_remote(self.host, 'submit', path=remote))
        except Exception as exc:
            raise CondorError(f'Submission not confirmed; do not resubmit blindly. Inspect {remote}; load_job({task.name!r}) can recover a saved receipt: {exc}') from exc
        data['job_id'] = jid
        _write_json(directory / 'job.json', data)
        return CondorJob(task.name, jid, self.host, remote, directory)

    def load_job(self, name: str) -> CondorJob:
        directory, data = self._record(name)
        jid = data['job_id']
        if jid is None:
            jid = _job_id(_remote(self.host, 'receipt', path=data['remote_directory']))
            data['job_id'] = jid
            _write_json(directory / 'job.json', data)
        if not isinstance(jid, str) or not _ID.fullmatch(jid):
            raise CondorError('Invalid job ID in local receipt')
        return CondorJob(name, jid, self.host, data['remote_directory'], directory)

    def _check(self, job: CondorJob) -> dict:
        if not isinstance(job, CondorJob) or job != self.load_job(job.name):
            raise CondorError('Job does not match the local submission record')
        return self._record(job.name)[1]

    def _ad(self, job: CondorJob, action: str):
        raw = _remote(self.host, action, id=job.job_id)
        # Some condor versions emit no bytes for an empty query.
        try:
            ads = json.loads(raw) if raw else []
            if not isinstance(ads, list) or len(ads) > 1:
                raise ValueError('Expected zero or one ClassAd')
            if not ads:
                return None
            ad = ads[0]
            if f'{ad["ClusterId"]}.{ad["ProcId"]}' != job.job_id:
                raise ValueError('Job ID mismatch')
            if 'Iwd' in ad and str(PureWindowsPath(ad['Iwd'])).casefold() != str(PureWindowsPath(job.remote_directory)).casefold():
                raise ValueError('Job working directory mismatch')
            return ad
        except (ValueError, KeyError, TypeError) as exc:
            raise CondorError(f'Invalid {action} response: {exc}') from exc

    def status(self, job: CondorJob) -> JobStatus:
        self._check(job)
        ad = self._ad(job, 'queue')
        if ad is not None:
            return JobStatus({1:'idle', 2:'running', 3:'removing', 4:'finishing', 5:'held',
                              6:'transferring_output', 7:'suspended'}.get(ad.get('JobStatus'), 'unknown'),
                             reason=ad.get('HoldReason') or ad.get('RemoveReason'))
        ad = self._ad(job, 'history')
        if ad is None:
            return JobStatus('unknown', reason='Not found in queue or history')
        code = ad.get('ExitCode')
        code = code if type(code) is int else None
        if ad.get('JobStatus') == 3:
            return JobStatus('removed', code, ad.get('RemoveReason'))
        if ad.get('JobStatus') != 4:
            return JobStatus('unknown', code, 'Unexpected history state')
        if ad.get('ExitBySignal') is True:
            return JobStatus('failed', code, 'Exited by signal')
        if code is None:
            return JobStatus('failed', reason='No exit code in history')
        return JobStatus('completed' if code == 0 else 'failed', code)

    def collect(self, job: CondorJob) -> CondorResult:
        data = self._check(job)
        root = job.directory / 'collection'
        if not root.exists():
            status = self.status(job)
            if not status.terminal:
                raise CondorError(f'Job {job.job_id} is {status.state}; not ready to collect')
            items = json.loads(_remote(self.host, 'artifacts', path=job.remote_directory))
            if not isinstance(items, list) or any(i not in ('collected','stdout.log','stderr.log','condor.log') for i in items):
                raise CondorError('Invalid remote artifact list')
            if status.state == 'completed' and 'collected' not in items:
                raise CondorError('Completed job has no returned output directory; inspect Windows')
            with tempfile.TemporaryDirectory(prefix='.collect-', dir=job.directory) as tmp:
                stage = Path(tmp) / 'payload'
                stage.mkdir()
                for item in items:
                    download(source=job.remote_directory + '/' + item, host=self.host, destination=stage / item)
                _write_json(stage / 'status.json', {'state': status.state, 'exit_code': status.exit_code, 'reason': status.reason})
                if root.exists():
                    raise FileExistsError(root)
                stage.rename(root)
        status = JobStatus(**json.loads((root / 'status.json').read_text(encoding='utf-8')))
        outputs = {k: root / 'collected' / 'work' / relative_path(v) for k,v in data['outputs'].items()}
        missing = tuple(k for k,v in outputs.items() if not v.exists())
        def log(name):
            p = root / 'collected' / name
            return p if p.exists() else root / name
        return CondorResult(job, root, MappingProxyType(outputs), log('stdout.log'), log('stderr.log'),
                            status.exit_code, missing, status)
