# kirinuki-factory

切り抜きチャンネルを「調べて → 選んで → 編集して → 出す」まで自動で回すシステム。

1. **エッセンス抽出** — 既存の切り抜きチャンネルを数値で調べ、伸びる型を取り出す（[research/ESSENCE.md](research/ESSENCE.md)）
2. **場面の検出** — 元動画から、笑い・リプレイ・コメント・題材をもとに「切り抜くべき場面」を見つける
3. **企画** — 全アーカイブを横断した「〇〇集」、1 本の話、ショートを計画する
4. **編集** — カット、無音詰め、フルテロップ、オチ先出し、タイトルカード、サムネイルを自動生成
5. **パッケージ** — タイトル、出典つき概要欄、チャプター、タグ
6. **公開** — チャンネルごとに投稿時刻を割り当てて投稿（既定は非公開。設定で予約公開に切り替え）
7. **チャンネル量産** — 1 つの配信者から、切り口も見た目も違うチャンネル設定をまとめて生成

最初の対象は **雷獣**。`configs/channels/` に 8 チャンネル分の設定が入っている。

## すぐ試す（元動画なしで全工程が動くデモ）

```bash
sudo apt-get install -y ffmpeg open-jtalk open-jtalk-mecab-naist-jdic hts-voice-nitech-jp-atr503-m001
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/kirinuki demo
```

合成音声で作った架空のトーク番組 4 本から、テーマ集・単発・ショートを 1 本ずつ作る。
出力は `work/demo/out/demo-moshi/<番号>/` の `video.mp4`, `thumbnail.jpg`, `meta.json`。

## 雷獣で動かす

```bash
kirinuki sources                      # 許諾の状態を確認
kirinuki channels list                # 用意済みのチャンネル
kirinuki sync raiju --fetch 5         # 新着を取得 → 文字起こし → 場面を検出
kirinuki sync raiju --only <動画ID>   # 新着順ではなく、選んだ動画だけを取得（複数指定可）
kirinuki moments                      # 検出した場面を点数順に見る
kirinuki run raiju-shu --no-sync      # 企画 → レンダリング
kirinuki upload raiju-shu             # 予約時刻を決めて、投稿内容を確認（ドライラン）
kirinuki upload raiju-shu --execute   # 実際に投稿
kirinuki run-all                      # 全チャンネルを 1 回まわす（cron 用）
```

手元にある動画ファイルから作る（YouTube から取得できない環境向け）:

```bash
uv pip install --python .venv/bin/python -e ".[whisper]"
kirinuki import-local raiju 元動画.mp4 --id <YouTubeの動画ID> --title "元動画の題名"
```

`--id` に YouTube の動画 ID を渡すと、概要欄の出典 URL がその動画を指す。字幕ファイルがなければ
faster-whisper で音声から起こす（CPU 4 コアの `small` モデルで実時間の約 5 倍速）。
この経路では YouTube の自動字幕の `[笑い]`、最もリプレイされた箇所、コメントが使えない。
笑いは、書き起こしが笑い声だけになった行（「あははは」）から拾う。

伸びている切り抜きチャンネルを追う（前回からの増加と、タイトルの型・長さ別の中央値）:

```bash
kirinuki research watch @raiju_sokanzu
```

チャンネルを増やす:

```bash
kirinuki channels propose --source raiju --n 12 --write
```

## 人がやること

YouTube 側に API がないもの、判断が要るものだけが残る。

| いつ | やること |
|---|---|
| 最初に 1 回 | Google Cloud で YouTube Data API v3 と YouTube Analytics API を有効にし、OAuth クライアント（デスクトップ アプリ）の JSON を `secrets/client_secret.json` に置く |
| チャンネルごとに 1 回 | YouTube でチャンネルを作る（名前と概要は `configs/channels/<id>.yaml` にある）。電話番号認証。`kirinuki auth <id>` で認可 |
| 元動画の取得 | データセンターの IP からは YouTube が匿名ダウンロードを拒否する。自宅回線で動かすか、`KIRINUKI_COOKIES` に cookies.txt のパスを、または `KIRINUKI_COOKIES_TXT` にその中身（そのまま、または base64）を渡す。改行が空白に置き換わった値も読める。ダウンロードを YouTube に断られたら（403、429、bot 確認、cookies の失効）、その回の `sync` は 1 本目で止まり、次の動画は試さない。動画は未取得のまま残るので、原因を直してからもう一度 `sync` する。動画どうしの間隔は `KIRINUKI_FETCH_PAUSE`（秒、既定 20）、1 本の上限時間は `KIRINUKI_FETCH_TIMEOUT`（秒、既定 5400）。YouTube の JavaScript チャレンジを解く yt-dlp-ejs と deno は依存関係として venv に入る |
| 任意 | LLM を使う場合は `KIRINUKI_LLM_BASE_URL`, `KIRINUKI_LLM_API_KEY`, `KIRINUKI_LLM_MODEL`（OpenAI 互換）。なくても動く |
| 収益化の前 | `kirinuki monetization <id>` が「要対応」を出したら、配信者に連絡する（下記） |

