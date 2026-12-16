# COMMONS 作業台の実行手順

WindowsのPowerShellで、このプロジェクトフォルダを作業ディレクトリにする。モデルのパス、配布元とSHA-256、CUDA対応llama-serverのパスと設定は `configs/` にある。評価でも普段のCLIでも、ローカルの単一GPUサーバーが一つのモデルを4096トークン・一スロットで処理する。

## Python環境

今回使ったのは専用 `.venv` のCPython 3.12.16とNumPy 2.5.5。`.venv` が作成済みならすぐに使える。作り直す場合、この作業で保存した配布ファイルをローカルから使える。作業フォルダを移動した場合もvenvを作り直す。

```powershell
$commonsArchive = '.local\downloads\cpython-3.12.16+20261215-x86_64-pc-windows-msvc-install_only.tar.gz'
(Get-FileHash -LiteralPath $commonsArchive -Algorithm SHA256).Hash
New-Item -ItemType Directory -Path '.local\cpython' -Force
tar.exe -xzf $commonsArchive -C '.local\cpython'
& .\.local\cpython\python\python.exe -I -m venv .venv
& .\.venv\Scripts\python.exe -I -m pip --isolated --disable-pip-version-check install --no-index --no-deps --find-links .local/downloads --require-hashes -r requirements-win.lock
```

