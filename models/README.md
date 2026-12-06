# Models

irface uses two models from the InsightFace **buffalo_l** model pack:

| File | Model | Role | Size | SHA-256 |
|---|---|---|---|---|
| `det_10g.onnx` | SCRFD 10G | Face detection and 5 landmarks | 16.9 MB | `5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91` |
| `w600k_r50.onnx` | ArcFace ResNet-50 (WebFace600K) | 512-d face embedding | 174.4 MB | `4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43` |

They are **not included in this repository**. Download them with:

```sh
./scripts/download-models.sh
```

The script downloads `buffalo_l.zip` from the official InsightFace release
(`https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip`),
checks the SHA-256 of the archive and of both files, and extracts only these two
files into this folder. `install.sh` then copies them to
`/usr/local/share/irface/models`.

## License

**The models are not covered by the MIT license of irface.**

InsightFace states that its pretrained models, and the training data they are
built from, are available for **non-commercial research purposes only**, and that
this applies both to manual downloads and to automatic downloads. See the
[InsightFace license section](https://github.com/deepinsight/insightface#license).

In practice:

- personal, non-commercial use on your own computer is what this project is meant
  for;
- if you want to use irface in a commercial product or service, you must replace
  these models or obtain a commercial license from InsightFace;
- do not redistribute the model files as part of your own packages without
  checking the license.

The code of irface does not depend on these exact files: any SCRFD-style detector
with 5 landmarks and any ArcFace-style recognizer with a 112x112 input can be used
by changing `models`, `detector` and `recognizer` in `config.yaml`.
