"""Kimi WebBridge dry-run for 3-pane ACP demo."""
import json
import time
import urllib.request

BASE = "http://127.0.0.1:10086/command"


def wb(action, session, args=None, timeout=25):
    body = {"action": action, "args": args or {}, "session": session}
    req = urllib.request.Request(
        BASE,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def main():
    for sess, url in [
        ("nous-buyer", "http://127.0.0.1:8095/"),
        ("nous-exchange", "http://127.0.0.1:8097/"),
        ("nous-merchant", "http://127.0.0.1:8096/"),
    ]:
        wb("navigate", sess, {"url": url})
        time.sleep(1.5)
        shot = wb("screenshot", sess, {"format": "png"})
        print(sess, shot.get("data", {}).get("path"))

    # E2E checkout via API (stable)
    req = urllib.request.Request(
        "http://127.0.0.1:8095/api/intent",
        data=json.dumps({"query": "2 apples webbridge e2e", "session_id": ""}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        intent = json.loads(r.read())
    print("intent", intent.get("success"), intent.get("message", "")[:80])
    sid = intent["session_id"]
    req2 = urllib.request.Request(
        "http://127.0.0.1:8095/api/confirm_cart",
        data=json.dumps({"session_id": sid, "cart": intent["cart"]}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req2, timeout=90) as r:
        confirm = json.loads(r.read())
    print("confirm", confirm.get("success"), confirm.get("order_id", "")[:20])

    time.sleep(2)
    wb("navigate", "nous-exchange", {"url": "http://127.0.0.1:8097/"})
    time.sleep(2)
    ex = wb("screenshot", "nous-exchange", {"format": "png"})
    print("exchange_after", ex.get("data", {}).get("path"))
    feed = wb(
        "evaluate",
        "nous-exchange",
        {
            "code": "(function(){ var f=document.getElementById('feed'); return f?f.innerText.slice(0,600):''; })()"
        },
    )
    val = feed.get("data", {})
    if isinstance(val, dict):
        val = val.get("value", val)
    print("feed_text", (val or "")[:500])


if __name__ == "__main__":
    main()