## 許諾と収益化

`configs/sources.yaml` に、配信者ごとの許諾の状態と根拠を記録する。
状態が切り抜き可でない配信者の動画は、企画もレンダリングも投稿もできない。

雷獣は `open_until_monetization`:

- 収益化するまでは連絡なしで切り抜いてよい
- 収益化を申請する前に雷獣へ連絡し、条件を確認する（既存の切り抜きチャンネルは収益を折半している）
- チャンネル設定で `youtube.monetized: true` にすると、`sources.yaml` の
  `allow_monetized_upload: true`（合意を得た記録）が入るまで投稿が止まる
- `kirinuki monetization <id>` は登録者と総再生時間から収益化条件までの進み具合を出し、
  70% を超えたら連絡を促す

この運用の根拠は [research/ESSENCE.md](research/ESSENCE.md) の 6 章。雷獣がまとめたガイドラインのページは
見つからなかったので、配信者側の告知が変わったら `sources.yaml` を更新すること。

## 量産しても同じ動画にならない仕組み

YouTube は「再利用されたコンテンツ」「量産型のコンテンツ」を収益化の対象外にしている。
視聴者にとっても、同じ場面が並ぶチャンネルは登録する理由がない。そのため:

- 1 つの場面は、**全チャンネルを通して長尺 1 本にしか使わない**（`max_reuse_of_moment`）
- チャンネルごとに切り口（テーマ集 / 出演者特化 / リプレイ上位 / 1 本要約 / 天才エピソード / ショート専門）、
  フォント、配色、サムネイルの構図、投稿時刻が違う
- すべての動画にテロップ、構成の組み替え、オチ先出し、チャプターのうち 2 つ以上の加工が入る。
  満たさないものは `blocked` になり投稿されない
- 概要欄には元動画の題名と開始時刻つき URL を必ず全件載せる
- 公開直後の元動画、メンバー限定、案件動画は切り抜かない
- チャンネル名に「公式」は使えない

## 場面の選び方

1 秒ごとに次の信号を足し合わせ、山になったところを場面の候補にする（重みは `configs/playbook.yaml`）。

| 信号 | 出どころ |
|---|---|
| 笑い・拍手 | 自動字幕の `[笑い]` `[拍手]` |
| 音量の山 | 音声の RMS（周囲との差） |
| 最もリプレイされた箇所 | YouTube のヒートマップ |
| コメントのタイムスタンプ | 高評価数で重みづけ |
| 題材 | 配信者ごとの強い話題（雷獣なら灘・東大・模試…） |
| 題材についての数字 | 「模試で 198 点」のように題材の近くで出た点数・順位。題材のない数字は弱く加点 |
| 掛け合い | 短い発話の往復 |
| 減点 | 伸びない話題（歌、他人の作品の話） |

場面は「前フリの最初の発話」から「笑いが収まった直後」までに切りそろえる。

タイトルはチャンネルごとに `title_style` で選ぶ。`hook_bracket` は「【オチの一言】テーマ名」、
`narrative` は「東大プレの物理で1240人中4位。〇〇の天才集」のように数字の出た発言を先頭に置き、
サムネイルも上段に事実・下段に反応の 2 段になる（出演者特化と天才エピソードのチャンネルの既定）。
LLM を設定すると、場面の要約・オチの一言・炎上しそうな発言の除外・タイトル案・字幕の誤字直しが加わる。

## 解説カット（元映像をワイプにして図を出す）

「ここは図があったほうが分かる」という箇所で、コードで描いた解説の画面を全面に出し、
元映像は右上のワイプに縮めてそのまま流す。音声とテロップは止めない。
チャンネル設定の `explainers: true` で有効になる（出演者特化・天才エピソード・1 本要約の既定）。
ショートと冒頭のオチ先出しには入れない。

