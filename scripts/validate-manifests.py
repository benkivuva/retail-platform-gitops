#!/usr/bin/env python3
"""Repository-local validation for GitOps manifests.

Checks that every YAML document parses, that Grafana dashboard payloads are
valid JSON, that the storefront image is digest-pinned, and that every
Prometheus runbook_url resolves to a heading anchor in docs/runbook.md.
"""
import glob
import json
import os
import re
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGE_RE = re.compile(r"^\s*image:\s*(\S+)\s*$")
ANCHOR_RE = re.compile(r"^#+\s+(.*)$")


def slug(text):
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9\s-]", "", text)
    return re.sub(r"\s+", "-", text)


def main():
    failures = []

    for path in sorted(glob.glob(os.path.join(ROOT, "apps", "**", "*.yaml"), recursive=True)):
        rel = os.path.relpath(path, ROOT)
        try:
            docs = list(yaml.safe_load_all(open(path, encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{rel}: YAML parse failed: {exc}")
            continue
        for doc in docs:
            if not doc:
                continue
            if doc.get("kind") == "ConfigMap":
                for key, value in (doc.get("data") or {}).items():
                    if key.endswith(".json"):
                        try:
                            json.loads(value)
                        except Exception as exc:  # noqa: BLE001
                            failures.append(f"{rel}: {key} is not valid JSON: {exc}")

    # The storefront image must be pinned by digest in every workload. Until the
    # first signed CI build the repository carries a tag-shaped placeholder that
    # cannot be pulled or admitted, so a stray apply fails loudly instead of
    # looking like a registry hiccup. Any other tag, and any all-zero digest, is
    # a hard failure.
    storefront_dir = os.path.join(ROOT, "apps", "storefront-backend")
    placeholder = ":PLACEHOLDER_REPLACE_BY_CI_SIGNED_DIGEST"
    digest_re = re.compile(r"@sha256:[0-9a-f]{64}$")
    zero_digest = "@sha256:" + "0" * 64
    for path in sorted(glob.glob(os.path.join(storefront_dir, "*.yaml"))):
        rel = os.path.relpath(path, ROOT)
        for lineno, line in enumerate(open(path, encoding="utf-8"), 1):
            match = IMAGE_RE.match(line)
            if not match:
                continue
            image = match.group(1)
            if "storefront-backend" not in image:
                continue
            if image.endswith(zero_digest):
                failures.append(f"{rel}:{lineno}: all-zero digest must never be deployed: {image}")
            elif image.endswith(placeholder):
                print(f"::warning::{rel}:{lineno}: image is the pre-CI placeholder; "
                      "the signed build must replace it before sync")
            elif not digest_re.search(image):
                failures.append(f"{rel}:{lineno}: storefront image is not digest-pinned: {image}")

    # Every alert runbook_url must resolve to a heading in the GitOps runbook.
    runbook = os.path.join(ROOT, "docs", "runbook.md")
    anchors = set()
    if os.path.exists(runbook):
        for line in open(runbook, encoding="utf-8"):
            match = ANCHOR_RE.match(line)
            if match:
                anchors.add(slug(match.group(1)))

    rules_dir = os.path.join(ROOT, "apps", "prometheus-rules")
    for path in sorted(glob.glob(os.path.join(rules_dir, "*.yaml"))):
        rel = os.path.relpath(path, ROOT)
        text = open(path, encoding="utf-8").read()
        for url in re.findall(r"runbook_url:\s*\"?([^\"\s]+)\"?", text):
            if "retail-platform-gitops/blob/main/docs/runbook.md" in url:
                fragment = url.split("#", 1)[1] if "#" in url else ""
                if not fragment:
                    failures.append(f"{rel}: runbook_url has no anchor: {url}")
                elif fragment not in anchors:
                    failures.append(f"{rel}: runbook_url anchor #{fragment} missing from docs/runbook.md")
            elif "/docs/runbooks/" in url:
                if not url.split("?", 1)[0].endswith(".md"):
                    failures.append(f"{rel}: app runbook_url is not a markdown file: {url}")
            else:
                failures.append(f"{rel}: runbook_url does not point at a known runbook: {url}")

    if failures:
        print("\n".join(failures))
        return 1

    print("manifest validation passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
