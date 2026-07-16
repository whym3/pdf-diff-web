# all-MiniLM-L6-v2 runtime assets

These files are the English sentence encoder used only to retrieve candidate
moved-and-edited passages. Exact word differences remain authoritative.

- Upstream: https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2
- License: Apache License 2.0 (see `LICENSE`)
- Runtime graph: `onnx/model_quint8_avx2.onnx`, renamed locally to
  `model_quint8_avx2.onnx`

The model and tokenizer are bundled so comparisons stay fully offline.

SHA-256 checksums:

- `model_quint8_avx2.onnx`: `b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21`
- `tokenizer.json`: `be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037`
