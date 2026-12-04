# research-execution v0.1.0

研究コードを独立した作業ディレクトリで実行する小さなPythonライブラリ。初期版は Task、Resources、LocalExecutor のみ。CondorExecutor、Provenance、出力の自動Snapshot化は未実装です。

## インストール（Mac）

`~/Documents/code/` 以下に `research-snapshot`、`research-storage`、`research-execution` を並べる前提です。Python 3.10以上。

```bash
cd ~/Documents/code/research-execution
uv venv
uv pip install -e ../research-snapshot -e ../research-storage -e .
uv run --no-sync python -m unittest discover -s tests -v
uv run --no-sync python examples/local_demo.py
```

研究プロジェクトの環境への追加はまだ不要です。Transportにもまだ依存しません。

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
- `Resources(cpus=4, memory="14GB", disk="20GB")` は将来のCondorExecutor用。LocalExecutorでは指定しても制限・環境変数設定はしない。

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

## 検証状況

Linux/Python 3.13.5で24件の単体・実プロセステスト。Mac、R、MATLAB実機は未確認。Condor、リモート転送、非同期実行は次段階。
