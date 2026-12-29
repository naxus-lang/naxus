"""Synchronous stdio client for testing the real SDK. No language logic."""
from contextlib import contextmanager
import json
import subprocess


def position(prefix):
    return dict(line=prefix.count("\n"),
                character=len(prefix.split("\n")[-1].encode("utf-16-le")) // 2)


class Client:
    def __init__(self, server):
        self.server = server
        self.serial = 0
        self.diagnostics = {}
        self.revisions = {}
        self.notifications = []

    def send(self, method, params, request=False, expect_error=False):
        msg = dict(jsonrpc="2.0", method=method)
        if params is not None:
            msg["params"] = params
        if request:
            self.serial += 1
            msg["id"] = self.serial
        body = json.dumps(msg).encode()
        self.server.stdin.write(f'Content-Length: {len(body)}\r\n\r\n'.encode() + body)
        self.server.stdin.flush()
        if request:
            while True:
                reply = self.read()
                if reply.get("id") == self.serial:
                    if expect_error:
                        assert "error" in reply, reply
                        return reply["error"]
                    assert "error" not in reply, reply
                    return reply["result"]

    def read(self):
        headers = {}
        while (line := self.server.stdout.readline()) != b'\r\n':
            assert line, "unexpected EOF"
            key, value = line.split(b':', 1)
            headers[key.lower()] = value.strip()
        msg = json.loads(self.server.stdout.read(int(headers[b'content-length'])))
        if msg.get("method") == "textDocument/publishDiagnostics":
            p = msg["params"]
            self.diagnostics[p["uri"]] = p["diagnostics"]
            self.revisions[p["uri"]] = p.get("version")
            self.notifications.append(p)
        return msg

    def wait(self, path, version):
        uri = path.as_uri()
        while uri not in self.diagnostics:
            self.read()
        assert self.revisions[uri] == version, (uri, self.revisions[uri], version)
        return self.diagnostics[uri]

    def update(self, path, version=1, text=None, *, opening=False):
        doc = dict(uri=path.as_uri())
        self.diagnostics.pop(doc["uri"], None)
        if version is None:
            self.send("textDocument/didClose", dict(textDocument=doc))
        elif opening:
            doc.update(version=version, languageId="naxus",
                       text=path.read_text() if text is None else text)
            self.send("textDocument/didOpen", dict(textDocument=doc))
        else:
            doc.update(version=version)
            self.send("textDocument/didChange", dict(textDocument=doc, contentChanges=[dict(text=text)]))
        return self.wait(path, version)

    def query(self, kind, path, text, marker):
        before, after = marker.split("|")
        pos = position(text[:text.index(before + after) + len(before)])
        return self.send("textDocument/" + kind,
                         dict(textDocument=dict(uri=path.as_uri()), position=pos), True)


@contextmanager
def session(binary, root, folders=(), *, env=None, missing=False):
    with subprocess.Popen([binary], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=env) as server:
        try:
            client = Client(server)
            params = dict(capabilities=dict(textDocument=dict(publishDiagnostics=dict(versionSupport=True))))
            if folders:
                params["workspaceFolders"] = [dict(name=f.name, uri=f.as_uri()) for f in folders]
            result = client.send("initialize", params, True, missing)
            if missing:
                assert "Naxus analyzer:" in result["message"], result
                yield result
                return
            client.send("initialized", {})
            yield client
            client.send("shutdown", None, True)
            client.send("exit", None)
            server.stdin.close()
            assert server.wait(timeout=5) == 0
        finally:
            if server.poll() is None:
                server.kill()