| 種類 | 出る条件 | 画面 |
|---|---|---|
| `score` | 「200点中198点」「198点（200点満点）」 | 点数のカウントアップ、満点までのバー、得点率 |
| `deviation` | 「偏差値82.5」 | 正規分布の上を動くマーカー、上位何 %（正規分布とした場合の目安と注記） |
| `rank` | 「1240人中4位」 | 順位のカウントアップ、全体のなかの位置 |
| `term` | `sources.yaml` の `explain_terms` にある語が最初に出たとき | 用語と 1〜2 文の説明 |
| `compare` `timeline` | LLM を設定したときの提案 | 棒の比較、経緯の年表 |
| `media` | 人が `kirinuki explain` で指定 | 別で作った画像・動画（画像生成 AI の絵など）を全面に表示 |

- 図に出す数字は**その場面で実際に話された数字だけ**。LLM の提案も、数字がすべて発話にあるものしか採らない。
  話されていない説明（「理三とは」など）は、人が `explain_terms` に書いた文だけを使う。
- 事実の発話で始まり、次の笑い・リアクションの 0.3 秒前までに全画面へ戻す。反応の顔は隠さない。
- 1 つの場面の半分まで、解説どうしは 12 秒以上あける（`configs/playbook.yaml`）。

```bash
kirinuki explain 12                       # 計画 #12 に入る解説カットの一覧
kirinuki explain 12 --remove 2            # 2 番を外す
kirinuki explain 12 --media art/risan.png --segment 3 --at 8 --seconds 6 --caption "理三の定員は約100人"
kirinuki render 12                        # 作り直す
```

## 構成

```
research/          調査（対象一覧、収集データ、集計、ESSENCE.md）
configs/           sources.yaml（許諾）, playbook.yaml（重み）, channels/*.yaml（各チャンネル）
kirinuki/
  research/        一覧の収集と集計
  ingest.py        新着の発見、動画・字幕・コメント・ヒートマップの取得
  transcript.py    字幕 → 発話（json3 / vtt / JSON / faster-whisper）
  signals.py       1 秒ごとの信号
  moments.py       場面の検出と前後の切りそろえ
  planner.py       テーマ集・単発・ショートの計画
  telop.py         テロップ（ASS）
  explain.py       解説カットを入れる箇所と内容の決定（話された数字の照合）
  motion.py        解説カットの描画（Pillow のフレームを ffmpeg へ）
  graphics.py      サムネイル、タイトルカード
  render.py        ffmpeg でのカット・無音詰め・結合
  packaging.py     タイトル、概要欄、チャプター、タグ
  policy.py        許諾・出典・加工の検査
  publish.py       予約、YouTube 投稿、クォータ、収益化の監視
  factory.py       チャンネル設定の量産
  pipeline.py      全体の進行（SQLite に状態を持ち、途中から再開できる）
  demo.py          デモ用の合成トーク番組
```

## 開発

```bash
.venv/bin/ruff check .
.venv/bin/pytest            # 合成素材での全工程テストを含む（約 1 分半）
```

## 知っておくべき制約

- **YouTube のチャンネル作成は自動化できない。** チャンネルごとに手作業の作成と 1 回の認可が要る。
- **API の上限。** 投稿 1 本で 1,650 ユニット、既定の上限は 1 日 10,000 ユニット（約 6 本）。
  上限を超える投稿は止まる。チャンネル数を増やすなら上限の引き上げ申請か、プロジェクトの分割が要る。
- **LLM なしのタイトルは機械的。** オチの一言をそのまま【】に入れる。人が付ける「【灘ゆえに】」のような
  切れ味は LLM を設定したときに近づく。
- **解説カットは話された数字の図解まで。** 背景知識の説明は `explain_terms` に人が書いた文か、
  人が用意した画像・動画を `kirinuki explain --media` で入れる。画像や動画そのものの生成はしない。
  偏差値から出す「上位何 %」は正規分布を仮定した目安で、画面にもそう注記している。
- **誰が話しているかは判定していない。** 出演者の判定は、発話に名前が出てくるかどうかで行う。
- **既定は非公開で投稿。** 人が YouTube Studio で確認して公開する（推奨の公開時刻は
  `upload_manifest.json` に出る）。チャンネル設定の `youtube.privacy` を `public` にすると、
  予約投稿になり、その時刻に自動で公開される。
