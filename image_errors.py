"""画像 AI の失敗の文を、次に何をすればよいか分かる短い日本語にする（2026-12-23）。

記録（rows_progress.json の error など）には元の文を残し、人に見せる時だけ言い換える。
言い換えの前は「neither b64_json nor url in response」のような英語か、理由の無い「失敗しました」だけが出ていた。
"""
import re

from image_files import NO_SPACE

GENERIC = "画像を作れませんでした。もう一度お試しください。"
_JAPANESE = re.compile(r"[ぁ-んァ-ヶ一-龠]")
_RULES = [(re.compile(pattern, re.I), message) for pattern, message in (
    (r"insufficient_quota|billing_hard_limit|credit balance",
     "画像AIの利用枠（料金）の上限に達しています。社長に知らせてください。"),
    (r"safety blocked|content policy|moderation_blocked|prohibited_content|safety system",
     "画像AIの安全の決まりに触れたため、描けませんでした。人の名前・事件・暴力などの言い方を変えて、もう一度お試しください。"),
    (r"\b429\b|rate.?limit|resource_exhausted|too many requests|exceeded your current quota",
     "画像AIが混み合っているか、利用の上限です。数分おいて、もう一度お試しください。続く時は社長に知らせてください。"),
    (r"invalid openai api key|invalid api key|api key not valid|permission_denied|\b401\b|\b403\b|model not available|model_not_found|_API_KEY が必要",
     "画像AIの接続の設定に問題があります。社長に知らせてください。"),
    (r"timeout|timed out|deadline|時間上限",
     "画像AIの返事が時間内に届きませんでした。もう一度お試しください。"),
    (r"text only|no image in response|no data in response|neither b64_json",
     "画像AIが絵を返しませんでした。指示を短く具体的にして、もう一度お試しください。"),
    (r"\b50[0234]\b|unavailable|overloaded|internal error|internal server|connection|disconnected|reset by peer|max retries",
     "画像AIとの通信が途切れました。少し待って、もう一度お試しください。"),
)]


def plain(raw, fallback=GENERIC):
    """失敗の文（英語・日本語どちらでも）を、スタッフに見せる短い日本語にする。"""
    text = str(raw or "").strip()
    for pattern, message in _RULES:
        if pattern.search(text):
            return message
    return text if _JAPANESE.search(text) else fallback


_SAFETY = r"safety blocked|content policy|moderation_blocked|prohibited_content|safety system"
_REFUSED = re.compile(_SAFETY, re.I)
_LASTING = re.compile(r"insufficient_quota|billing_hard_limit|credit balance|api key|permission_denied|"
                      r"model not available|model_not_found|" + _SAFETY, re.I)
_BUSY = re.compile(r"\b429\b|rate.?limit|resource_exhausted|too many requests", re.I)
_BRIEF = re.compile(r"\b429\b|rate.?limit|resource_exhausted|too many requests|timeout|timed out|deadline|text only|"
                    r"no image in response|no data in response|neither b64_json|\b50[0234]\b|unavailable|overloaded|"
                    r"internal error|internal server|connection|disconnected|reset by peer|max retries", re.I)


def lasting(raw):
    """待っても頼み直しても同じ失敗（料金の上限・安全の決まり・鍵・モデル）か。"""
    return bool(_LASTING.search(str(raw or "")))


def brief(raw):
    """もう一度頼めば描けそうな、一時的な失敗（混雑・時間切れ・通信切れ・絵を返さない）か。"""
    return bool(_BRIEF.search(str(raw or ""))) and not lasting(raw)


def refused(raw):
    """安全の決まりで断られたか。その絵だけの理由で、画像AIの側は動いている。"""
    return bool(_REFUSED.search(str(raw or "")))


def busy(raw):
    """混雑か。少し長めに待ってから頼み直す。"""
    return bool(_BUSY.search(str(raw or ""))) and not lasting(raw)


def short(raw, limit=200):
    """記録に残す短い文。見分けの言葉が後ろにある時は、先頭に出してから切る。

    料金の上限の文は、印（insufficient_quota）が200字より後ろにある。切り落とすと「混雑」と見分けられず、
    待っても直らないのに頼み直していた（2026-12-24）。
    """
    text = str(raw or "").strip()
    found = _LASTING.search(text)
    return (f"{found[0]}: " if found and found.end() > limit else "") + text[:limit]


NO_ROOM = ("保存先の空きが無くなったため、画像づくりを止めました。できた絵は残っています。"
           "管理者に知らせて、空きができてから「残りの生成を再開」を押してください。")


def run_message(exc, fallback="画像づくりの途中で思わぬエラーが起きて、止まりました。「残りの生成を再開」から続きを作れます。"):
    """回が途中で止まった理由。日本語で書いた理由はそのまま、プログラムの英語の文は短い案内にする（元の文はログに残る）。"""
    if isinstance(exc, OSError) and exc.errno in NO_SPACE:
        return NO_ROOM
    text = str(exc or "").strip()
    return text[:200] if _JAPANESE.search(text) else fallback


def shortfall(found, errors):
    """描けなかった案の理由を、場面の記録に入れる形にする。

    2〜3案のうち一部だけ描けなかった場面は「できた」と数えるので、知らせにも画面にも理由が出ていなかった（2026-12-24）。
    """
    if not errors:
        return {"error": "", "variant_error": ""}
    if not found:
        return {"error": errors[0], "variant_error": ""}
    return {"error": f"{len(errors)}案は描けませんでした。{plain(errors[0])}", "variant_error": errors[0]}


def reasons(rows, limit=2):
    """描けなかった場面（一部の案だけ描けなかった場面も）の理由を、多い順に「理由（場面の番号）」で返す。"""
    found = {}
    for row in rows:
        if row.get("status") == "failed" or row.get("variant_error"):
            found.setdefault(plain(row.get("variant_error") or row.get("error")), []).append(row.get("no"))
    ranked = sorted(found.items(), key=lambda item: -len(item[1]))[:limit]
    return [f"{text}（№{'・'.join(str(no) for no in numbers[:8])}{'ほか' if len(numbers) > 8 else ''}）" for text, numbers in ranked]


def shown_row(row):
    """画面へ渡す場面の記録。失敗の文だけを言い換え、元の文は error_detail に残す。"""
    raw = row.get("error")
    text = plain(raw) if raw else raw
    return row if text == raw else {**row, "error": text, "error_detail": raw}
