#!/usr/bin/env python3
"""List the container images referenced by the manifests in this repo.

Reads every YAML file under the given root (default: current directory) and
prints one image reference per line, sorted and de-duplicated:

  * string `image:` fields (containers, initContainers, CronJobs, Helm values);
  * kustomize `images:` overrides (name/newName/newTag/digest). An override is
    applied to bare `image:` references with the same name, and also printed on
    its own, because kustomize resolves it whatever file the container is in.

SOPS-encrypted documents and Secrets are skipped. This is an approximation of
what kustomize renders (it does not scope overrides to their kustomization), so
it may list a few extra references, but it does not need ksops or Helm.

Options:
  --prefix P   only print references starting with P (repeatable)
  --exclude P  drop references starting with P (repeatable)
"""
import argparse
import os
import re
import sys

import yaml

SKIP_DIRS = {".git", "node_modules", "build"}
REF_RE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]*$", re.IGNORECASE)


class Loader(yaml.SafeLoader):
    pass


# Tolerate custom tags (e.g. !reference) instead of failing the whole file.
Loader.add_multi_constructor("", lambda loader, suffix, node: None)


def walk(node, out):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "image" and isinstance(value, str):
                out.append(value.strip())
            else:
                walk(value, out)
    elif isinstance(node, list):
        for item in node:
            walk(item, out)


def split_ref(ref):
    """Return (name, tag, digest) for an image reference."""
    digest = ""
    if "@" in ref:
        ref, digest = ref.split("@", 1)
    tag = ""
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        ref, tag = ref.rsplit(":", 1)
    return ref, tag, digest


def join_ref(name, tag, digest):
    ref = name
    if tag:
        ref += ":" + tag
    if digest:
        ref += "@" + digest
    return ref


def override_ref(entry):
    name = entry.get("newName") or entry.get("name")
    tag = str(entry.get("newTag") or "")
    digest = str(entry.get("digest") or "")
    if "@" in tag:  # tag@digest in one field
        tag, digest = tag.split("@", 1)
    return name, tag, digest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--prefix", action="append", default=[])
    ap.add_argument("--exclude", action="append", default=[])
    args = ap.parse_args()

    raw = []
    overrides = {}
    for dirpath, dirnames, filenames in os.walk(args.root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if not fn.endswith((".yaml", ".yml")):
                continue
            path = os.path.join(dirpath, fn)
            try:
                with open(path, encoding="utf-8") as fh:
                    docs = list(yaml.load_all(fh, Loader=Loader))
            except Exception:
                continue
            for doc in docs:
                if not isinstance(doc, dict) or "sops" in doc or doc.get("kind") == "Secret":
                    continue
                if fn in ("kustomization.yaml", "kustomization.yml") and isinstance(doc.get("images"), list):
                    for entry in doc["images"]:
                        if isinstance(entry, dict) and entry.get("name"):
                            overrides[entry["name"]] = override_ref(entry)
                walk(doc, raw)

    refs = set()
    for ref in raw:
        if not ref or "{" in ref or "$" in ref or not REF_RE.match(ref):
            continue
        name, tag, digest = split_ref(ref)
        if name in overrides and not digest:
            o_name, o_tag, o_digest = overrides[name]
            name, tag, digest = o_name, o_tag or tag, o_digest
        refs.add(join_ref(name, tag or ("" if digest else "latest"), digest))
    for name, tag, digest in overrides.values():
        if tag or digest:
            refs.add(join_ref(name, tag, digest))

    for ref in sorted(refs):
        if args.prefix and not any(ref.startswith(p) for p in args.prefix):
            continue
        if any(ref.startswith(p) for p in args.exclude):
            continue
        print(ref)
    return 0


if __name__ == "__main__":
    sys.exit(main())
