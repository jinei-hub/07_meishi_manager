# 07_meishi_manager — 名刺管理アプリ（Sansan風）

## 概要
名刺を撮影/アップロードすると Claude Vision が氏名・会社・役職・連絡先・住所を
自動抽出し、写真の隣に項目ごとにコピー可能な形で表示するWebアプリ。
登録名刺は一覧・検索・編集・削除でき、CSV / vCard でエクスポートできる。
さらに、登録した相手あての「お礼メール」を3パターンから選んで **Gmail の下書き**として作れる
（作るのは下書きのみ。このアプリから送信することは無い）。

## 技術スタック
- UI: Streamlit（マルチページ）
- 抽出: Anthropic Claude Vision（structured outputs / JSON schema、複数名刺を一度に検出）
- 保存: SQLAlchemy。ローカルは SQLite、クラウドは Neon(PostgreSQL)。`DATABASE_URL` で切替
- 画像: Pillow（+ pillow-heif で HEIC 対応）。**画像はDBにBLOB保存**（クラウドでも消えない）
- 設定: `config.py` が `.env`（ローカル）と `st.secrets`（Streamlit Cloud）を環境変数へ橋渡し
- メール: Gmail API（スコープは `gmail.compose` のみ）。文面はテンプレ、微調整だけ Claude

## ディレクトリ
```
main.py                 エントリ（登録ページ）: streamlit run main.py
config.py               .env / st.secrets を環境変数へ橋渡し
auth.py                 アプリ全体のパスワードロック（全ページ先頭で require_login）
theme.py                会社サイト(dipilot.jp)に寄せた配色・CSS（全ページ先頭で apply_theme）
ocr/extract.py          画像 → 名刺リスト（Claude Vision、複数枚対応）
db/models.py            MeishiCard モデル（image=BLOB）・FIELDS（項目キーと日本語ラベル）
db/session.py           init_db / SessionLocal（SQLite/Postgres両対応）
services/cards.py       CRUD（画像はDBにBLOB保存）
services/export.py      CSV / vCard 生成
services/imaging.py     画像を JPEG bytes に正規化（EXIF補正・縮小・HEIC）
services/mail_log.py    お礼メール下書きの作成履歴（mail_draft_logs）
mail/templates.py       お礼メール3パターンの文面（文言を直すならここ）
mail/compose.py         自由記述の指示を Claude で反映（テンプレの最小編集）
mail/gmail.py           OAuth・EmailMessage 組み立て・下書き作成
mail/ui.py              一覧ページに差し込む UI ブロック（render_mail_section）
tools/gmail_auth.py     初回OAuth（Macで1回だけ実行）→ refresh_token を出力
pages/1_一覧・検索.py    一覧/検索/編集/削除/エクスポート + お礼メール下書き
pages/2_お礼メール履歴.py  下書き作成の履歴（絞り込み・相手ごとの回数）
pages/3_設定.py          APIキー状況・アクセス制限・Gmail接続テスト・件数・使い方
data/                   ローカルSQLite用（meishi.db、gitignore）
DEPLOY.md               クラウド公開手順（Neon + Streamlit Cloud）
```

## クラウド公開
スマホから常時利用するには DEPLOY.md を参照（Neon の PostgreSQL + Streamlit Community Cloud）。
Secrets に `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` / `DATABASE_URL` を設定する。
Gmail を使う場合は `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `GMAIL_REFRESH_TOKEN` も追加。

## セットアップ / 起動
```
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # ANTHROPIC_API_KEY を記入（02_sns_analyser の値を流用可）
./run.sh     # = streamlit run main.py --server.port 8502（8501 は 02 が使う）
```

## 環境変数（.env）
- `ANTHROPIC_API_KEY` … 必須。名刺の読み取りに使用
- `ANTHROPIC_MODEL` … 既定 `claude-opus-4-8`
- `DATABASE_URL` … 既定 `sqlite:///data/meishi.db`
- `APP_PASSWORD` … **クラウドでは必須**。アプリを開くのに要るパスワード。
  未設定だと URL を知る誰でも名刺データを閲覧できる（画面に警告が出続ける）。
- `MAIL_SIGNATURE` … メール署名。**API で作った下書きには Gmail の署名設定は適用されない**
  （Gmail の署名は画面から「作成」したときにブラウザが挿入するもの。2026-09-10 に実機で確認）。
  本文に署名を入れるにはここに設定する。未設定なら署名なし。改行は `\n` で1行に書く。
