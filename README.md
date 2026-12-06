# 負荷分散アルゴリズムの改善探索

論文を起点に、LLM が負荷分散アルゴリズムの改善案を生成し、Python のベンチマークで評価する実験用リポジトリです。既定の探索対象は `Round Robin, load balancing` です。

準備では Scite で関連論文を検索し、必要に応じて OpenAlex で抄録を補います。OpenAI Responses API で論文を選別し、Python の実装とベンチマークを生成します。探索では、選んだ論文の実装と測定結果をもとに、課題の抽出、改善原則の選択、改善案の生成、実装と測定、失敗分析を繰り返します。

## 実行結果のサンプル

`sample/` には、SDN とクラウドの負荷分散を扱う2本の論文について、ベースラインと計3件の改善案のベンチマークコード、測定結果、探索履歴を収録しています。バーストトラフィックでの比較と、割当先を固定したキュー評価の結果は、[実行結果の README](sample/README.md) を参照してください。

## 実行環境

- Node.js 22 以上と npm
- PATH から `python3` として実行できる Python 3
- 環境変数 `OPENAI_API_KEY`（準備と探索）と `SCITE_API_KEY2`（論文検索を行う準備のみ）

準備と探索は、LLM が生成した Python ベンチマークを子プロセスで実行します。

## セットアップ

リポジトリのルートで実行します。対象技術を変更する場合は、使うエントリーポイントの末尾にある `targetTechlonogy` を編集し、入力データのディレクトリ名も合わせてください。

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

準備の出力から、`abstract.json`、`python/sample.py`、`benchmark/benchmark_burst.py`、`benchmark/benchmark_result_burst.json` が揃った DOI を選びます。使うモードに対応するソースファイル末尾の `doi` を設定し、`npm run build` で再ビルドしてから探索コマンドを実行します。現在の既定 DOI は `single` が `10.1109/ICAACE61206.2024.10549453`、`single-tree` が `10.3745/jips.2013.9.3.379` です。

| コマンド | エントリーポイント | 動作 |
| --- | --- | --- |
| `npm run single` | [src/index_single.ts](src/index_single.ts) | LLM が選んだ改善案を順に実装・評価します。探索ループは最大20ステップです。 |
| `npm run single-tree` | [src/index_single_tree.ts](src/index_single_tree.ts) | 複数の改善案を並行評価し、測定値から算出したスコアで候補を選びます。探索ループは最大30ステップです。 |

`single-tree` の候補評価では、失敗・拒否・ドロップがなく、完了率が99.9%以上の候補を対象に、平均・p95・p99 の応答時間とアルゴリズム実行時間をスコア化します。

どちらのモードもバーストトラフィックの測定結果をベースラインに使います。探索結果は `data/<対象技術>/<DOI>/<タイムスタンプ>/agent/` に保存されます。`history.json` に探索履歴が入り、ステップ番号のディレクトリに生成コードや測定結果の `result.json` などが出力されます。

`single-tree` は探索ループ終了後に、保持している実装を `python/sample.py`、ベンチマークコードと測定結果をそれぞれ `benchmark/benchmark.py` と `benchmark/result.json` に保存します。

## リポジトリ構成

| パス | 内容 |
| --- | --- |
| [src/preparation.ts](src/preparation.ts) | 論文検索、実装生成、ベースラインの測定 |
| [src/api/](src/api/) | Scite と OpenAlex の API 呼び出し |
| [src/llm/](src/llm/)・[src/prompt/](src/prompt/) | OpenAI クライアントと生成・探索用プロンプト |
| [sample/](sample/) | 保存済みのベンチマークコード、測定結果、探索履歴 |
| [sample_data/](sample_data/) | 実験への入力となる負荷シナリオと改善原則 |
| [doc/flow.md](doc/flow.md) | 探索フローの設計メモ |

`npm start` が参照する [src/index.ts](src/index.ts) は設定定数のみのため、実験には上記の準備・探索コマンドを使います。