PythonアーカイブのSHA-256は `b5bd28026facbca690b9bd546d98e638a1fa9351298de0896f0d31073c4e7a81`。NumPyのSHA-256は `requirements-win.lock` に固定した。取得元は [Python Build Standalone 20261215](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215) と [NumPy 2.5.5](https://pypi.org/project/numpy/2.5.5/)。

## ブラウザで澪と話す

エクスプローラーで [Start-COMMONS.cmd](../Start-COMMONS.cmd) をダブルクリックすると、`http://127.0.0.1:8765/` に自由会話（D1）が開く。話題は自由に選べる。起動中の作業室は画面右上の「終了」で閉じてから切り替える。

```powershell
& .\scripts\commons.ps1 web --open-browser
& .\scripts\commons.ps1 web --stage D3 --open-browser
& .\scripts\commons.ps1 web --stage D4 --open-browser
& .\scripts\commons.ps1 web --profile task --open-browser
```

自由会話の保存先は `runs/dialogue/workroom.sqlite`。D3は登録済みの道具と、合意した約束の保存を使える。D4はさらに出典付きの過去のノートと約束を入力に戻す。D0は人格設定なし、D2は世界の観測ありの比較用。各プロファイルの生成設定は [profiles.json](../configs/profiles.json) で変更できる。

## 録音解析の作業室を開く

`web --profile task --open-browser` で従来のI0を開く。以前の録音調査の記録はここから再開できる。

1. 「手引を探す」を押すか、澪に自由に話しかける。初回の送信でローカルGPUモデルを読み込む。
2. サンプリング周波数を聞かれたら、机の測定カードを開く。「会話欄に条件を入れる」で入力欄に貼り、内容を確認して送る。
3. 解析後に「条件と結果を出典付きでノートに残して」と頼む。右側のノートで本文を確認し、出典IDから会話内の根拠を開ける。「次は〜する約束にしよう」と頼み、澪が引き受けた約束も確認できる。
4. 画面右上の「終了」で作業室を閉じる。起動したターミナルの Ctrl+C でも終了できる。再起動して同じURLを開き、「続き、やろうか」と話せば前の記録から始められる。

会話、道具の結果、ノート、次の約束は `runs/i0/workroom.sqlite` に逐次保存する。ページを更新しても進行中の処理は続く。依頼を保存したところでアプリが止まった場合、再起動後に表示される「保存した依頼を再開」から実行できる。確認質問で止まっている場合は、そのまま会話欄から答える。

初回のモデル準備に失敗した場合は起動したターミナルの表示を確認する。ブラウザ用のポート8765が埋まっている場合は `web --port 8766 --open-browser` のように指定できる。推論器用ポートは `configs/local.json` で設定する。モデルは作業室の起動中に一つだけ常駐し、作業室を終了すると解放される。

元の会話を保ったまま別の作業室を試す場合は、別のSQLiteファイルを指定する。

```powershell
& .\scripts\commons.ps1 --db runs/i0/practice.sqlite web --profile task --open-browser
```

## CLIの作業台

```powershell
& .\scripts\commons.ps1 tool library.search '{"query":"梢記録器"}'
& .\scripts\commons.ps1 tool library.read '{"book_id":"kozo-2026","page":1}'
& .\scripts\commons.ps1 tool calc.arithmetic '{"op":"convert","left":0.125,"left_unit":"g","to_unit":"mg"}'
& .\scripts\commons.ps1 tool notebook.read '{}'
& .\scripts\commons.ps1 --config configs/local.json start demo01 '梢記録器の2026年版校正規程を読み、換算の式を出典付きで教えてください。'
& .\scripts\commons.ps1 show demo01
```

`start` の結果が `waiting` の場合、`reply demo01 '確認への回答'` で同じ課題を再開する。モデル起動に失敗しても、課題を登録済みなら `continue demo01` で再開できる。保存先は既定で `runs/workbench.sqlite`。新しい作業に着手する場合は別の課題IDを使う。CLIで手動入力する場合は `start` または `reply` に `--mode manual` を付ける。

モデルが起動している間、道具の往復に同じローカルプロセスを使う。CLIが終了するとプロジェクトが起動したサーバーを終了する。別コマンドで `reply` するとサーバーを再起動し、保存済みの履歴から文脈を組み直す。

## H0・P0・A0の再実行

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location).Path 'src')
& .\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
& .\.venv\Scripts\python.exe -X utf8 -m commons.hardware --config configs/local.json --output runs/h0-repeat
& .\.venv\Scripts\python.exe -X utf8 -m commons.evaluate --config configs/local.json --output runs/a0-repeat
& .\.venv\Scripts\python.exe -X utf8 -m commons.evaluate --score-only --output runs/a0-repeat
```

再実行ごとに新しい出力フォルダを指定する。使う構成は `PLAN.md` の実行結果で確認できる。A0はG01からG03を実行し、G03ではPythonを別プロセスで起動して保存した訂正ノートを読めるか調べる。G02の不足条件は固定観測として返る。採点で使うデータは `cases/evaluator/` にあり、モデル用の索引は `cases/public/catalog.json` だけを読む。

結果は `score.json` に保存する。完了した各生成と道具の処理は `decision_log.jsonl`、モデルの起動とGPU配置は `server.stderr.log`、資源のサンプルと集計は `resources.jsonl` と `resource-summary.json` に残る。Windowsの性能カウンターを実行権限で取得できない場合、ページングやプロセス別GPUメモリは `null` になる。Aの波形解析を試す場合は、確認質問に「サンプリング周波数は 1000 Hz です」のように実測条件を明示する。

ポート18742が使用中なら、このプロジェクトの実行が残っていないか確認する。別の用途で使われている場合は、構成ファイルの `port` を空いている番号に変える。推論中断の直後は、所有するサーバーが終了したか `server.stderr.log` と実行終了を確認してから再開する。

## I0の実機確認を再実行する

ブラウザ用と推論器用のプロセスを起動し、固定の7往復を同じHTTP APIに送る。途中で両プロセスを終了し、同じSQLiteで起動し直す。

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location).Path 'src')
& .\.venv\Scripts\python.exe -X utf8 .\tests\verify_i0.py runs/i0-repeat
```

会話の判定は `score.json`、発言と道具の証跡は `decision-log-1.jsonl` と `decision-log-2.jsonl` に残る。各起動時のGPU配置、メモリ、テンプレートは `engine/` に残る。対話の有用性や続けたいかは本人の試用で別途確認する。

## 自由会話を比較する

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location).Path 'src')
& .\.venv\Scripts\python.exe -X utf8 tests/verify_dialogue.py runs/dialogue-repeat
```

同じモデルと4,096トークンで、D0〜D4、D1で温度だけを0.2にした条件、D1で過去の履歴だけを逆順のJSONにした条件を比較する。各条件で同じ8件を送り、実入力と応答は `decision-log.jsonl`、要約と所要時間は `turns.json`、生成設定は `run-manifest.json` に保存する。新しい試行には別の出力フォルダを指定する。
