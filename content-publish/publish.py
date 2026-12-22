#!/usr/bin/env python3
"""درگاه انتشار فاز ۱: پیش‌نمایش در تلگرام، لمس تأیید، پیش‌نویس وردپرس و پست کانال.

نسخهٔ ۰.۱ (موقت) · به‌روزرسانی ۲۰۲۶-۱۲-۲۲ ساعت ۰۷:۱۵ برلین

  python3 publish.py check post.json     فقط بررسی
  python3 publish.py dry post.json       نشان‌دادن خروجی، بدون شبکه
  python3 publish.py run post.json       پیش‌نمایش، انتظار برای لمس، انتشار

سکوت یعنی نگه‌داشتن. اجرای دوبارهٔ run پست منتشرشده را تکرار نمی‌کند.
تنظیم‌ها فقط از متغیر محیطی: CP_TG_TOKEN, CP_OWNER_ID, CP_CHANNEL,
CP_WP_URL, CP_WP_USER, CP_WP_APP_PASSWORD؛ اختیاری: CP_STATE_DIR, CP_WAIT_MIN.
ربات باید مخصوص این کار باشد، چون getUpdates دو خواننده را هم‌زمان نمی‌پذیرد.
"""
import base64
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LIMITS = {"title": 100, "meta": 155, "telegram": 800}
PREVIEW_CHUNK = 3500
REQUIRED_ENV = ("CP_TG_TOKEN", "CP_OWNER_ID", "CP_CHANNEL", "CP_WP_URL", "CP_WP_USER", "CP_WP_APP_PASSWORD")


class Stop(Exception):
    """توقف قابل فهم برای کاربر."""


def check(post):
    errors = []
    if not isinstance(post, dict):
        return ["فایل باید یک شیء JSON باشد"]
    for key in ("id", "slug"):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", str(post.get(key, ""))):
            errors.append(f"{key}: فقط حروف کوچک انگلیسی، عدد و خط تیره")
    for key, limit in LIMITS.items():
        value = post.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{key}: خالی است")
        elif len(value) > limit:
            errors.append(f"{key}: {len(value)} نویسه است، حداکثر {limit}")
    body = post.get("body")
    if not isinstance(body, list) or not body:
        errors.append("body: خالی است")
    else:
        for i, part in enumerate(body, 1):
            if not (isinstance(part, dict) and len(part) == 1 and next(iter(part)) in ("h2", "p")
                    and isinstance(next(iter(part.values())), str)):
                errors.append(f"body: تکهٔ {i} باید فقط h2 یا p متنی باشد")
    refs = post.get("refs")
    if not isinstance(refs, list) or not refs or not all(isinstance(r, str) and r.startswith("https://") for r in refs):
        errors.append("refs: حداقل یک لینک https لازم است")
    if not isinstance(post.get("flags"), list):
        errors.append("flags: باید فهرست باشد، حتی خالی")
    return errors


