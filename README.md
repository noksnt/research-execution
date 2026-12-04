# research-execution v0.2.0

研究コードを独立した作業ディレクトリで実行する小さなPythonライブラリ。Task、Resources、LocalExecutorに加え、Windows HTCondor用のCondorExecutorを提供します。Provenanceと出力の自動Snapshot化は未実装です。

## インストール（Mac）

`~/Documents/code/` 以下に `research-snapshot`、`research-storage`、`research-transport`、`research-execution` を並べる前提です。Python 3.10以上。

```bash
cd ~/Documents/code/research-execution
uv venv
uv pip install -e ../research-snapshot -e ../research-storage -e ../research-transport -e .
uv run --no-sync python -m unittest discover -s tests -v
uv run --no-sync python examples/local_demo.py
```

研究プロジェクトの環境への追加はまだ不要です。

## Notebookでの利用例

以下は `analysis.py` が2つの引数（入力CSV、出力CSV）を受け取る場合の例です。実行前にコードと入力を用意してください。

```python
from research_execution import Task, Resources, LocalExecutor

executor = LocalExecutor(project_root="/path/to/project")
task = Task(
    name="analysis-001",
    command=["python", "analysis.py", "{inputs.data}", "{outputs.result}"],
    sources=["analysis.py"],
    inputs={"data": "data/analysis.csv"},
    outputs={"result": "result.csv"},
)
result = executor.run(task)
print(result.ok, result.exit_code)
print(result.outputs["result"])
print(result.stdout.read_text())
```

- `project_root`: 普通の相対パスの基準。既定はExecutorを作ったときのカレントディレクトリ。
- `run_root`: 結果保存先。既定は `project_root/runs`。絶対パス指定も可。
- `name`: 新しい実行ディレクトリの名前。既存の名前は再利用不可。ASCII英数字、`_`、`-`、`.` を許容（先頭の `.` や `-`、予約名等は不可）。
- `command`: シェルを介さない引数列。`python` は現在のPython（NotebookならカーネルのPython）を使用。他はPATHで検索、`executables={"Rscript": "/absolute/path/to/Rscript"}` のように上書きできる。解析環境の構築は利用者の責任。
- `sources`: 普通のファイル・ディレクトリ（project_root以下）またはSnapshot。作業ディレクトリに相対構造を保持してコピー。重複パス・リンク・出力との衝突は拒否。Snapshotの場合はmanifestのファイル一覧を使用し、空ディレクトリは復元しない。
- `inputs`: 名前付きの普通のファイル・ディレクトリまたはSnapshot。コピーせず、実在するパスを渡す。入力は読み取り専用として扱うこと（OSによる書き込み制限はなし）。
- `outputs`: 名前付きの作業ディレクトリ相対パス。親ディレクトリのみ自動作成し、指定したファイル・ディレクトリ自体は解析コードが作成する。
- `{inputs.name}` と `{outputs.name}` をコマンド引数中で置換する。その他の波括弧は通常の文字列。設定ファイル内部は書き換えない。
- `Resources(cpus=4, memory="14GB", disk="20GB")` はCondorExecutorの資源要求用。LocalExecutorでは指定しても制限・環境変数設定はしない。

## Snapshot / Storageとの接続

```python
from research_snapshot import load_snapshot
from research_storage import StorageRegistry
from research_execution import Task, LocalExecutor

code = load_snapshot("snapshots/code_001")
data = load_snapshot("snapshots/data_001")
executor = LocalExecutor(
    project_root="/path/to/project",
    storage=StorageRegistry("storage.json"),
    host="mac",
)
task = Task(
    name="analysis-002",
    command=["Rscript", "analysis.R", "{inputs.data}/analysis.csv", "{outputs.result}"],
    sources=[code], inputs={"data": data}, outputs={"result": "result.csv"},
)
# result = executor.run(task)
```

Copy Snapshotの入力は `files_root` を直接使用。Reference SnapshotはStorageを指定した場合、そのホストの登録先を使用（未登録ならエラー）。Storageを指定しない場合は元の `source_root` を使用。Referenceの入力では選択範囲外のファイルにも解析コードがアクセスできるため、入力範囲の遵守は研究コードの責任です。実行ごとのハッシュ検証は行いません。必要に応じて事前にSnapshotの `verify()` を実施してください。

## 実行結果と失敗時の扱い

```text
runs/analysis-001/
├── stdout.log
├── stderr.log
└── work/
    ├── analysis.py
    └── result.csv
```

`RunResult` に `directory`, `cwd`, `command`, `inputs`, `outputs`, `stdout`, `stderr`, `exit_code`, `missing_outputs`, `ok` を保持。`ok` は終了コード0かつ宣言された出力が存在する場合のみ真。統計的妥当性や出力の内容は検証しない。非ゼロ終了でも結果を返す。準備・起動のエラーは例外を送出し、作成済みディレクトリは調査用に残す。再実行には新しいnameを使用。

LocalExecutorは同期実行。ログはファイルへ出力しNotebookに逐次表示しない。解析は信頼できる自分のコードを実行する前提であり、サンドボックスではない。実行記録の永続化（コマンド、終了コード等のJSON）はProvenance追加時に検討する。現時点で永続化するのは作業ファイル・成果物・ログのみ。

## CondorExecutor（Windows HTCondor）

既存のSSHエイリアス、OpenSSH/SCP、Windows PowerShell 5.1、HTCondor（同一Windows機がsubmit/execute）を利用します。Windows側にこのPythonパッケージをインストールする必要はありません。`work_root` は事前に存在し、SSHユーザーが書き込めるDドライブ上のディレクトリを指定してください。HTCondorの認証、実行アカウントのアクセス権、R/Python/MATLAB環境は事前に用意してください。