- `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `GMAIL_REFRESH_TOKEN`
  … 任意。お礼メールの下書き作成に使う。`python3 tools/gmail_auth.py` で取得する。
  未設定でも名刺の登録・一覧・検索は普通に動く（メール機能だけが無効になる）。

## セキュリティ（このリポジトリは公開されている）
- **リポジトリに個人情報を書かない。** 署名の住所・電話は `MAIL_SIGNATURE`、
  パスワードは `APP_PASSWORD` と、すべて環境変数に逃がす。
  `mail/templates.py` の `DEFAULT_SIGNATURE` に載せてよいのは会社サイトに出ている情報だけ。
- **名刺データは取引先の個人情報。** 全ページの先頭で `require_login()` を呼ぶこと。
  ページを追加したら忘れずに入れる（`st.set_page_config` の直後）。
- `auth.py` の突き合わせは必ず bytes で行う。`hmac.compare_digest` は
  非ASCII文字列を受け付けず、日本語のパスワードでクラッシュする。
- **Streamlit Cloud はアプリに Cookie を渡さない**（`st.context.cookies` が常に空。
  2026-09-13 に実測）。そのため Cookie 方式の保持は使えない。
  代わりに URL のクエリ `?k=` に署名付きトークンを載せている（`auth.py`）。
  中身は「有効期限 + APP_PASSWORD による HMAC」だけでパスワードは入らない。
  **このURLを渡した相手は期限内ログインできる**ので、共有端末では保持を外す。
- `APP_PASSWORD` を変えると全端末のログインが即座に無効になる（端末紛失時の対処）。
- **モジュールとページを同時に更新したら、push 後にアプリを Reboot する。**
  Streamlit Cloud はページのファイルを入れ替えても、既に読み込んだモジュール
  （`services/*`, `ocr/*`, `mail/*` など）を古いまま保持することがあり、
  `ImportError` になる（2026-09-13 に2回発生）。Manage app → ⋮ → Reboot app で直る。
- **Streamlit Cloud はスリープ明け等で依存を最新版で入れ直す。** `>=` だけの指定だと
  上流のメジャー変更をそのまま踏む。SQLAlchemy 2.1（2026-09-24）で `postgresql://` の
  既定ドライバが psycopg(v3) に変わり、`ModuleNotFoundError: psycopg` で落ちた
  （2026-09-26）。`db/session.py` でドライバを `postgresql+psycopg2://` に明示した。
- **再発防止: 依存は全部 `==` で固定している**（`requirements.txt` は pip freeze、
  Python 3.14 で解決）。`>=` に戻さないこと。更新の流れ:
  1. Dependabot が毎週月曜に1本の PR にまとめて出す（`.github/dependabot.yml`）
  2. PR で `.github/workflows/smoke.yml` が `tests/smoke_test.py` を実行
     （Postgres ドライバ解決・全モジュール import・全ページを AppTest で1回実行。外部接続なし）
  3. 緑なら Merge → アプリを Reboot。赤なら Merge しない（本番は古い固定のまま動き続ける）
  ページやモジュールを足したら `tests/smoke_test.py` の import 一覧にも足す（ページは自動で拾う）。
- **Reboot は修正を適用する操作ではなく、依存を入れ直す操作。** GitHub の現在の内容で
  ビルドし直すだけなので、未 push のまま押しても何も変わらない。むしろ `>=` 指定のままだと
  Reboot のたびにその時点の最新版を踏む（上の SQLAlchemy の事故と同じ経路）。
  依存を固定したコミット（`136a9a1`、2026-09-26）は push されておらず、本番は `>=` のまま
  動いていた（2026-10-06 に発覚。約10日間、再発防止が効いていなかった）。
  **Reboot の前に `git rev-list --count origin/main..HEAD` が 0 か確かめる。**
- Streamlit Cloud を private リポジトリで動かすには GitHub の `repo` スコープが要る。
  承認していない状態で private にすると clone に失敗してアプリが落ちる（2026-09-08 に発生）。
- **`.streamlit/config.toml` に `port` を書かないこと。** 配色（`[theme]`）を
  クラウドへ届けるためこのファイルはコミットするが、`port = 8502` を入れると
  クラウドがそのポートで起動してヘルスチェックに失敗し
  `Oh no. Error running app.` になる（2026-09-09 に発生）。
  ローカルは `./run.sh` を使う（ポート指定入りの起動スクリプト）。

## 設計メモ / 規約
- 抽出項目（追加時はここを直す）: `db/models.py` の `FIELDS` が唯一の定義源。
  UI表示・CSVヘッダ・編集フォームはすべて `FIELDS` を参照する。
- Claude呼び出しは `02_sns_analyser/analysis/report.py` のパターンを踏襲
  （`thinking=adaptive` / `output_config` の json_schema / 例外別ハンドリング）。
- 読み取れない項目は空文字 `""`。値の捏造は system プロンプトで禁止。
- **`st.camera_input`（ブラウザ内蔵カメラ）は使わない。** 解像度が低い・ピントを
  合わせられない・既定が内カメラ・小さな枠でしか見えない、のどれも Streamlit から
  制御できず、名刺の文字が潰れる（2026-09-13 に実機で確認して撤去）。
- **代わりに `camera.py` の `use_rear_camera()` で端末のカメラを直接開く。**
  `file_uploader` の `<input type="file">` に `capture="environment"` を JS で付けると、
  タップした瞬間に外カメラが全画面で起動する（1タップ・フル画質・ピント合わせ可）。
  対象は**ラベルに `CAMERA_MARKER` を含む uploader だけ**。もう一方は写真アプリから
  選べるよう `capture` を明示的に外す。Streamlit は再描画で DOM を作り直すため
  MutationObserver で付け直し続けている。
- **送信サイズは「Claude が見るサイズ」ちょうどに合わせる。** `services/imaging.py` の
  `resized_size()` は公式の reference implementation をそのまま実装したもの
  （辺の上限と視覚トークン上限 `ceil(w/28)*ceil(h/28)` の両方を満たす最大サイズ）。
  写真ではトークン上限が先に効くので、4:3 なら 2576px ではなく約 2212x1659 になる。
  **ここを合わせないと、返ってくる bbox の座標が縮小後基準になってズレる。**
- **複数枚を1枚の写真で撮っても、名刺ごとに切り出して保存する。** 読み取りと同時に
  各名刺の `bbox` を返させ（`ocr/extract.py`）、`crop_bbox()` で切り出す。
  API の呼び出しは増えない（同じリクエストに座標が乗るだけ）。
  座標は**絶対ピクセルで要求する**こと。公式に「正規化座標はうまく動かない」と
  明記されている（2026-09-13 に確認）。切り出しに失敗したら写真全体にフォールバックする。
- **読み取りが返す四隅（`quad`）は「当たり」としか扱わない。** そのまま切ると机が残り、
  反対側が欠ける（2026-10-12 に実機で発生）。4点がそれぞれ数%ずれ、しかもバラバラに
  ずれるため、残った傾きは軸に平行な枠では取れない。`services/imaging.py` の
  `_refined_corners()` が「紙の外まで広めに起こす → 四辺を25点ずつなぞって紙と机の
  明るさの境目を拾う → 直線に当てはめる → 交点を四隅にする」で四隅を引き直す。
  合成画像での実測で、寸法誤差は平均3.4%→0.2%（`tests/smoke_test.py` が固定）。
  - **効かない場面では必ず読み取りの四隅に戻すこと。** 白い机に白い名刺、隣の名刺と
    くっついている、縁を探した結果が見積りから大きく外れた、のいずれも「何もしない」が
    正解。無理に吸着させると大きく外す方向に壊れる。
  - **1枚の写真に複数枚並べても切り分ける。** 中央の紙とつながった領域だけを残す
    （`_card_region()`）。写真の外は「紙ではない」として探す。合成だけで済ませず、実写の
    画素で確かめること（2026-11-01 に合成の想定外で不合格だった）。
  - 縁をなぞるのは**外側から内側へ**走査する。内側の印刷や罫線の方がコントラストが
    強いことがあり、「一番強い段差」を採ると縁より内側で切ってしまう。
  - **紙と机は色味で見分け、だめなら明るさに落ちる。** 影は明るさを変えても色味は
    あまり変えないので、明るさの閾値だけだと影の中の紙を机と誤認する（2026-10-23 の
    実写で発生）。判定は「机の色から遠い＝紙」。「紙の色に近い＝紙」にすると端の色帯を
    切り落とす。四隅が1割以上大きいこともあるので、内側は `_REFINE_INNER` まで探す。
- **名刺の向きは四隅の順序に頼らず `text_up` で決める。** 横倒しの名刺で左上を取り違え
  たまま保存された（2026-10-23）。順序は `_orient_quad()` が並べ直す。
- **裏面にも情報がある名刺は、表と裏を1回のリクエストで読む。** `extract_cards(...,
  back_image_bytes=...)` で「画像1: 表面 / 画像2: 裏面」とラベルを付けて2枚送り、
  1人分に統合させる（両面に同じ項目があれば日本語表記を優先）。裏面の位置は `back_bbox`。
  API 呼び出しは増えないが、画像1枚分の入力トークンが増える（裏面を撮ったときだけ）。
  裏面は**表・裏とも名刺1枚ずつ**の前提。複数枚だと組み合わせを取り違えるので画面で警告する。
- **保存画像は表の下に裏を縦に並べた1枚にする**（`stack_vertical()`）。DB の画像列が
  1つしかなく、Alembic 未導入で列を足せないため。スマホは縦スクロールなので縦並び。
- JPEG は `quality=92, subsampling=0`。強い圧縮は文字を潰すと公式ドキュメントも警告している。
- 低解像度（長辺1200px未満）の画像は、読み取る前に画面で警告する。

### 見た目（theme.py / .streamlit/config.toml）
- 配色は会社サイトの実測値。出典は `dipilot-wp/dipilot-theme/assets/css/main.css` の `:root`
  （`--dp-blue #008afc` / `--dp-navy #1a2b4a` / `--dp-text #324158` / `--dp-bg #f5f5f5`）。
- **和文に明朝を使わない。** 本家も欧文だけ Cormorant Garamond で、和文は端末標準の
  ゴシック（和文 Web フォントは数MBで初期表示が遅くなるため）。同じ判断を踏襲する。
- 大枠の色は `config.toml` の `[theme]`、そこで届かない部分（見出し色・タイトル下の
  罫線・サイドバーの選択表示）だけ `theme.py` の CSS で補う。

### お礼メール（mail/）
- **送信は絶対にしない**。担保は4層:
  1. スコープは `gmail.compose` のみ（`gmail.send` を要求しない）
  2. `mail/` に `drafts().send` / `messages().send` を書かない。
     レビュー基準: `grep -rn "messages()\.send\|drafts()\.send" mail/` のヒットが
     **`mail/gmail.py` 冒頭の説明コメント2行だけ**であること（実行コードは0件）
  3. UI のボタンラベルに「送信」の語を使わない
  4. 実際の送信は人が Gmail で下書きを開いて自分で押す
- 文面の定義源は `mail/templates.py` の `PATTERNS`。文言・署名を直すならこのファイルだけ。
  UI（パターン固有の入力欄）は `PATTERNS[*]["inputs"]` を読んで自動で組み立てる。
- **自由記述が空なら Claude を呼ばない**（コスト・レイテンシ・「指示していないのに
  文面が変わる」事故の防止）。テンプレだけで完結して成立させること。
- `mail/compose.py` は「ゼロから書かせる」のではなく「最小限の編集」。
  日付・金額・約束事は指示に明記されたものだけを書かせ、署名は一字一句保持させる。
- 生成結果は必ず編集可能なプレビューに入れ、**そこの現在値**を下書きにする（承認ゲート）。
- google 系ライブラリは**関数内 import**。トップレベルにすると未インストール環境で
  ページ全体が落ちる（`ocr/extract.py` の anthropic と同じ理由）。
- `mail_draft_logs` は新テーブルなので `create_all()` で自動作成される。
  Alembic 未導入のため、**既存テーブルへの列追加はできない**（手動 ALTER が必要）。
  項目を足したくなったら新テーブルを切る方が安全。
- `st.expander` ではなく `st.toggle` で開閉する（expander の開閉状態は再実行をまたいで
  保持されるとは限らず、生成したプレビューが勝手に畳まれるため）。

## 注意
- Vision 呼び出しは1名刺=1リクエストで API コストが発生する。
- **`ANTHROPIC_API_KEY` は失効する。** 2026-12-03 に `02_sns_analyser` から流用していた
  キーが 401 `invalid x-api-key` になり、本番で読み取りが全滅した（3プロジェクトが同じ
  キーを共有していたので同時に止まる）。設定ページの **「🔌 Claude 接続テスト」**
  （`ocr/extract.py` の `check_key()`）で切り分ける。緑の「設定済み」は値があることしか
  言わないので、失効を見抜けない。キーの差し替え先はクラウドなら Settings → Secrets、
  手元なら `.env`。**エラー文は必ず両方の置き場所を書く**（`KEY_LOCATION`）。
- **OAuth 同意画面が「外部 + テスト」だと refresh_token が7日で失効する。**
  「内部」または「本番環境に公開」にしておくこと。失効時は設定ページの
  「🔌 Gmail 接続テスト」で検知できる。
- ローカルSQLite前提。複数PC共有は将来課題（Google Drive同期等、ROADMAP参照）。
