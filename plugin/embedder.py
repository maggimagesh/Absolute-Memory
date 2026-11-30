"""Local sentence embeddings for Absolute-Memory: all-MiniLM-L6-v2, CPU only, no cloud.

Run through uv so the main tool stays stdlib-only:
    uv run --no-project --with onnxruntime --with tokenizers --with numpy python embedder.py
Protocol: one JSON object per line on stdin {"texts": [...]} -> one line {"embeddings": [[...384 floats]]}.
"""
import json
import os
import sys
import tarfile
import urllib.request
from pathlib import Path

MODEL_DIR = Path(os.environ.get("AMEM_MINILM_DIR") or Path.home() / ".cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx")
MODEL_URL = "https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz"


def ensure_model():
    if (MODEL_DIR / "model.onnx").exists() and (MODEL_DIR / "tokenizer.json").exists():
        return
    MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
    tgz = MODEL_DIR.parent / "onnx.tar.gz"
    if not tgz.exists():
        urllib.request.urlretrieve(MODEL_URL, tgz)
    with tarfile.open(tgz) as t:
        t.extractall(MODEL_DIR.parent, filter="data")  # "data" filter rejects absolute paths, "..", links outside


def main():
    ensure_model()
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tok = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
    tok.enable_truncation(256)
    tok.enable_padding(pad_id=0, pad_token="[PAD]")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(str(MODEL_DIR / "model.onnx"), opts, providers=["CPUExecutionProvider"])
    names = {i.name for i in sess.get_inputs()}
    for line in sys.stdin:
        try:
            texts = [str(t)[:4000] or " " for t in json.loads(line).get("texts", [])]
            out = []
            for i in range(0, len(texts), 32):
                enc = tok.encode_batch(texts[i:i + 32])
                ids = np.array([e.ids for e in enc], dtype=np.int64)
                mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
                feed = {"input_ids": ids, "attention_mask": mask}
                if "token_type_ids" in names:
                    feed["token_type_ids"] = np.zeros_like(ids)
                h = sess.run(None, feed)[0]
                v = (h * mask[..., None]).sum(1) / np.maximum(mask.sum(1, keepdims=True), 1)
                v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
                out += np.round(v, 5).tolist()
            sys.stdout.write(json.dumps({"embeddings": out}) + "\n")
        except Exception as e:  # report and keep serving
            sys.stdout.write(json.dumps({"error": str(e)}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
