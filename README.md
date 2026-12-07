# 負荷分散アルゴリズムの改善探索

論文を起点に、LLM が負荷分散アルゴリズムの改善案を生成し、Python のベンチマークで評価する実験用リポジトリです。既定の探索対象は `Round Robin, load balancing` です。

準備では Scite で関連論文を検索し、必要に応じて OpenAlex で抄録を補います。OpenAI Responses API で論文を選別し、Python の実装とベンチマークを生成します。探索では、選んだ論文の実装と測定結果をもとに、課題の抽出、改善原則の選択、改善案の生成、実装と測定、失敗分析を繰り返します。

## 実行結果のサンプル

`sample/` には、4本の論文について、ベースラインと計5件の改善案のベンチマークコードと測定結果を収録しています。一部の実験には探索履歴もあります。バーストトラフィックでの比較と、割当先を固定したキュー評価の結果は、[実行結果の README](sample/README.md) を参照してください。

## 実行環境

- Node.js 22 以上と npm
- PATH から `python3` として実行できる Python 3
- 環境変数 `OPENAI_API_KEY`（準備と探索）と `SCITE_API_KEY2`（論文検索を行う準備のみ）

準備と探索は、LLM が生成した Python ベンチマークを子プロセスで実行します。

## セットアップ

リポジトリのルートで実行します。対象技術を変更する場合は、準備・探索で使うエントリーポイントの末尾にある対象技術の定数を編集し、入力データのディレクトリ名も合わせてください。定数名は `tree` では `targetTechnology`、他のモードと準備では `targetTechlonogy` です。

```sh
npm ci --ignore-scripts
npm run build

target_dir='data/Round_Robin,_load_balancing'
mkdir -p "$target_dir/test_sample" "$target_dir/improvement_candidates"
cp sample_data/test_sample/*.json "$target_dir/test_sample/"
cp sample_data/improvement_candidates/principles_flat.json "$target_dir/improvement_candidates/"
```

npm のライフサイクルフックと論文検索コマンドが同じ `prepare` という名前なので、依存関係のインストール時は `--ignore-scripts` を指定します。`data/` とビルド先の `dist/` は Git の管理対象外です。

## 論文とベースラインを準備する

環境変数を設定してから実行します。

```sh
npm run prepare
```

対象技術のディレクトリに、DOI ごとの論文情報、Python 実装、ベンチマークコードと測定結果が保存されます。準備で使うシナリオは高負荷、不均一なサーバー構成、バーストトラフィックの3種類です。DOI に含まれる `/` はディレクトリ名では `_` に置き換わります。

## 改善案を探索する

準備の出力から対象の DOI を選びます。各モードで、論文ディレクトリの `abstract.json` と、対象技術のディレクトリにある `improvement_candidates/principles_flat.json` を使います。

| コマンド | エントリーポイント | 動作 |
| --- | --- | --- |
| `npm run single` | [src/index_single.ts](src/index_single.ts) | LLM が選んだ改善案を順に実装・評価します。探索ループは最大20ステップです。 |
| `npm run single-tree` | [src/index_single_tree.ts](src/index_single_tree.ts) | 同じステップ内の複数候補を並行評価し、選んだ状態を次のステップに引き継ぎます。探索ループは最大50ステップです。 |
| `npm run tree -- <DOI>` | [src/index_tree.ts](src/index_tree.ts) | 独立した状態を持つ枝を作成し、枝を切り替えながら探索します。探索判断は最大100回、ベースラインを含む評価は最大60回です。 |

### 単一の状態を引き継ぐ探索

`single` と `single-tree` は、準備済みの `python/sample.py`、`benchmark/benchmark_burst.py`、`benchmark/benchmark_result_burst.json` を使います。どちらも既定 DOI は `10.1109/ICAACE61206.2024.10549453` です。対象を変更するには、対応するソースファイル末尾の `doi` を編集して再ビルドします。

探索結果は `data/<対象技術>/<DOI>/<タイムスタンプ>/agent/` に保存されます。`history.json` に探索履歴が入り、ステップ番号のディレクトリに生成コードや測定結果の `result.json` などが出力されます。

`single-tree` は探索ループ終了後に、保持している実装を `python/sample.py`、ベンチマークコードと測定結果をそれぞれ `benchmark/benchmark.py` と `benchmark/result.json` に保存します。

### 複数の枝を保持する木探索

`tree` は論文ディレクトリの `benchmark/benchmark_burst.py` をベースラインとして実行します。候補の評価でも同じコードを使い、`LoadBalancer` クラスだけを差し替えます。DOI 引数を省略した場合は `10.48084/etasr.12773` を使います。

LLM は現在の枝、探索木、共有された知見をもとに次の操作を選びます。H で保存済みの状態から枝を作り、I で既存の枝に戻れます。進展のない判断が10回続くと停止します。評価では失敗・拒否・ドロップがなく、完了率が99.9%以上の結果を対象に、平均・p95・p99 の応答時間とアルゴリズム実行時間をスコア化します。

結果は `data/<対象技術>/<DOI>/tree-*/` に保存されます。`tree.json` に枝ごとの状態履歴、探索操作、出所付きの知見、評価結果、検証済みの上位候補が入ります。候補のコードは `candidate-*.py`、各評価の記録は `evaluation-*.json` で確認できます。

## リポジトリ構成

| パス | 内容 |
| --- | --- |
| [src/preparation.ts](src/preparation.ts) | 論文検索、実装生成、ベースラインの測定 |
| [src/api/](src/api/) | Scite と OpenAlex の API 呼び出し |
| [src/llm/](src/llm/)・[src/prompt/](src/prompt/) | OpenAI クライアントと生成・探索用プロンプト |
| [src/prompt/tree.ts](src/prompt/tree.ts) | 木探索の操作選択と候補実装のプロンプト |
| [sample/](sample/) | 保存済みのベンチマークコード、測定結果、探索履歴 |
| [sample_data/](sample_data/) | 実験への入力となる負荷シナリオと改善原則 |
| [doc/flow.md](doc/flow.md) | 探索フローの設計メモ |

実験は上記の準備・探索コマンドから実行します。
