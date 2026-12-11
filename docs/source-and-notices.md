# Source and third-party notices

- **Launcher and T2 runner.** The launcher and custom runner are distributed under the repository's [MIT license](../LICENSE).
- **Upstream TripoSplat source.** `worker/upstream/model.py` and `worker/upstream/triposplat.py` are byte-for-byte copies of [TripoSplat commit 324e29cf6a8f190f1c0f142e0f213201aa1a6913](https://github.com/VAST-AI-Research/TripoSplat/tree/324e29cf6a8f190f1c0f142e0f213201aa1a6913). Their [VAST MIT notice](../worker/upstream/LICENSE) travels with those files. The launcher verifies the source and runner hashes before packaging inputs.
- **Model artifacts.** The worker fetches the required weights from the [pinned TripoSplat snapshot](https://huggingface.co/VAST-AI/TripoSplat/tree/56a96e603204ec410c4da60c13ea4fa09a2169a9) at runtime. The repository and ZIP contain no weight files. Review the relevant model terms, including those of the DINOv3, BiRefNet, and FLUX2 VAE components, for your intended use. The launcher license governs the launcher code.
- **Dispersed platform.** Jobs use the Dispersed API, a PyTorch worker recipe, and OpenSSH transport. The launcher is a standalone integration.