```python
from research_execution import Task, Resources, CondorExecutor
from research_storage import StorageRegistry

condor = CondorExecutor(
    project_root="/path/to/project",
    host="lab-analysis-pc",
    work_root="D:/senta/work",
    storage=StorageRegistry("storage.json"), # Reference入力を使う場合
    executables={"Rscript": "C:/Program Files/R/R-4.5.0/bin/Rscript.exe"},
    # environment={"R_LIBS_USER": "D:/senta/work/eeg-glmm/env/R-library", ...},
)
task = Task(
    name="analysis-001",
    command=["Rscript", "--vanilla", "analysis.R", "{inputs.data}", "{outputs.result}"],
    sources=["analysis.R"],
    inputs={"data": "data/analysis.csv"},
    outputs={"result": "result.csv"},
)
job = condor.submit(task, resources=Resources(cpus=4, memory="14GB", disk="10GB"))
print(job.job_id)
print(condor.status(job))
# 終了確認後
# result = condor.collect(job)
# print(result.ok, result.outputs["result"])
```

### 実行・配置

- `sources` はLocalExecutorと同じ配置規則（相対構造を保持）。普通の入力パス・Copy SnapshotはバンドルにコピーしてSCP転送し、HTCondorでscratchへ配置。入力の大容量ディレクトリを普通のパスで指定すると全体を転送するので注意してください。
- Reference入力はStorage RegistryでWindows側の絶対パスを取得し、データ自体は転送・ハッシュ検証しません。リモート実行アカウントの読み取り権限が必要です。Referenceをsourceとして指定した場合はLocalExecutorと同じくMac側のmanifest記載ファイルをコピーします。
- `command` のプレースホルダーはscratch内のworkからの相対パス（Reference入力のみ絶対パス）に解決。設定ファイルの内容は書き換えません。実行ファイルの別名は`executables`で指定してください。`python` はWindowsの実行ファイルを明示する必要があります。他の未指定のコマンド名はWindows実行ユーザーのPATHに依存します。Windowsの一般的なargv quoting規則を使用（特殊な独自引数構文やシェルコマンドは対象外）。`environment`で必要な変数を設定できます。秘密情報は指定しないでください（JSONに平文保存されます）。
- HTCondorのscratchでPowerShellラッパーがStart-Processを実行し、TEMP/TMP/TMPDIRをscratchに設定。宣言された出力だけをcollected/workへ移し、ログと一緒にON_EXITでsubmit側へ転送します。作業ディレクトリに作られた未宣言ファイルは回収しません。異常終了や強制終了では成果物が残らない場合があります。
- `Resources` はHTCondorへの要求。memoryはMiB、diskはKiBに切り上げ換算。未指定の資源はHTCondorの既定値。研究コード側の並列数は自動変更しません。

### 状態確認・回収・再接続

`status(job).state` は `idle`, `running`, `held`, `suspended`, `transferring_output`, `finishing`, `removing`, `completed`, `failed`, `removed`, `unknown`。`reason` にHeld等の理由があれば入ります。キューを先に確認し、見つからなければhistoryを確認。historyで終了確認できるまでは回収しません。履歴が消えているとunknownになり、自動的に成功扱いしません。

`job.json` は実行管理用の最小限のレシート（Provenanceではありません）。Notebook再起動後、同じproject_root/run_root・host・work_rootでExecutorを作り、`job = condor.load_job("analysis-001")`。完了後に`result = condor.collect(job)`。回収に失敗した場合は再度collect可能。正常に回収済みならローカルの結果を返します。

```text
runs/analysis-001/
├── bundle/                   # 投入用コード・入力・設定・job.sub
├── job.json                  # ジョブID・ホスト・出力パス
└── collection/               # collect後に作成
    ├── status.json
    ├── condor.log
    ├── stdout.log            # ラッパーの標準出力
    ├── stderr.log
    └── collected/
        ├── stdout.log        # 解析プログラムの標準出力
        ├── stderr.log
        ├── exit_code.txt
        └── work/             # 宣言した出力
```

`CondorResult` は`ok`, `exit_code`, `outputs`, `missing_outputs`, `stdout`, `stderr`, `status`, `directory`を持ちます。`ok`はhistoryが正常終了かつ全宣言出力が存在する場合のみ真。強制終了ではログが存在しないこともあります。Windows側とMac側のデータは削除しません。実行名を再利用すると上書きせずエラーになります。同じジョブへの同時操作は対象外。投入時に通信が切れたら再投入せず、`load_job`でWindows側submit.receiptを読み込めるか確認してください。レシートもなければWindowsのcondor_q/historyで調査してください。Held解除・削除は既存のcondor_release/condor_rmを使用します（APIは未実装）。

### 小規模実機テスト

```bash
uv run --no-sync python examples/condor_demo.py
```

既存のR 4.5.0を使って1ジョブだけ投入し、小さなテキストを大文字に変換します。`PASS: Condor execution and collection`が出れば成功。Pythonを使う場合は`--python 'D:/.../python.exe'`にHTCondor実行アカウントから読める実際のパスを指定してください。`--wait-seconds 0`で投入のみ。Heldまたは待機時間超過ではジョブを削除しません。表示されたlocal run directoryで再開できます。

```bash
uv run --no-sync python examples/condor_demo.py --resume '/表示された/local/run/directory'
```

研究データは使用せず、テスト成果物は両ホストに残します。

## 検証状況

Linux/Python 3.13.5で既存の24件に加えてCondorの模擬テストを実施。v0.1.0のMac動作確認は利用者の実行ログで確認済み。v0.2.0のWindows PowerShell、SSH、HTCondor実通信は未確認。実機テストが必要です。Rの実解析、MATLAB、大容量データ、Reference入力の実行権限も未検証。
