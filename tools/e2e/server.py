"""A fake model server for tests. It finds coloured targets in the picture it receives, like a real model would.

Usage: server.py PORT_FILE SCRIPT_JSON LOG. The script is a list of actions for the main model. A "find" colour
in an action is replaced by the position of that colour, in the closer view if the action has that "view". "delay" is
in seconds. A string is sent as it is. Judge and planner replies are fixed. For voice the script is an object with
"actions" and "heard", the texts of the recordings.
"""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import time

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf

port_file, script_file, log_file = sys.argv[1:4]
script, heard = json.load(open(script_file)), []
if isinstance(script, dict):
    script, heard = script["actions"], script["heard"]
log = open(log_file, "a", buffering=1)


def locate(jpeg, colour):
    loader = GdkPixbuf.PixbufLoader()
    loader.write(jpeg)
    loader.close()
    picture = loader.get_pixbuf()
    pixels, stride, channels = picture.get_pixels(), picture.get_rowstride(), picture.get_n_channels()
    wanted = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
    xs, ys = [], []
    for y in range(0, picture.get_height(), 3):
        for x in range(0, picture.get_width(), 3):
            at = y * stride + x * channels
            if all(abs(pixels[at + c] - wanted[c]) < 40 for c in range(3)):
                xs.append(x)
                ys.append(y)
    if len(xs) < 10:
        return None
    xs.sort()
    ys.sort()
    return (round(xs[len(xs) // 2] * 1000 / picture.get_width(), 1),
            round(ys[len(ys) // 2] * 1000 / picture.get_height(), 1), len(xs))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(json.dumps({"data": [{"id": "fake-vision"}, {"id": "fake-judge"}]}).encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/transcriptions"):
            print("audio", len(body), file=log)
            self.reply(json.dumps({"text": heard.pop(0) if heard else "Press the button"}).encode())
            return
        request = json.loads(body)
        system, user = request["messages"]
        pictures = [base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
                    for part in user["content"] if part["type"] == "image_url"]
        print("request", request["model"], [len(p) for p in pictures], file=log)
        print("story", json.dumps(user["content"][0]["text"][-700:]), file=log)
        if request["model"] == "fake-judge":
            check = "safety check" in system["content"]
            text = json.dumps({"verdict": "harmless" if check else "done", "reason": "The practice window shows it."})
        else:
            action = script.pop(0) if script else {"action": "done", "text": "Script finished"}
            colour = action.pop("find", None) if isinstance(action, dict) else None
            time.sleep(action.pop("delay", 0) if isinstance(action, dict) else 0)
            if colour:
                found = locate(pictures[action.get("view") == "closer"], colour)
                print("found", colour, found, file=log)
                if found:
                    action["x"], action["y"] = found[:2]
                else:
                    action = {"action": "ask", "text": f"I cannot see {colour}"}
            text = action if isinstance(action, str) else json.dumps(action)
        print("reply", text, file=log)
        half = len(text) // 2
        chunks = [{"choices": [{"delta": {"content": part}}]} for part in (text[:half], text[half:])]
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"cost": 0.001}})
        self.reply("".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n",
                   "text/event-stream")


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
with open(port_file, "w") as file:
    file.write(str(server.server_port))
server.serve_forever()
