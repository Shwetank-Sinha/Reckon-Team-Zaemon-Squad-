"""Run the local policy search and review inbox with persistent SQLite storage."""
import argparse
import hashlib
import os
import re
from pathlib import Path
from types import SimpleNamespace

import uvicorn


def terms(text):
    return {word.removesuffix("s") for word in re.findall(r"\w+", text.casefold())
            if len(word) > 2 and word not in {"the", "for", "and", "can", "what", "how", "are", "with"}}


class LocalPolicy:
    """Feature hashing for the existing hybrid search, followed by verbatim excerpts."""
    @property
    def models(self):
        return self

    def embed_content(self, model, contents, config):
        values = [0.0] * config.output_dimensionality
        for word in terms(contents):
            digest = hashlib.blake2s(word.encode(), digest_size=4).digest()
            values[int.from_bytes(digest, "little") % len(values)] += 1
        return SimpleNamespace(embeddings=[SimpleNamespace(values=values)])

    def extract(self, query, chunks):
        keywords = terms(query)
        matches = []
        for chunk in chunks:
            heading, _, body = chunk["content"].partition("\n")
            heading = heading.rstrip("]").split(" | ")[-1]
            lines = [line.strip() for line in body.splitlines() if line.strip()]
            title_match = keywords & terms(heading)
            overlap = title_match | (keywords & terms(body))
            if lines and overlap:
                # Keep the rates and exceptions together when the section is relevant.
                excerpts = lines if title_match else [line for line in lines if keywords & terms(line)]
                matches.append((len(overlap), chunk, heading, excerpts))
        matches.sort(key=lambda item: item[0], reverse=True)
        selected = [m for m in matches[:2] if m[0] == matches[0][0]]
        chunks[:] = [m[1] for m in selected]
        return "\n\n".join("**" + title + "**\n" + "\n".join(lines)
                           for _, _, title, lines in selected) or "No matching policy excerpt found."


def run(port):
    directory = Path(__file__).resolve().parent / "private"
    os.environ["RECKON_DB_PATH"] = str(directory / "offline.db")
    os.environ.setdefault("RECKON_AUDIT_PATH", str(directory / "offline-audit.db"))
    from backend.main import app

    app.state.offline = True
    app.state.provider = LocalPolicy()
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=3360)
    run(parser.parse_args().port)


if __name__ == "__main__":
    main()