def digest(post):
    data = json.dumps(post, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()[:16]


def channel_text(post):
    return f"{post['title']}\n\n{post['telegram']}\n\nمنبع: {post['refs'][0]}"


def site_html(post):
    parts = [f"<{tag}>{html.escape(text)}</{tag}>" for part in post["body"] for tag, text in part.items()]
    links = "".join(f'<li><a href="{html.escape(r)}">{html.escape(r)}</a></li>' for r in post["refs"])
    return "\n".join(parts) + f"\n<h2>منابع</h2>\n<ul>{links}</ul>"


def preview_text(post):
    body = "\n\n".join(("■ " if tag == "h2" else "") + text for part in post["body"] for tag, text in part.items())
    flags = "\n".join(f"⚠️ {f}" for f in post["flags"]) or "هشداری ثبت نشده"
    return (f"پیش‌نمایش «{post['id']}»\n\n— کانال تلگرام —\n{channel_text(post)}\n\n"
            f"— پیش‌نویس سایت —\n{post['title']}\nنشانی: {post['slug']}\nتوضیح: {post['meta']}\n\n{body}\n\n"
            f"— هشدارها —\n{flags}\nتوکن: {post.get('tokens') or 'ثبت نشده'}")


def request(url, payload, headers=None, timeout=30):
    req = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.load(res)


class Telegram:
    def __init__(self, token):
        # CP_TG_API فقط برای آزمون محلی است
        self.base = os.environ.get("CP_TG_API", "https://api.telegram.org") + f"/bot{token}/"

    def call(self, method, http_timeout=30, **payload):
        # نشانی، توکن دارد؛ پس متن خطای اصلی هرگز چاپ نمی‌شود
        try:
            return request(self.base + method, payload, timeout=http_timeout)["result"]
        except urllib.error.HTTPError as e:
            raise Stop(f"تلگرام درخواست {method} را رد کرد (کد {e.code})") from None


class State:
    def __init__(self, post_id):
        folder = Path(os.environ.get("CP_STATE_DIR", "state"))
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f"{post_id}.json"
        self.data = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}

    def save(self, **changes):
        self.data.update(changes, updated=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(self.path)


def send_preview(tg, owner, post, sha):
    text = preview_text(post)
    chunks = [text[i:i + PREVIEW_CHUNK] for i in range(0, len(text), PREVIEW_CHUNK)]
    buttons = {"inline_keyboard": [[{"text": "✅ انتشار", "callback_data": f"pub:{sha}"},
                                    {"text": "⏸ نگه‌دار", "callback_data": f"hold:{sha}"}]]}
    for i, chunk in enumerate(chunks):
        extra = {"reply_markup": buttons} if i == len(chunks) - 1 else {}
        tg.call("sendMessage", chat_id=owner, text=chunk, link_preview_options={"is_disabled": True}, **extra)


def wait_for_tap(tg, owner, sha, minutes):
    """'pub'، 'hold' یا None (سکوت). فقط لمس صاحب کار روی همین نسخه پذیرفته می‌شود."""
    deadline, offset = time.monotonic() + minutes * 60, None
    while (left := deadline - time.monotonic()) > 0:
        poll = max(1, min(25, int(left)))
        args = {"timeout": poll, "allowed_updates": ["callback_query"]}
        if offset is not None:
            args["offset"] = offset
        try:
            updates = tg.call("getUpdates", http_timeout=poll + 10, **args)
        except (urllib.error.URLError, TimeoutError):
            time.sleep(2)
            continue
        answer = None
        for update in updates:
            offset = update["update_id"] + 1
            tap = update.get("callback_query")
            if not tap:
                continue
            action, _, version = tap.get("data", "").partition(":")
            valid = str(tap["from"]["id"]) == owner and version == sha and action in ("pub", "hold")
            try:
                tg.call("answerCallbackQuery", callback_query_id=tap["id"],
                        text="ثبت شد" if valid else "این دکمه برای نسخهٔ فعلی معتبر نیست")
            except (Stop, urllib.error.URLError, TimeoutError):
                pass  # فقط پیام کوتاه روی دکمه است
            if valid:
                answer = action
        if answer:
            tg.call("getUpdates", offset=offset, timeout=0)  # لمس خوانده‌شده دوباره برنگردد
            return answer
    return None


def once(state, name, action):
    """هر ارسال یک بار؛ اگر نتیجه نامعلوم ماند، خودکار تکرار نمی‌شود."""
    status = state.data.get(name, {})
    if status.get("status") == "done":
        return status
    if status.get("status") == "sending":
        raise Stop(f"نتیجهٔ ارسال قبلی به {name} نامعلوم است. مقصد را ببین، بعد فایل {state.path} را اصلاح کن.")
    state.save(**{name: {"status": "sending"}})
    try:
        result = action()
    except urllib.error.HTTPError as e:
        state.save(**{name: {"status": "failed", "code": e.code}})
        raise Stop(f"{name} درخواست را رد کرد (کد {e.code})") from None
    except Stop:
        state.save(**{name: {"status": "failed"}})
        raise
    except (urllib.error.URLError, TimeoutError):
        raise Stop(f"پاسخی از {name} نرسید؛ نتیجه نامعلوم است و تکرار نشد.") from None
    state.save(**{name: {"status": "done", **result}})
    return state.data[name]


def create_draft(env, post):
    base = env["CP_WP_URL"].rstrip("/")
    if urllib.parse.urlsplit(base).scheme != "https" and urllib.parse.urlsplit(base).hostname != "127.0.0.1":
        raise Stop("CP_WP_URL باید https باشد")
    auth = base64.b64encode(f"{env['CP_WP_USER']}:{env['CP_WP_APP_PASSWORD']}".encode()).decode()
    made = request(base + "/wp-json/wp/v2/posts",
                   {"status": "draft", "title": post["title"], "slug": post["slug"],
                    "excerpt": post["meta"], "content": site_html(post)},
                   {"Authorization": "Basic " + auth})
    return {"id": made["id"], "edit": f"{base}/wp-admin/post.php?post={made['id']}&action=edit"}


def run(post):
    env = {k: os.environ.get(k, "") for k in REQUIRED_ENV}
    if missing := [k for k, v in env.items() if not v]:
        raise Stop("این تنظیم‌ها خالی است: " + "، ".join(missing))
    owner, sha = env["CP_OWNER_ID"], digest(post)
    tg, state = Telegram(env["CP_TG_TOKEN"]), State(post["id"])
    old = state.data.get("sha")
    if old != sha and any(k in state.data for k in ("wordpress", "telegram")):
        raise Stop("نسخهٔ دیگری از این پست قبلاً ارسال شده یا نیمه‌کاره است؛ برای نسخهٔ تازه id جدید بگذار.")
    if not (old == sha and state.data.get("stage") == "approved"):
        if not (old == sha and state.data.get("stage") == "waiting"):
            send_preview(tg, owner, post, sha)
            state.save(sha=sha, stage="waiting", tokens=post.get("tokens"))
        answer = wait_for_tap(tg, owner, sha, float(os.environ.get("CP_WAIT_MIN", "30")))
        if answer is None:
            return "هنوز لمسی نرسیده؛ پست نگه داشته شد. اجرای دوباره ادامه می‌دهد."
        if answer == "hold":
            state.save(stage="held")
            return "پست به خواست تو نگه داشته شد."
        state.save(stage="approved")
    draft = once(state, "wordpress", lambda: create_draft(env, post))
    sent = once(state, "telegram", lambda: {"message_id": tg.call(
        "sendMessage", chat_id=env["CP_CHANNEL"], text=channel_text(post))["message_id"]})
    return f"منتشر شد. پیام کانال: {sent['message_id']} · پیش‌نویس سایت: {draft['edit']}"


def main(argv):
    if len(argv) != 3 or argv[1] not in ("check", "dry", "run"):
        print(__doc__)
        return 2
    try:
        post = json.loads(Path(argv[2]).read_text("utf-8"))
        if errors := check(post):
            raise Stop("\n".join(errors))
        if argv[1] == "check":
            print("درست است")
        elif argv[1] == "dry":
            print(preview_text(post), "\n\n— HTML سایت —\n" + site_html(post), sep="")
        else:
            print(run(post))
    except (OSError, ValueError, Stop) as e:
        # خطای شبکه زیرمجموعهٔ OSError است و نشانیِ توکن‌دار ندارد
        print(f"متوقف شد: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
