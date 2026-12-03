"""
名刺画像を Claude Vision に渡し、氏名・会社・役職・連絡先・住所を
構造化JSON(structured outputs)で確実に抽出する。

02_sns_analyser/analysis/report.py の呼び出し・例外ハンドリングを踏襲。
読み取れない項目は空文字 "" を返させ、値の捏造は禁止する。
"""

from __future__ import annotations

import base64
import json
import os

DEFAULT_MODEL = "claude-opus-4-8"

SYSTEM_PROMPT = (
    "あなたは日本語で対応する名刺OCR・情報抽出の専門家です。"
    "1枚の画像を渡されます。画像には名刺が1枚以上写っている可能性があります。"
    "写っている名刺を1枚ずつ検出し、それぞれを cards 配列の要素として、"
    "指定スキーマの各項目に振り分けてください。名刺がN枚あれば配列の長さもNにすること。"
    "各名刺で、画像から読み取れない・判読できない項目は必ず空文字 \"\" にすること。"
    "推測や補完で値を捏造してはいけません。"
    "電話・FAX・携帯は区別が付く場合のみ振り分け、不明なものは phone に入れること。"
    "郵便番号は数字とハイフンのみ（例: 123-4567）にし、それ以外の住所は address に入れること。"
    "名刺が1枚も無い場合は cards を空配列にすること。"
    "さらに各名刺について、その名刺が画像のどこにあるかを bbox に入れること。"
    "bbox は渡された画像の**ピクセル座標**で、左上が原点(0,0)、"
    "x は右へ、y は下へ増える。x1,y1 が左上の角、x2,y2 が右下の角。"
    "名刺の紙の外周にぴったり合わせ、他の名刺や背景を含めないこと。"
    "名刺が1枚だけの場合もその1枚の外周を返すこと。"
    "加えて quad に名刺の四隅を入れること。bbox と違い軸に平行な矩形ではなく、"
    "傾いて写っていても紙の実際の角（カドの点）を指すこと。"
    "順序は必ず 左上→右上→右下→左下。"
    "ここでの『左上』は、その名刺の文字が正しく読める向きに見たときの左上とすること"
    "（名刺が横倒しや上下逆に写っていても、文字が正立する向きを基準にする）。"
    "紙の角が画像の外にはみ出している場合は、はみ出した先の角の位置を推定して返すこと。"
    "さらに text_up に、名刺の文字の上側が渡された画像のどちらを向いているかを入れること。"
    "文字がそのまま読めるなら top、右に90度倒れていて上側が画像の右を向くなら right、"
    "上下逆なら bottom、上側が画像の左を向くなら left。"
    "縦書きの名刺も、1文字1文字の上側を基準にすること。"
)

_CARD_PROPS = {
    "name":        {"type": "string", "description": "氏名（フルネーム）"},
    "company":     {"type": "string", "description": "会社名・組織名"},
    "department":  {"type": "string", "description": "部署名"},
    "title":       {"type": "string", "description": "役職・肩書き"},
    "phone":       {"type": "string", "description": "固定電話番号"},
    "fax":         {"type": "string", "description": "FAX番号"},
    "mobile":      {"type": "string", "description": "携帯電話番号"},
    "email":       {"type": "string", "description": "メールアドレス"},
    "website":     {"type": "string", "description": "ウェブサイトURL"},
    "postal_code": {"type": "string", "description": "郵便番号（123-4567形式）"},
    "address":     {"type": "string", "description": "住所"},
}
_CARD_KEYS = list(_CARD_PROPS.keys())

# 名刺の位置。複数枚を1枚の写真で撮ったとき、1枚ずつ切り出して保存するために使う。
# 公式ドキュメントの指示どおり「正規化」ではなく絶対ピクセル座標で返させる
# （正規化座標はうまく動かないと明記されている。2026-09-13 に確認）。
_BBOX_PROP = {
    "type": "object",
    "description": "この名刺の外接矩形（渡された画像のピクセル座標）",
    "properties": {
        "x1": {"type": "integer", "description": "左上の x"},
        "y1": {"type": "integer", "description": "左上の y"},
        "x2": {"type": "integer", "description": "右下の x"},
        "y2": {"type": "integer", "description": "右下の y"},
    },
    "required": ["x1", "y1", "x2", "y2"],
    "additionalProperties": False,
}

# 名刺の四隅。bbox が軸平行の矩形なのに対し、こちらは傾いた紙の角そのもの。
# 台形補正（services/imaging.py の crop_quad）で正面から見た長方形に起こすのに使う。
# 「左上」を文字が正立する向きで返させているので、横倒しに撮った名刺も
# 補正と同時に正しい向きになる。
_POINT_PROP = {
    "type": "object",
    "properties": {
        "x": {"type": "integer", "description": "x 座標（左が0、右へ増える）"},
        "y": {"type": "integer", "description": "y 座標（上が0、下へ増える）"},
    },
    "required": ["x", "y"],
    "additionalProperties": False,
}
# minItems/maxItems は structured outputs(json_schema) では使えない。
# 書くとスキーマ検証で弾かれうるので、個数の制約は description で伝え、
# 実際の個数は crop_quad 側で確かめる（4点でなければ bbox に落ちる）。
_QUAD_PROP = {
    "type": "array",
    "description": ("名刺の四隅。必ず4点を、左上→右上→右下→左下の順で返すこと"
                    "（文字が正立する向きを基準）"),
    "items": _POINT_PROP,
}

