"""Verify image search, asset integrity, replacement and deletion over real HTTP."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx


def call(client: httpx.Client, method: str, path: str, expected: int | tuple[int, ...] = 200,
         **kwargs: Any) -> httpx.Response:
    response = client.request(method, path, **kwargs)
    if response.status_code not in ((expected,) if isinstance(expected, int) else expected):
        raise RuntimeError(f"{method} {path} returned {response.status_code}, expected {expected}")
    return response


def wait_ready(client: httpx.Client, deck_id: str, timeout: float,
               previous_generation: str | None = None) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        deck = call(client, "GET", f"/v1/decks/{deck_id}").json()
        image = deck.get("image_search") or {}
        if deck["state"] == "failed" or image.get("state") == "failed":
            raise RuntimeError("Synthetic fixture extraction or image indexing failed; inspect safe job status")
        if (deck.get("generation_id") and deck["generation_id"] != previous_generation
                and image.get("state") == "ready"):
            if image["generation_id"] != deck["generation_id"]:
                raise RuntimeError("Image-ready revision has the wrong manifest generation")
            return deck
        time.sleep(0.5)
    raise TimeoutError("Synthetic deck did not become image-ready")


def matches(client: httpx.Client, deck_id: str, query: str, scope: str) -> list[dict[str, Any]]:
    response = call(client, "POST", "/v1/image-search", json={
        "query": query, "scope": scope, "deck_id": deck_id, "limit": 20,
    }).json()
    return response["matches"]


def verify_matches(client: httpx.Client, deck: dict[str, Any], query: str) -> dict[str, int]:
    manifest = call(client, "GET", f"/v1/decks/{deck['deck_id']}/manifest").json()
    assets = {asset["asset_id"]: asset for asset in manifest["assets"]}
    slides = {slide["source"]["number"]: slide for slide in manifest["content"]["slides"]}
    counts = {}
    for scope in ("graphics", "slide_images"):
        found = matches(client, deck["deck_id"], query, scope)
        if not found:
            raise RuntimeError(f"Synthetic fixture returned no {scope} matches")
        seen: set[str] = set()
        for hit in found:
            asset = assets[hit["asset_id"]]
            slide = slides[hit["slide_number"]]
            if (hit["generation_id"] != manifest["generation_id"] or hit["deck_id"] != deck["deck_id"]
                    or hit["sha256"] != asset["sha256"] or slide["source"]["hidden"]
                    or hit["sha256"] in seen or hit["scope"] != scope):
                raise RuntimeError("A match has stale, duplicate or incorrect source attribution")
            seen.add(hit["sha256"])
            if scope == "graphics":
                occurrence = next((item for item in slide["occurrences"]
                                   if item["source"]["id"] == hit["occurrence_id"]), None)
                if occurrence is None or occurrence["source"]["inherited"]:
                    raise RuntimeError("Graphic match is missing its eligible source occurrence")
                if asset["local_id"] not in (occurrence["original_asset_local_id"],
                                              occurrence["rendition"]["asset_local_id"]):
                    raise RuntimeError("Graphic match does not belong to its occurrence")
            elif asset["local_id"] != slide["preview"]["asset_local_id"]:
                raise RuntimeError("Slide-image match is not its slide preview")
            for name in ("preview_url", "download_url"):
                data = call(client, "GET", hit[name]).content
                if hashlib.sha256(data).hexdigest() != asset["sha256"]:
                    raise RuntimeError("Matched download bytes differ from manifest checksum")
        counts[scope] = len(found)
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8500")
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--query", default="blue rocket icon")
    parser.add_argument("--timeout", type=float, default=240)
    options = parser.parse_args()
    endpoint = urlsplit(options.base_url)
    if (endpoint.scheme != "http" or endpoint.hostname not in ("127.0.0.1", "localhost", "::1")
            or endpoint.username or endpoint.password or endpoint.path not in ("", "/")
            or endpoint.query or endpoint.fragment):
        parser.error("Use a loopback HTTP Library service root")
    token = os.environ.get("LIBRARY_TOKEN")
    if not token:
        parser.error("Set LIBRARY_TOKEN in the private environment")
    source = options.fixture.read_bytes()
    deck_id = None
    with httpx.Client(base_url=options.base_url, headers={"Authorization": f"Bearer {token}"},
                      timeout=30, trust_env=False, follow_redirects=False) as client:
        policy = call(client, "GET", "/v1/policy").json()
        if (policy.get("image_search") or {}).get("state") != "ready":
            raise RuntimeError("Configure and enable the local image-search capability first")
        try:
            key = uuid4().hex
            upload = {"file": ("image-search-sanitized.pptx", source,
                               "application/vnd.openxmlformats-officedocument.presentationml.presentation")}
            accepted = call(client, "POST", "/v1/decks", 202, files=upload,
                            headers={"Idempotency-Key": key}).json()
            deck_id = accepted["deck_id"]
            replay = call(client, "POST", "/v1/decks", 202, files=upload,
                          headers={"Idempotency-Key": key}).json()
            if replay != accepted:
                raise RuntimeError("Upload replay changed the accepted operation")
            deck = wait_ready(client, deck_id, options.timeout)
            counts = verify_matches(client, deck, options.query)
            original = call(client, "GET", f"/v1/decks/{deck_id}/original").content
            if hashlib.sha256(original).digest() != hashlib.sha256(source).digest():
                raise RuntimeError("Original download changed the uploaded bytes")
            old = matches(client, deck_id, options.query, "graphics")[0]["download_url"]
            generation = deck["generation_id"]
            call(client, "POST", f"/v1/decks/{deck_id}/reprocess", 202,
                 headers={"Idempotency-Key": uuid4().hex})
            replacement = wait_ready(client, deck_id, options.timeout, generation)
            verify_matches(client, replacement, options.query)
            call(client, "GET", old, 404)
            # Deletion races a further replacement: no in-flight job may restore the deck.
            call(client, "POST", f"/v1/decks/{deck_id}/reprocess", 202,
                 headers={"Idempotency-Key": uuid4().hex})
            call(client, "DELETE", f"/v1/decks/{deck_id}", 202)
            call(client, "GET", f"/v1/decks/{deck_id}/manifest", (404, 410))
            if matches(client, deck_id, options.query, "graphics"):
                raise RuntimeError("Deleted deck remains visible in image results")
            deadline = time.monotonic() + options.timeout
            while time.monotonic() < deadline:
                status = call(client, "GET", f"/v1/decks/{deck_id}/deletion").json()
                if status["state"] == "deleted":
                    break
                time.sleep(0.5)
            else:
                raise TimeoutError("Deletion did not finish cleaning all derivatives")
            print(json.dumps({"verified": ["upload_replay", "both_image_scopes", "source_associations",
                "asset_checksums", "original_checksum", "replacement", "stale_asset_revocation",
                "deletion_during_reprocessing", "search_revocation", "cleanup_completion"],
                "match_counts": counts, "model_location": "local"}, indent=2))
        finally:
            if deck_id:
                call(client, "DELETE", f"/v1/decks/{deck_id}", 202)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
