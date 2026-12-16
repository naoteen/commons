# 公式資料・先行プロジェクト

版：0.3

確認日：2026-12-16。一次資料を中心に選定。参照先は更新され得るため、実装時には使用したcommit、モデルrevision、配布ファイルを記録する。

今回実施したのは公開資料の確認と設計レビューであり、ローカルモデルや先行プロジェクトのインストール・速度測定ではない。

## OpenAI / Codex

- **[O1] AGENTS.mdの扱い**  
  https://developers.openai.com/codex/guides/agents-md/  
  現行案内先：https://learn.chatgpt.com/docs/agent-configuration/agents-md  
  指示の探索と階層の参考。短い入口と詳細文書への参照に分ける。
- **[O2] Codex CLI**  
  https://developers.openai.com/codex/cli/  
  現行案内先：https://learn.chatgpt.com/docs/codex/cli  
  ローカルプロジェクトでの作業。
- **[O3] ChatGPTとAPIの課金の区別**  
  https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform  
  対話の契約を、自動API実行の権限・予算と同一視しない。

## 推論・モデル・学習

- **[R1] llama.cpp**  
  https://github.com/ggml-org/llama.cpp  
  CPU/GPU推論、MITのコード。通常実行の推論器として利用し、CUDA対応と配置は実機確認する。
- **[R2] llama-server**  
  https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md  
  GPU／CPU指定、context、slots、batch、threads、ローカルHTTP、使用量、テンプレート等。引数は使う版のhelpと一致を確認する。
- **[R3] llama-bench**  
  https://github.com/ggml-org/llama.cpp/blob/master/tools/llama-bench/README.md  
  prompt処理と生成の計測。tokenizationとsamplingを含まないため、課題全体の計測も別途行う。
- **[R4] Qwen3-1.7B**  
  https://huggingface.co/Qwen/Qwen3-1.7B  
  https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/tree/main  
  公式モデルカードはApache-2.0。確認した公式GGUFはQ8_0。v0.2の候補。v0.3では初期取得対象から外し、CPU化のためだけに採用しない。
- **[R5] Qwen3-4B**  
  https://huggingface.co/Qwen/Qwen3-4B  
  https://huggingface.co/Qwen/Qwen3-4B-GGUF/tree/main  
  公式モデルカードはApache-2.0。Q8_0、Q4_K_M等を確認。v0.2の比較候補。v0.3の主候補は下記R9～R11。
- **[R6] llama.cppのツール呼び出し**  
  https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md  
  https://github.com/ggml-org/llama.cpp/blob/master/grammars/README.md  
  モデルやテンプレートごとの差がある。書式が合うことと、意味的に適切な行動を選べることを分ける。
- **[R7] PEFT / LoRA**  
  https://huggingface.co/docs/peft/main/en/conceptual_guides/lora  
  元の重みを固定した低ランク更新。追加学習の候補であり、モデル縮小そのものではない。
- **[R8] PEFT / Quantization**  
  https://huggingface.co/docs/peft/en/developer_guides/quantization  
  量子化と追加学習を検討する際の公式資料。初期環境へ学習依存を導入する理由にはしない。

- **[R9] Qwen3.5-9Bの公式モデル・テンプレート**  
  https://huggingface.co/Qwen/Qwen3.5-9B  
  https://huggingface.co/Qwen/Qwen3.5-9B/blob/main/chat_template.jinja  
  元モデルはApache-2.0。non-thinking、ツール表現、利用可能なmessage roleを確認する。モデルカードの推奨実行例がそのまま12 GBに収まる保証ではない。
- **[R10] Unsloth配布 Qwen3.5-9B GGUF**  
  https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/tree/main  
  https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/blob/main/Qwen3.5-9B-Q4_K_M.gguf  
  確認したQ4_K_Mは約5.68 GB。Qwen公式のGGUFとは区別する。公開ファイル取得だけならUnsloth学習環境は不要。取得したrevisionとハッシュを固定する。
- **[R11] 予備：Qwen3-8B 公式GGUF**  
  https://huggingface.co/Qwen/Qwen3-8B-GGUF/tree/main  
  確認したQwen3-8B-Q4_K_M.ggufは約5.03 GB。Qwen3.5との品質同等性を保証するものではない。
- **[R12] 後段の縮小候補：Qwen3.5-4B**  
  https://huggingface.co/Qwen/Qwen3.5-4B  
  https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/tree/main  
  確認したUnsloth配布Qwen3.5-4B-Q4_K_M.ggufは約2.74 GB。初期にダウンロード必須としない。