# 文字の上側が写真のどちらか。quad の順序だけに頼ると、横倒しの名刺で左上を
# 取り違えたまま保存される（2026-10-23 に実機で発生）ので別の項目で答えさせ、
# 順序は services/imaging.py の _orient_quad が決め直す。
_TEXT_UP_PROP = {
    "type": "string",
    "enum": ["top", "right", "bottom", "left"],
    "description": "名刺の文字の上側が、画像のどちらを向いているか",
}

# 構造化出力スキーマ（additionalProperties:false 必須）: 複数名刺に対応
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "cards": {
            "type": "array",
            "description": "検出した名刺（画像内の枚数分）",
            "items": {
                "type": "object",
                "properties": {**_CARD_PROPS, "bbox": _BBOX_PROP, "quad": _QUAD_PROP,
                               "text_up": _TEXT_UP_PROP},
                "required": _CARD_KEYS + ["bbox", "quad", "text_up"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["cards"],
    "additionalProperties": False,
}


# APIキーの置き場所は環境で違う。片方だけ案内すると、クラウドで動かしているのに
# 手元の .env を探して迷うことになる（2026-12-03 に実際に起きた）。必ず両方を書く。
KEY_LOCATION = (
    "クラウドなら Streamlit Cloud の Settings → Secrets、"
    "手元の Mac なら .env の ANTHROPIC_API_KEY を確認してください。"
)
KEY_DEAD = (
    "APIキーが無効です（認証エラー）。キーが失効または削除された可能性があります。"
    "console.anthropic.com で新しいキーを発行し、" + KEY_LOCATION
)


def current_model() -> str:
    """実際に使うモデル名。画像サイズの上限を合わせるために外から参照する。"""
    return os.getenv("ANTHROPIC_MODEL", DEFAULT_MODEL)


# 表と裏を1回で読むときの指示。複数画像は短いラベルで区切ると取り違えにくい
# （公式ドキュメントの推奨。2026-09-13 に確認）。
BACK_INSTRUCTION = (
    "画像1と画像2は同じ名刺の表面と裏面です。両面の情報を1人分にまとめ、"
    "cards には1件だけ返してください。"
    "表面にしかない項目・裏面にしかない項目の両方を埋めること。"
    "同じ項目が両面にあって表記が違う場合（日本語と英語など）は日本語表記を採用すること。"
    "bbox は画像1（表面）での名刺の位置、back_bbox は画像2（裏面）での名刺の位置を、"
    "それぞれの画像自身のピクセル座標で返すこと。"
    "quad / back_quad も同様に、それぞれの画像での四隅を返すこと。"
    "text_up / back_text_up も、それぞれの画像での文字の向きを返すこと。"
)


def _schema(with_back: bool) -> dict:
    """裏面ありのときだけ back_bbox を足したスキーマを返す。"""
    if not with_back:
        return EXTRACT_SCHEMA
    cards = EXTRACT_SCHEMA["properties"]["cards"]
    item = cards["items"]
    return {
        **EXTRACT_SCHEMA,
        "properties": {"cards": {**cards, "items": {
            **item,
            "properties": {**item["properties"],
                           "back_bbox": _BBOX_PROP, "back_quad": _QUAD_PROP,
                           "back_text_up": _TEXT_UP_PROP},
            "required": item["required"] + ["back_bbox", "back_quad", "back_text_up"],
        }}},
    }


class ExtractError(Exception):
    """抽出の失敗（UI へ分かりやすく伝える用）。"""


def check_key() -> str:
    """APIキーが実際に通るか確かめ、使うモデル名を返す。駄目なら ExtractError。

    設定ページの接続テスト用。「設定済み」の表示は環境変数があるかを見ているだけで、
    キーが失効していても緑のまま出る。そのため読み取りを押して初めて気付くことになり、
    しかもエラーがアプリ側の不具合に見える（2026-12-03 に実際に起きた）。
    モデル情報の取得は画像を送らないので、ほぼ費用をかけずに確かめられる。
    """
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise ExtractError("ANTHROPIC_API_KEY が未設定です。" + KEY_LOCATION)

    try:
        import anthropic
    except ImportError as e:
        raise ExtractError(
            "anthropic パッケージが未インストールです。"
            "`pip install -r requirements.txt` を実行してください。"
        ) from e

    model = current_model()
    try:
        anthropic.Anthropic().models.retrieve(model)
    except anthropic.AuthenticationError as e:
        raise ExtractError(KEY_DEAD) from e
    except anthropic.PermissionDeniedError as e:
        raise ExtractError(
            "キーは存在しますが、このモデルを使う権限がありません。"
            "Anthropic Console でキーの権限と残高を確認してください。"
        ) from e
    except anthropic.NotFoundError as e:
        raise ExtractError(
            f"キーは有効ですが、モデル `{model}` が見つかりません。"
            "ANTHROPIC_MODEL の指定を確認してください。"
        ) from e
    except anthropic.APIConnectionError as e:
        raise ExtractError("Anthropic API への接続に失敗しました。ネットワークを確認してください。") from e
    except anthropic.APIStatusError as e:
        raise ExtractError(f"API エラー（{e.status_code}）: {e.message}") from e
    return model


def extract_cards(image_bytes: bytes, media_type: str = "image/jpeg",
                  model: str | None = None,
                  back_image_bytes: bytes | None = None) -> list[dict]:
    """
    画像(bytes)を Claude Vision に渡し、写っている名刺を1枚以上抽出してリストで返す。

    Returns:
        [{name, company, department, title, phone, fax, mobile,
          email, website, postal_code, address, bbox, quad, text_up}, ...]  （検出した枚数分）
        bbox は {x1,y1,x2,y2}、quad は [{x,y} x4] のピクセル座標（取得できなければ None）
        back_image_bytes を渡すと表裏を1人分に統合し、back_bbox / back_quad も返す
    Raises:
        ExtractError: APIキー未設定・認証失敗・通信エラー・応答パース失敗など。
    """
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise ExtractError("ANTHROPIC_API_KEY が未設定です。" + KEY_LOCATION)

    try:
        import anthropic
    except ImportError as e:
        raise ExtractError(
            "anthropic パッケージが未インストールです。"
            "`pip install -r requirements.txt` を実行してください。"
        ) from e

    model = model or os.getenv("ANTHROPIC_MODEL", DEFAULT_MODEL)
    client = anthropic.Anthropic()

    def _image(data: bytes) -> dict:
        return {
            "type": "image",
            "source": {"type": "base64", "media_type": media_type,
                       "data": base64.standard_b64encode(data).decode("ascii")},
        }

    if back_image_bytes:
        # 表と裏を1回のリクエストで送る（呼び出し回数を増やさない）
        content = [
            {"type": "text", "text": "画像1: 名刺の表面"},
            _image(image_bytes),
            {"type": "text", "text": "画像2: 同じ名刺の裏面"},
            _image(back_image_bytes),
            {"type": "text", "text": BACK_INSTRUCTION},
        ]
    else:
        content = [
            _image(image_bytes),
            {
                "type": "text",
                "text": "この画像に写っている名刺をすべて検出し、1枚ずつ cards 配列に振り分けてください。",
            },
        ]

    try:
        response = client.messages.create(
            model=model,
            max_tokens=4000,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium", "format": {
                "type": "json_schema",
                "schema": _schema(with_back=bool(back_image_bytes)),
            }},
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
        )
    except anthropic.AuthenticationError as e:
        raise ExtractError(KEY_DEAD) from e
    except anthropic.RateLimitError as e:
        raise ExtractError("レート制限に達しました。しばらく待って再試行してください。") from e
    except anthropic.APIConnectionError as e:
        raise ExtractError("Anthropic API への接続に失敗しました。ネットワークを確認してください。") from e
    except anthropic.APIStatusError as e:
        raise ExtractError(f"API エラー（{e.status_code}）: {e.message}") from e

    if response.stop_reason == "refusal":
        raise ExtractError("モデルが生成を拒否しました。画像内容を見直してください。")

    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise ExtractError("モデルから有効な応答が得られませんでした。")

    try:
        result = json.loads(text)
    except json.JSONDecodeError as e:
        raise ExtractError("抽出結果の解析に失敗しました（不正なJSON）。") from e

    cards = result.get("cards", [])
    # 各カードを既定キーで正規化（欠損は空文字）。bbox は辞書のまま持つ。
    out = []
    for c in cards:
        item = {k: (c.get(k) or "") for k in _CARD_KEYS}
        item["bbox"] = c.get("bbox") if isinstance(c.get("bbox"), dict) else None
        back = c.get("back_bbox")
        item["back_bbox"] = back if isinstance(back, dict) else None
        # 四隅も渡す。ここに足し忘れると main.py の crop_quad が常に None を受け取り、
        # エラーも出ないまま台形補正が効かなくなる（2026-10-07 にやった）。
        item["quad"] = c.get("quad") if isinstance(c.get("quad"), list) else None
        bq = c.get("back_quad")
        item["back_quad"] = bq if isinstance(bq, list) else None
        item["text_up"] = c.get("text_up")
        item["back_text_up"] = c.get("back_text_up")
        out.append(item)
    return out
