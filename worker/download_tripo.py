import json,time
from pathlib import Path
from huggingface_hub import snapshot_download
files=['background_removal/birefnet.safetensors','clip_vision/dino_v3_vit_h.safetensors',
       'diffusion_models/triposplat_fp16.safetensors','vae/flux2-vae.safetensors',
       'vae/triposplat_vae_decoder_fp16.safetensors']
started=time.perf_counter()
snapshot_download('VAST-AI/TripoSplat',revision='56a96e603204ec410c4da60c13ea4fa09a2169a9',
                  allow_patterns=files,local_dir='ckpts',token=False)
print(json.dumps({'download_seconds':time.perf_counter()-started,'weight_bytes':sum((Path('ckpts')/f).stat().st_size for f in files)}))
