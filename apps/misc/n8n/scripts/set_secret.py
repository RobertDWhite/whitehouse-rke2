"""Set stringData keys of one named Secret in a multi-document SOPS file.

`sops --set` always writes into the first document, so this edits through
`sops <file>` with itself as the editor; plaintext only exists in sops' own
temporary file.
"""
import json, os, re, subprocess, sys


def set_secret(path, name, values):
    subprocess.run(["sops", str(path)], check=True, stdout=subprocess.DEVNULL,
                   env=dict(os.environ, EDITOR=f"{sys.executable} {os.path.abspath(__file__)}",
                            SET_SECRET=json.dumps({"name": name, "values": values})))


def edit(path):
    want = json.loads(os.environ["SET_SECRET"])
    docs = re.split(r"(?m)^---\n", open(path).read())
    hits = [i for i, d in enumerate(docs) if re.search(rf"(?m)^\s+name: {re.escape(want['name'])}$", d)]
    if len(hits) != 1:
        sys.exit(f"{want['name']}: found in {len(hits)} documents")
    doc = docs[hits[0]]
    for key, value in want["values"].items():
        line = f"    {key}: {json.dumps(value)}"
        doc, n = re.subn(rf"(?m)^    {re.escape(key)}:.*$", lambda _m: line, doc)
        if not n:
            doc, n = re.subn(r"(?m)^stringData:$", lambda _m: "stringData:\n" + line, doc)
        if n != 1:
            sys.exit(f"could not set {key}")
    docs[hits[0]] = doc
    open(path, "w").write("---\n".join(docs))


if __name__ == "__main__":
    edit(sys.argv[1])
