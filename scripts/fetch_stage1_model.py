"""Fetch the pinned local Stage 1 lab model from the public Ollama registry."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import file_digest, sha256
from pathlib import Path
import subprocess
from time import monotonic, sleep

MODELS = {
    "1.7b": ("qwen3-1.7b-q4_k_m", 1359279776,
             "3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6"),
    "4b": ("qwen3-4b-instruct-q4_k_m", 2497280480,
           "85e4a5b7b8ef0e48af0e8658f5aaab9c2324c76c1641493f4d1e25fce54b18b9"),
}
CHUNK_BYTES = 24 * 1024 * 1024


def fetch(label):
    name, size, checksum = MODELS[label]
    root = Path(__file__).resolve().parents[1] / "instance" / "model-lab"
    root.mkdir(parents=True, exist_ok=True)
    output = root / f"{name}.gguf"
    if output.exists():
        with output.open("rb") as file:
            if output.stat().st_size != size or file_digest(file, "sha256").hexdigest() != checksum:
                raise ValueError(f"Existing weight hash or size did not match: {output}")
        return output

    partial = root / (name + "-parts")
    partial.mkdir(exist_ok=True)
    registries = ("registry.ollama.ai", "registry.ollama.com")

    def download(start):
        end = min(start + CHUNK_BYTES, size) - 1
        chunk = partial / f"{start:010d}.bin"
        if chunk.exists() and chunk.stat().st_size == end - start + 1:
            return chunk
        for attempt in range(4):
            registry = registries[attempt % len(registries)]
            url = f"https://{registry}/v2/library/qwen3/blobs/sha256:{checksum}"
            response = subprocess.run([
                "curl.exe", "--fail", "--location", "--silent", "--show-error",
                "--connect-timeout", "15", "--max-time", "120", "--range", f"{start}-{end}",
                "--output", str(chunk), "--write-out", "%{http_code}", url,
            ], capture_output=True, text=True)
            if response.returncode == 0 and response.stdout == "206" and chunk.stat().st_size == end - start + 1:
                return chunk
            if attempt < 3:
                sleep(attempt + 1)
        raise RuntimeError(f"Model range {start}-{end} failed (HTTP {response.stdout}, exit {response.returncode}).")

    starts = list(range(0, size, CHUNK_BYTES))
    started = monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:
        chunks = []
        futures = [pool.submit(download, start) for start in starts]
        for done in as_completed(futures):
            chunks.append(done.result())
            if len(chunks) == 1 or len(chunks) % 10 == 0 or len(chunks) == len(starts):
                print(f"{name}: {len(chunks)}/{len(starts)} chunks after {monotonic()-started:.1f}s", flush=True)

    staging = root / (name + ".joining")
    digest = sha256()
    with staging.open("wb") as writer:
        for chunk in sorted(chunks):
            with chunk.open("rb") as reader:
                while block := reader.read(1024 * 1024):
                    digest.update(block)
                    writer.write(block)
    if staging.stat().st_size != size or digest.hexdigest() != checksum:
        raise ValueError("Downloaded weights failed SHA-256 or size verification.")
    staging.rename(output)
    for chunk in chunks:
        chunk.unlink()
    partial.rmdir()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=MODELS)
    args = parser.parse_args()
    print(fetch(args.model))


if __name__ == "__main__":
    main()

