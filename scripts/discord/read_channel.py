"""Read recent messages from a Discord channel with the league bot's token. Read only.

This repository is public, so its Actions logs are too. Nothing from Discord is printed in the
clear: the output is encrypted to scripts/discord/reader_pub.pem and only the holder of the
matching private key can read it. With no channel given it lists the channels the bot can see.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile

import requests

API = "https://discord.com/api/v10"
HEAD = {"Authorization": f"Bot {os.environ['DISCORD_TOKEN']}"}
PUB = os.path.join(os.path.dirname(__file__), "reader_pub.pem")


def get(path, **params):
    r = requests.get(API + path, headers=HEAD, params=params, timeout=30)
    if r.status_code != 200:
        sys.exit(f"Discord said {r.status_code} for {path.split('/')[1]}")
    return r.json()


def channels():
    out = []
    for g in get("/users/@me/guilds"):
        for c in get(f"/guilds/{g['id']}/channels"):
            if c["type"] in (0, 5, 11, 12, 15):
                out.append({"guild": g["name"], "id": c["id"], "name": c["name"], "type": c["type"]})
        for t in get(f"/guilds/{g['id']}/threads/active").get("threads", []):
            out.append({"guild": g["name"], "id": t["id"], "name": "thread: " + t["name"], "parent": t.get("parent_id")})
    return out


def messages(channel_id, limit):
    out, before = [], None
    while len(out) < limit:
        page = get(f"/channels/{channel_id}/messages", limit=min(100, limit - len(out)), **({"before": before} if before else {}))
        if not page:
            break
        out += page
        before = page[-1]["id"]
    return [{"at": m["timestamp"][:16], "who": (m["author"].get("global_name") or m["author"]["username"]),
             "text": m["content"], "reply_to": (m.get("referenced_message") or {}).get("id"), "id": m["id"],
             "attachments": [a["filename"] for a in m.get("attachments", [])],
             "embeds": [(e.get("title") or "") + " " + (e.get("description") or "") for e in m.get("embeds", [])]}
            for m in reversed(out)]


def sealed(data):
    with tempfile.TemporaryDirectory() as d:
        key = os.path.join(d, "k")
        open(key, "wb").write(base64.b64encode(os.urandom(32)))
        body = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-pass", f"file:{key}"],
                              input=json.dumps(data).encode(), capture_output=True, check=True).stdout
        wrapped = subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", PUB, "-in", key],
                                 capture_output=True, check=True).stdout
    return base64.b64encode(wrapped).decode(), base64.b64encode(body).decode()


if __name__ == "__main__":
    wanted = [c.strip() for c in os.environ.get("CHANNELS", "").split(",") if c.strip()]
    limit = int(os.environ.get("LIMIT") or 200)
    known = channels()
    data = {"channels": known} if not wanted else {}
    for want in wanted:
        hit = [c for c in known if c["id"] == want or c["name"].lower() == want.lower().lstrip("#")]
        data[want] = messages(hit[0]["id"], limit) if hit else "no such channel that the bot can see"
    key, body = sealed(data)
    print("SEALED-KEY " + key)
    print("SEALED-BODY " + body)
