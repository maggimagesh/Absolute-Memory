"""Local sentence embeddings for Absolute-Memory: all-MiniLM-L6-v2, CPU only, no cloud.

Nothing is downloaded or installed here. amem.py starts this file with the Python you set in
settings.json ("embedding_python"), which must already have onnxruntime, tokenizers and numpy, and passes the
folder that holds model.onnx and tokenizer.json ("embedding_model_dir"). See the README for setup.
Protocol: one JSON object per line on stdin {"texts": [...]} -> one line {"embeddings": [[...384 floats]]}.
"""
import json
import sys
from pathlib import Path


def main():
    model_dir = Path(sys.argv[1]).expanduser()
    missing = [f for f in ("model.onnx", "tokenizer.json") if not (model_dir / f).is_file()]
    if missing:
        sys.stderr.write(f"embedder: {', '.join(missing)} not found in {model_dir}\n")
        return 1
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tok = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
    tok.enable_truncation(256)
    tok.enable_padding(pad_id=0, pad_token="[PAD]")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(str(model_dir / "model.onnx"), opts, providers=["CPUExecutionProvider"])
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
