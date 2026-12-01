"""Loopback-only OpenAI-compatible fixture for SubForge browser acceptance."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        if not self.path.endswith("/chat/completions"):
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        packet = json.loads(payload["messages"][-1]["content"])
        groups = []
        for group in packet["groups"]:
            row = {"group_id": group["group_id"], "status": "keep"}
            target = group.get("target", [])
            if not target:
                row.update(status="pending", reason="验收样例需要人工补译")
            elif any(not cue.startswith("c") for cue, _ in target):
                row.update(status="edit", changes=[{"cue_id": cue, "text": "验收样例译文", "category": "language",
                                                    "reason": "本地测试夹具"} for cue, _ in target])
            elif changes := [{"cue_id": cue, "text": text.replace("該", "该"), "category": "language", "reason": "简体校对"}
                             for cue, text in target if text == "你应該去"]:
                row.update(status="edit", changes=changes)
            groups.append(row)
        reply = {"groups": groups}
        body = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(reply)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8765, type=int)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Model) as server:
        server.serve_forever()