- **[R13] llama.cppのビルド・Qwen3.5実装**  
  https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md  
  https://github.com/ggml-org/llama.cpp/blob/master/src/models/qwen35.cpp  
  CUDAビルドとモデル実装の一次資料。ソース上の対応、選定バイナリの対応、選定GGUFでの実動作は別々に確認する。

## 人格・記憶

- **[B1] Generative Agents**  
  https://arxiv.org/abs/2304.03442  
  https://github.com/joonspk-research/generative_agents  
  経験、検索、振り返り、計画の参考。公開コードはApache-2.0。町全体を移植せず、必要な責務を借りる。
- **[B2] MemGPT / Letta**  
  https://arxiv.org/abs/2310.08560  
  https://docs.letta.com/concepts/memfs  
  有限contextと外部記憶の設計参考。現行LettaのMemFSと、旧V1 memory blocks等を同じAPIとして扱わない。初版では設計参考に留め、採用時は必要な機能、実行依存、版を確認する。
- **[B3] LongMemEval**  
  https://github.com/xiaowu0162/LongMemEval  
  https://proceedings.iclr.cc/paper_files/paper/2025/hash/d813d324dbf0598bbdc9c8e79740ed01-Abstract-Conference.html  
  長期記憶の評価分類を借りる。リポジトリには新しい版への案内もあるため、評価セットの版を固定する。LLMによる採点を含む構成を、そのまま決定的・完全ローカルな評価とみなさない。
- **[B4] Humanoid Agents**  
  https://github.com/HumanoidAgents/HumanoidAgents  
  https://aclanthology.org/2023.emnlp-demo.15/  
  欲求・感情・関係を予定へ反映する参考。人間の生理モデルの実証ではない。コードApache-2.0。

## 世界・インタラクション

- **[C1] Concordia**  
  https://github.com/google-deepmind/concordia  
  https://github.com/google-deepmind/concordia/blob/main/concordia/components/README.md  
  https://github.com/google-deepmind/concordia/blob/main/CHEATSHEET.md  
  GM、観測、世界状態、在庫などの部品。必要になった段階で小さく採用検証する。既定の外部LLM・埋め込み依存も確認する。コードApache-2.0。自動的に科学的妥当性や情報隔離が保証されるわけではない。
- **[C2] DiscoveryWorld**  
  https://github.com/allenai/discoveryworld  
  https://arxiv.org/abs/2406.06769  
  科学的未知、観測・行動・tickの設計参考。コードApache-2.0、画像素材は別条件。全状態ログを本人の記憶へ混ぜない。
- **[C3] ScienceWorld**  
  https://github.com/allenai/ScienceWorld  
  科学課題・人間用操作の参考。Scala/JVM本体のため初期必須依存にしない。コードApache-2.0。

## 神器と保管

- **[T1] NumPy / SciPy**  
  https://numpy.org/  
  https://scipy.org/  
  数値演算を再実装しない。
- **[T2] JupyterLab / Notebook形式**  
  https://jupyterlab.readthedocs.io/en/stable/getting_started/starting.html  
  https://jupyterlab.readthedocs.io/en/stable/user/notebook.html  
  https://nbformat.readthedocs.io/en/latest/format_description.html  
  人間が同じ計算を再実行するために利用する。
- **[T3] SymPyの文字列解析**  
  https://docs.sympy.org/latest/modules/parsing.html  
  parse_exprのeval利用に注意。初版の計算は登録済み関数・モデルを使う。
- **[T4] pypdf**  
  https://pypdf.readthedocs.io/en/stable/user/extract-text.html  
  本文抽出とOCRの区別。最初は少数の確認済みページから始める。
- **[T5] SQLite FTS5**  
  https://sqlite.org/fts5.html  
  日本語の検索ではtokenizerと短い文字列の制約を確認する。少数資料なら目次・ページ・単純一致で開始できる。
- **[T6] pip download**  
  https://pip.pypa.io/en/stable/cli/pip_download/  
  対象環境向けの配布物を事前に保存する仕組み。OS側の依存は別途明示する。

## 採用しないことと、存在を否定することは違う

上記以外にも、人格、エージェント記憶、LLMゲームの実装はある。この一覧は網羅的な新規性調査ではなく、今回の初期実装へ直結する資料に絞ったもの。

世界初の構成、人格の成立、自我の創発、最小モデルの限界は、この資料調査では証明しない。個人開発としての価値は、共通の道具、追跡できる経験、人間との共同体験、自宅PCでの実用性を完成させることに置く。FPGA/ASICへの移植、新しいモデル学習、最小知能の解明は初期完成に含めない。
